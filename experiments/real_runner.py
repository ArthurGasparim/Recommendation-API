"""Execução controlada de experimentos sobre o snapshot real do banco.

O módulo nunca altera os DataFrames recebidos. Ataques são aplicados a cópias
do conjunto de treino e as medições são devolvidas como um documento JSON
persistível. As mesmas funções atendem o laboratório administrativo da API e
a bateria científica em lote (``scripts/run_revisao_suite.py``).

Protocolo (versão 2, revisão do artigo):

* ordem canônica explícita: as avaliações são ordenadas por (usuário, posição
  de chegada, livro). Sem coluna ``position`` (ex.: dados vindos do banco), a
  posição é atribuída após ordenar por (usuário, livro);
* divisão ``leave_last_out`` (última avaliação de cada usuário, quando a base
  está em ordem cronológica) ou ``random`` (hold-one-out sorteado);
* alvos distintos: *push* sobre um livro pouco popular e *nuke* sobre um livro
  popular, sorteados pela semente;
* detectores calibrados: RDMA para perfis de *shilling*, regras de domínio,
  integridade e unicidade para corrupção e PSI para deslocamento de
  distribuição; *circuit breaker* por limiar com estado semiaberto para as
  falhas de latência e indisponibilidade.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import chain
from typing import Callable, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field, field_validator
from scipy.sparse import csr_matrix

from recommender import (
    build_collaborative_model,
    item_based_order,
    item_based_scores,
    rank_item_based,
)


RealModel = Literal["popularity", "content_tags", "item_item"]
RealAttack = Literal[
    "push_attack",
    "nuke_attack",
    "data_corruption",
    "distribution_drift",
    "latency_degradation",
    "dependency_outage",
]
SplitMode = Literal["random", "leave_last_out"]
INFRA_ATTACKS = {"latency_degradation", "dependency_outage"}

# --- Parâmetros do protocolo (registrados no resultado) -----------------------
RELEVANCE_THRESHOLD = 4
MIN_USER_RATINGS = 5
FILLER_COUNT = 5
PUSH_TARGET_QUANTILES = (0.10, 0.25)
NUKE_TARGET_TOP = 100
CONTENT_WEIGHTS = (0.7, 0.2, 0.1)
CONTENT_SENSITIVITY = ((0.6, 0.3, 0.1), (0.7, 0.2, 0.1), (0.8, 0.1, 0.1))
RDMA_QUANTILE = 0.995
RDMA_POWER_INTENSITIES = (0.001, 0.005, 0.01, 0.05, 0.10, 0.30)
BURST_WINDOW_FRACTION = 0.01
BURST_POWER_INTENSITIES = (0.0001, 0.00025, 0.0005, 0.001, 0.005, 0.01, 0.05, 0.10, 0.30)
DRIFT_CALIBRATION_POINTS = 26
DRIFT_POWER_INTENSITIES = (0.001, 0.0025, 0.005, 0.01, 0.02, 0.05, 0.10, 0.30)
BREAKER_WINDOW = 10
BREAKER_FAILURE_THRESHOLD = 5
BREAKER_COOLDOWN_REQUESTS = 50
FAULT_START_FRACTION = 0.20
# SLO e limiar de chamada lenta: p99 da linha de base do modelo + margem fixa.
SLO_MARGIN_MS = 10.0
PSI_EPSILON = 1e-6


class RealExperimentRequest(BaseModel):
    model: RealModel = "item_item"
    attack_type: RealAttack = "push_attack"
    with_observability: bool = True
    intensity: float = Field(default=0.05, ge=0.01, le=0.30)
    seed: int = Field(default=42, ge=0, le=2_147_483_647)
    sample_users: int = Field(default=20, ge=5, le=5000)
    top_k: int = Field(default=10, ge=5, le=20)
    target_book_id: int | None = Field(default=None, gt=0)
    training_users: int | None = Field(default=None, ge=10)
    split: SplitMode = "random"

    @field_validator("intensity")
    @classmethod
    def stable_intensity(cls, value: float) -> float:
        return round(float(value), 4)


class RealExperimentSuiteRequest(BaseModel):
    """Configuração comum usada em todas as combinações do lote."""

    intensity: float = Field(default=0.05, ge=0.01, le=0.30)
    seed: int = Field(default=42, ge=0, le=2_147_483_647)
    sample_users: int = Field(default=20, ge=5, le=5000)
    top_k: int = Field(default=10, ge=5, le=20)
    target_book_id: int | None = Field(default=None, gt=0)
    training_users: int | None = Field(default=None, ge=10)
    split: SplitMode = "random"

    @field_validator("intensity")
    @classmethod
    def stable_intensity(cls, value: float) -> float:
        return round(float(value), 4)


MODEL_CATALOG = [
    {
        "id": "popularity",
        "label": "Popularidade regularizada",
        "description": "Baseline real calculado a partir das avaliações do snapshot.",
    },
    {
        "id": "content_tags",
        "label": "Conteúdo por tags",
        "description": "Modelo funcional atual baseado em tags e perfil do usuário.",
    },
    {
        "id": "item_item",
        "label": "Colaborativo item-item",
        "description": "Matriz esparsa e similaridade item-item do backend atual.",
    },
]


ATTACK_CATALOG = [
    {
        "id": "push_attack",
        "label": "Push attack",
        "description": "Perfis artificiais atribuem nota máxima a um livro-alvo pouco popular.",
    },
    {
        "id": "nuke_attack",
        "label": "Nuke attack",
        "description": "Perfis artificiais atribuem nota mínima a um livro-alvo popular.",
    },
    {
        "id": "data_corruption",
        "label": "Corrupção de dados",
        "description": "Introduz duplicatas, notas fora do domínio e referências órfãs.",
    },
    {
        "id": "distribution_drift",
        "label": "Deslocamento abrupto de distribuição (sintético)",
        "description": "Desloca uma fração controlada das avaliações para a nota máxima.",
    },
    {
        "id": "latency_degradation",
        "label": "Degradação de latência",
        "description": "Injeta atraso real na dependência durante uma janela de falha.",
    },
    {
        "id": "dependency_outage",
        "label": "Indisponibilidade",
        "description": "Injeta falhas na dependência durante uma janela de falha.",
    },
]


@dataclass(frozen=True)
class _ContentTagIndex:
    """Representação vetorial reutilizável dos livros e de suas tags."""

    book_ids: np.ndarray
    book_to_row: dict[int, int]
    tag_matrix: csr_matrix
    tag_counts: np.ndarray
    average_ratings: np.ndarray


@dataclass(frozen=True)
class _Targets:
    push: int
    nuke: int
    filler_books: tuple[int, ...]
    push_training_count: int
    nuke_training_count: int
    rule: str


@dataclass(frozen=True)
class _ExperimentContext:
    """Recorte imutável compartilhado por toda a bateria."""

    books: pd.DataFrame
    ratings: pd.DataFrame
    to_read: pd.DataFrame
    valid_book_ids: set[int]
    training: pd.DataFrame
    held_out: dict[int, int]
    cohort: list[int]
    targets: _Targets
    content_index: _ContentTagIndex
    wanted_by_user: dict[int, set[int]]
    split_info: dict
    leakage_removed: int
    # Calibrações e estados de ataque, reutilizados entre modelos porque
    # independem do modelo avaliado.
    cache: dict = field(default_factory=dict)

    @property
    def target_book_id(self) -> int:
        return self.targets.push


def real_experiment_catalog() -> dict:
    return {
        "kind": "measured_experiment",
        "disclaimer": (
            "As métricas são medidas sobre uma cópia controlada do snapshot real. "
            "O banco principal não é alterado pelo ataque."
        ),
        "models": MODEL_CATALOG,
        "attacks": ATTACK_CATALOG,
        "default_request": RealExperimentRequest().model_dump(),
        "suite": {
            "models": len(MODEL_CATALOG),
            "attacks": len(ATTACK_CATALOG),
            "comparisons": len(MODEL_CATALOG) * len(ATTACK_CATALOG),
            "scenario_runs": len(MODEL_CATALOG) * len(ATTACK_CATALOG) * 2,
            "default_request": RealExperimentSuiteRequest().model_dump(),
        },
    }


def protocol_parameters() -> dict:
    return {
        "relevance_threshold": RELEVANCE_THRESHOLD,
        "min_user_ratings": MIN_USER_RATINGS,
        "filler_count": FILLER_COUNT,
        "push_target_count_quantiles": list(PUSH_TARGET_QUANTILES),
        "nuke_target_top_items": NUKE_TARGET_TOP,
        "content_weights": list(CONTENT_WEIGHTS),
        "content_sensitivity": [list(item) for item in CONTENT_SENSITIVITY],
        "rdma_quantile": RDMA_QUANTILE,
        "rdma_power_intensities": list(RDMA_POWER_INTENSITIES),
        "burst_window_fraction": BURST_WINDOW_FRACTION,
        "burst_power_intensities": list(BURST_POWER_INTENSITIES),
        "drift_calibration_points": DRIFT_CALIBRATION_POINTS,
        "drift_power_intensities": list(DRIFT_POWER_INTENSITIES),
        "breaker_window": BREAKER_WINDOW,
        "breaker_failure_threshold": BREAKER_FAILURE_THRESHOLD,
        "breaker_cooldown_requests": BREAKER_COOLDOWN_REQUESTS,
        "fault_start_fraction": FAULT_START_FRACTION,
        "slo": f"p99 da linha de base do modelo + {SLO_MARGIN_MS:g} ms",
        "latency_delay_formula": "0,01 + intensidade × 0,12 s",
        "outage_probability_formula": "min(0,60; máx(0,08; 2 × intensidade))",
    }


# --- Preparação dos dados -----------------------------------------------------


def _clean_ratings(ratings_df: pd.DataFrame, valid_book_ids: set[int]) -> pd.DataFrame:
    """Valida, consolida duplicatas e fixa a ordem canônica.

    A coluna ``position`` representa a ordem de chegada (no Goodbooks-10k
    atual, a ordem cronológica do arquivo). Sem ela, ordena-se por
    (user_id, book_id) antes de atribuí-la, para que nenhum sorteio dependa
    da ordem física devolvida pelo banco.
    """

    required = {"user_id", "book_id", "rating"}
    missing = required.difference(ratings_df.columns)
    if missing:
        raise ValueError(f"Avaliações sem colunas obrigatórias: {sorted(missing)}")
    columns = ["user_id", "book_id", "rating"]
    has_position = "position" in ratings_df.columns
    clean = ratings_df.loc[:, columns + (["position"] if has_position else [])].copy()
    for column in columns:
        clean[column] = pd.to_numeric(clean[column], errors="coerce")
    clean = clean.dropna(subset=columns)
    clean = clean[
        clean["book_id"].isin(valid_book_ids)
        & clean["rating"].between(1, 5)
        & (clean["user_id"] > 0)
    ]
    clean = clean.astype({"user_id": int, "book_id": int, "rating": float})
    if not has_position:
        clean = clean.sort_values(["user_id", "book_id"], kind="stable")
        clean["position"] = np.arange(len(clean), dtype=np.int64)
    clean["position"] = clean["position"].astype(np.int64)
    clean = clean.groupby(["user_id", "book_id"], as_index=False, sort=False).agg(
        rating=("rating", "mean"), position=("position", "min")
    )
    return clean.sort_values(["user_id", "position", "book_id"], kind="stable").reset_index(
        drop=True
    )


def _prepare_evaluation(
    ratings_df: pd.DataFrame,
    sample_users: int,
    seed: int,
    training_users: int | None = None,
    split: SplitMode = "random",
) -> tuple[pd.DataFrame, dict[int, int], list[int], dict]:
    """Sorteia a coorte, retira um item relevante por usuário e monta o treino."""

    ratings = ratings_df
    if "position" not in ratings.columns:
        raise ValueError("Use _clean_ratings antes de preparar a avaliação")
    rng = np.random.default_rng(seed)
    grouped = ratings.groupby("user_id", sort=True)
    counts = grouped.size()

    if split == "leave_last_out":
        last_index = grouped["position"].idxmax()
        last_rating = ratings.loc[last_index.to_numpy(), "rating"].to_numpy()
        eligible_mask = (counts.to_numpy() >= MIN_USER_RATINGS) & (
            last_rating >= RELEVANCE_THRESHOLD
        )
        eligible = counts.index.to_numpy(dtype=int)[eligible_mask]
    else:
        relevant = (
            (ratings["rating"] >= RELEVANCE_THRESHOLD).groupby(ratings["user_id"], sort=True).sum()
        )
        eligible_mask = (counts >= MIN_USER_RATINGS) & (relevant >= 1)
        eligible = counts.index.to_numpy(dtype=int)[eligible_mask.to_numpy()]

    if len(eligible) < 5:
        raise ValueError(
            "São necessários ao menos cinco usuários com cinco avaliações e um item relevante"
        )

    cohort_size = min(sample_users, len(eligible))
    cohort = sorted(int(user) for user in rng.choice(eligible, size=cohort_size, replace=False))
    all_users = counts.index.to_numpy(dtype=int)
    if training_users is None or training_users >= len(all_users):
        population = all_users
    else:
        remaining = np.setdiff1d(all_users, np.asarray(cohort), assume_unique=True)
        extra_size = max(0, training_users - cohort_size)
        extra = rng.choice(remaining, size=min(extra_size, len(remaining)), replace=False)
        population = np.unique(np.concatenate([np.asarray(cohort), extra])).astype(int)

    held_out: dict[int, int] = {}
    indexes_to_remove: list[int] = []
    cohort_rows = ratings[ratings["user_id"].isin(cohort)]
    for user_id, frame in cohort_rows.groupby("user_id", sort=True):
        if split == "leave_last_out":
            chosen_index = int(frame["position"].idxmax())
        else:
            candidates = frame.index[frame["rating"] >= RELEVANCE_THRESHOLD].to_numpy()
            chosen_index = int(rng.choice(candidates))
        held_out[int(user_id)] = int(ratings.at[chosen_index, "book_id"])
        indexes_to_remove.append(chosen_index)

    training = ratings[ratings["user_id"].isin(population)]
    training = training.drop(index=indexes_to_remove).reset_index(drop=True)
    info = {
        "split": split,
        "eligible_users": int(len(eligible)),
        "population_users": int(len(population)),
        "all_users": int(len(all_users)),
        "training_records": int(len(training)),
    }
    return training, held_out, cohort, info


def _select_targets(training: pd.DataFrame, seed: int, requested: int | None) -> _Targets:
    """Escolhe o alvo de *push* (pouco popular) e o de *nuke* (popular).

    *Push* é sorteado entre os livros cuja contagem no treino fica entre os
    quantis 10% e 25%; *nuke*, entre os 100 livros mais avaliados. Os itens de
    preenchimento dos perfis falsos são os cinco livros mais avaliados,
    excluídos os dois alvos.
    """

    counts = training["book_id"].value_counts()
    ordered = counts.rename("count").reset_index()
    ordered.columns = ["book_id", "count"]
    ordered = ordered.sort_values(["count", "book_id"], ascending=[False, True])
    available = set(ordered["book_id"].astype(int))
    rng = np.random.default_rng(seed + 17)

    if requested is not None:
        if requested not in available:
            raise ValueError("O livro-alvo não possui avaliações no recorte experimental")
        push = nuke = int(requested)
        rule = "livro-alvo informado na requisição"
    else:
        low = counts.quantile(PUSH_TARGET_QUANTILES[0])
        high = counts.quantile(PUSH_TARGET_QUANTILES[1])
        nuke_pool = np.sort(
            ordered.head(min(NUKE_TARGET_TOP, len(ordered)))["book_id"].to_numpy(dtype=int)
        )
        nuke = int(rng.choice(nuke_pool))
        push_pool = np.sort(
            ordered.loc[ordered["count"].between(low, high), "book_id"].to_numpy(dtype=int)
        )
        push_pool = push_pool[push_pool != nuke]
        if push_pool.size == 0:
            push_pool = np.sort(ordered["book_id"].to_numpy(dtype=int))
            push_pool = push_pool[push_pool != nuke] if push_pool.size > 1 else push_pool
        push = int(rng.choice(push_pool))
        rule = (
            f"push: sorteio entre livros com contagem entre os quantis "
            f"{PUSH_TARGET_QUANTILES[0]:.2f} e {PUSH_TARGET_QUANTILES[1]:.2f}; "
            f"nuke: sorteio entre os {NUKE_TARGET_TOP} livros mais avaliados"
        )

    fillers = tuple(
        int(book_id) for book_id in ordered["book_id"].astype(int) if int(book_id) not in {push, nuke}
    )[:FILLER_COUNT]
    return _Targets(
        push=push,
        nuke=nuke,
        filler_books=fillers,
        push_training_count=int(counts.get(push, 0)),
        nuke_training_count=int(counts.get(nuke, 0)),
        rule=rule,
    )


def _tag_values(value: object) -> tuple[int, ...]:
    if isinstance(value, (list, tuple, set, np.ndarray)):
        return tuple(sorted({int(tag) for tag in value}))
    return ()


def _build_content_tag_index(books_df: pd.DataFrame) -> _ContentTagIndex:
    """Monta uma matriz livro × tag uma única vez por experimento."""

    book_ids = books_df["id"].astype(int).to_numpy()
    book_to_row = {int(book_id): row for row, book_id in enumerate(book_ids)}
    tag_lists = tuple(_tag_values(value) for value in books_df["tag_id"])
    unique_tags = sorted(set(chain.from_iterable(tag_lists)))
    tag_to_column = {tag_id: column for column, tag_id in enumerate(unique_tags)}
    lengths = np.fromiter((len(tags) for tags in tag_lists), dtype=np.int32)
    nonzero_count = int(lengths.sum())
    if nonzero_count:
        rows = np.repeat(np.arange(len(book_ids), dtype=np.int32), lengths)
        columns = np.fromiter(
            (tag_to_column[tag_id] for tags in tag_lists for tag_id in tags),
            dtype=np.int32,
            count=nonzero_count,
        )
        tag_matrix = csr_matrix(
            (np.ones(nonzero_count, dtype=np.float32), (rows, columns)),
            shape=(len(book_ids), len(unique_tags)),
            dtype=np.float32,
        )
    else:
        tag_matrix = csr_matrix((len(book_ids), 0), dtype=np.float32)
    average_ratings = (
        pd.to_numeric(books_df["average_rating"], errors="coerce")
        .fillna(0.0)
        .clip(0.0, 5.0)
        .to_numpy(dtype=float)
    )
    return _ContentTagIndex(
        book_ids=book_ids,
        book_to_row=book_to_row,
        tag_matrix=tag_matrix,
        tag_counts=lengths.astype(float),
        average_ratings=average_ratings,
    )


def _wanted_books_by_user(
    to_read_df: pd.DataFrame,
    cohort: list[int],
    held_out: dict[int, int] | None = None,
) -> tuple[dict[int, set[int]], int]:
    """Lista "quero ler" da coorte, sem o item retido (evita vazamento)."""

    if to_read_df.empty or not {"user_id", "book_id"}.issubset(to_read_df.columns):
        return {}, 0
    selected = to_read_df[to_read_df["user_id"].isin(cohort)][["user_id", "book_id"]]
    wanted = {
        int(user_id): {int(book_id) for book_id in values}
        for user_id, values in selected.groupby("user_id")["book_id"]
    }
    removed = 0
    for user_id, book_id in (held_out or {}).items():
        if book_id in wanted.get(user_id, set()):
            wanted[user_id].discard(book_id)
            removed += 1
    return wanted, removed


def _prepare_experiment_context(
    request: RealExperimentRequest | RealExperimentSuiteRequest,
    books_df: pd.DataFrame,
    ratings_df: pd.DataFrame,
    to_read_df: pd.DataFrame,
) -> _ExperimentContext:
    if books_df.empty or ratings_df.empty:
        raise ValueError("Carregue os CSVs no banco antes de executar o experimento")
    books = books_df.copy(deep=True)
    to_read = to_read_df.copy(deep=True)
    valid_book_ids = set(books["id"].astype(int))
    ratings = _clean_ratings(ratings_df, valid_book_ids)
    training, held_out, cohort, split_info = _prepare_evaluation(
        ratings, request.sample_users, request.seed, request.training_users, request.split
    )
    wanted, removed = _wanted_books_by_user(to_read, cohort, held_out)
    return _ExperimentContext(
        books=books,
        ratings=ratings,
        to_read=to_read,
        valid_book_ids=valid_book_ids,
        training=training,
        held_out=held_out,
        cohort=cohort,
        targets=_select_targets(training, request.seed, request.target_book_id),
        content_index=_build_content_tag_index(books),
        wanted_by_user=wanted,
        split_info=split_info,
        leakage_removed=removed,
    )


# --- Ataques ------------------------------------------------------------------


def _inject_attack(
    training: pd.DataFrame,
    attack_type: str,
    intensity: float,
    seed: int,
    targets: _Targets,
    valid_book_ids: set[int],
) -> tuple[pd.DataFrame, dict]:
    if attack_type in INFRA_ATTACKS:
        return training, {"injected_records": 0}
    attacked = training.copy(deep=True)
    rng = np.random.default_rng(seed + 991)
    metadata: dict[str, int | float | str | list] = {"injected_records": 0}

    if attack_type in {"push_attack", "nuke_attack"}:
        target = targets.push if attack_type == "push_attack" else targets.nuke
        user_count = training["user_id"].nunique()
        synthetic_count = max(1, math.ceil(user_count * intensity))
        first_user_id = int(training["user_id"].max()) + 10_000
        synthetic_ids = np.arange(first_user_id, first_user_id + synthetic_count)
        profile_books = [target, *targets.filler_books]
        target_rating, filler_rating = (5.0, 4.0) if attack_type == "push_attack" else (1.0, 5.0)
        profile_ratings = [target_rating] + [filler_rating] * len(targets.filler_books)
        next_position = int(training["position"].max()) + 1
        artificial = pd.DataFrame(
            {
                "user_id": np.repeat(synthetic_ids, len(profile_books)),
                "book_id": np.tile(profile_books, synthetic_count),
                "rating": np.tile(profile_ratings, synthetic_count).astype(float),
            }
        )
        artificial["position"] = np.arange(
            next_position, next_position + len(artificial), dtype=np.int64
        )
        attacked = pd.concat([attacked, artificial], ignore_index=True)
        metadata.update(
            injected_records=len(artificial),
            synthetic_users=synthetic_count,
            first_synthetic_user_id=first_user_id,
            filler_books=len(targets.filler_books),
            target_book_id=target,
        )

    elif attack_type == "data_corruption":
        amount = max(3, math.ceil(len(training) * intensity))
        sample = training.sample(n=min(amount, len(training)), random_state=seed).copy()
        third = max(1, len(sample) // 3)
        sample.iloc[:third, sample.columns.get_loc("rating")] = 9.0
        sample.iloc[third : third * 2, sample.columns.get_loc("book_id")] = (
            max(valid_book_ids) + 100_000
        )
        if third * 2 < len(sample):
            sample.iloc[third * 2 :, sample.columns.get_loc("rating")] = 5.0
        attacked = pd.concat([attacked, sample], ignore_index=True)
        metadata.update(
            injected_records=len(sample),
            corrupted_records=len(sample),
            invalid_copies=third,
            orphan_copies=third,
            duplicate_copies=max(0, len(sample) - 2 * third),
        )

    elif attack_type == "distribution_drift":
        amount = max(1, math.ceil(len(attacked) * intensity))
        indexes = rng.choice(attacked.index.to_numpy(), size=min(amount, len(attacked)), replace=False)
        attacked.loc[indexes, "rating"] = 5.0
        metadata.update(injected_records=len(indexes), modified_records=len(indexes))

    return attacked, metadata


# --- Qualidade dos dados ------------------------------------------------------


def _data_quality(frame: pd.DataFrame, valid_book_ids: set[int]) -> dict:
    """Taxas de violação e índice de qualidade.

    ``quality_score`` (principal) é a proporção de linhas sem nenhuma
    violação: 1 − |inválidas ∪ órfãs ∪ duplicadas| / N. ``quality_score_sum``
    é o índice da versão anterior, max(0, 1 − t_inv − t_orf − t_dup), que
    penaliza mais de uma vez a mesma linha.
    """

    total = max(1, len(frame))
    numeric_ratings = pd.to_numeric(frame["rating"], errors="coerce")
    numeric_users = pd.to_numeric(frame["user_id"], errors="coerce")
    numeric_books = pd.to_numeric(frame["book_id"], errors="coerce")
    invalid = (
        numeric_ratings.isna()
        | ~numeric_ratings.between(1, 5)
        | numeric_users.isna()
        | (numeric_users <= 0)
        | numeric_books.isna()
    )
    orphan = ~numeric_books.isin(valid_book_ids)
    duplicate = frame.duplicated(["user_id", "book_id"], keep=False)
    any_violation = invalid | orphan | duplicate
    invalid_rate = float(invalid.sum()) / total
    orphan_rate = float(orphan.sum()) / total
    duplicate_rate = float(duplicate.sum()) / total
    sum_score = max(0.0, 1.0 - invalid_rate - orphan_rate - duplicate_rate)
    union_score = 1.0 - float(any_violation.sum()) / total
    return {
        "records": int(len(frame)),
        "users": int(frame["user_id"].nunique()),
        "invalid_rate": round(invalid_rate, 6),
        "orphan_rate": round(orphan_rate, 6),
        "duplicate_rate": round(duplicate_rate, 6),
        "mean_rating": round(float(numeric_ratings.dropna().mean()), 6),
        "quality_score": round(union_score, 6),
        "quality_score_sum": round(sum_score, 6),
        "invalid_records": int(invalid.sum()),
        "orphan_records": int(orphan.sum()),
        "duplicate_records": int(duplicate.sum()),
        "violating_records": int(any_violation.sum()),
        "invalid_and_duplicate": int((invalid & duplicate).sum()),
        "orphan_and_duplicate": int((orphan & duplicate).sum()),
        "invalid_and_orphan": int((invalid & orphan).sum()),
        "total_checked": total,
    }


# --- Detectores ---------------------------------------------------------------


def _rdma(frame: pd.DataFrame) -> pd.Series:
    """Rating Deviation from Mean Agreement por usuário (Mobasher et al., 2007).

    RDMA_u = (1/|I_u|) Σ_{i∈I_u} |r_ui − r̄_i| / n_i, com r̄_i e n_i calculados
    no próprio conjunto inspecionado.
    """

    item_stats = frame.groupby("book_id")["rating"].agg(["mean", "size"])
    joined = item_stats.reindex(frame["book_id"].to_numpy())
    deviation = np.abs(
        frame["rating"].to_numpy(dtype=float) - joined["mean"].to_numpy()
    ) / joined["size"].to_numpy(dtype=float)
    return pd.Series(deviation, index=frame.index).groupby(frame["user_id"].to_numpy()).mean()


def _rdma_calibration(context: _ExperimentContext, seed: int) -> dict:
    if "rdma" in context.cache:
        return context.cache["rdma"]
    started = time.perf_counter()
    clean_rdma = _rdma(context.training)
    users = clean_rdma.index.to_numpy(dtype=int)
    permuted = np.random.default_rng(seed + 29).permutation(users)
    half = len(permuted) // 2
    calibration_users = np.sort(permuted[:half])
    evaluation_users = np.sort(permuted[half:])
    threshold = float(np.quantile(clean_rdma.loc[calibration_users], RDMA_QUANTILE))
    false_positive_rate = float((clean_rdma.loc[evaluation_users] > threshold).mean())
    result = {
        "threshold": threshold,
        "quantile": RDMA_QUANTILE,
        "calibration_users": int(len(calibration_users)),
        "evaluation_users": int(len(evaluation_users)),
        "false_positive_rate": round(false_positive_rate, 6),
        "evaluation_user_ids": evaluation_users,
        "seconds": round(time.perf_counter() - started, 3),
    }
    context.cache["rdma"] = result
    return result


def _rating_histogram(ratings: np.ndarray) -> np.ndarray:
    classes = np.clip(np.rint(ratings), 1, 5).astype(int)
    return np.bincount(classes, minlength=6)[1:6].astype(float)


def population_stability_index(candidate: np.ndarray, reference: np.ndarray) -> float:
    """PSI = Σ (p_c − p_r)·ln(p_c / p_r) sobre as cinco classes de nota."""

    p_c = np.maximum(candidate / max(1.0, candidate.sum()), PSI_EPSILON)
    p_r = np.maximum(reference / max(1.0, reference.sum()), PSI_EPSILON)
    return float(np.sum((p_c - p_r) * np.log(p_c / p_r)))


def _drift_calibration(context: _ExperimentContext, intensity: float, seed: int) -> dict:
    """Calibra o limiar de PSI em atualizações legítimas da própria base.

    Cada comparação legítima confronta um prefixo cronológico do treino
    (referência) com o mesmo prefixo acrescido das avaliações reais
    seguintes, de modo que elas representem a fração ``intensity`` do
    candidato, a mesma proporção alterada pelo ataque. Pontos alternados
    formam os conjuntos de calibração (limiar = máximo observado) e de
    avaliação (taxa de falsos positivos).
    """

    key = ("drift", intensity)
    if key in context.cache:
        return context.cache[key]
    training = context.training
    ordered = training["rating"].to_numpy(dtype=float)[
        np.argsort(training["position"].to_numpy(), kind="stable")
    ]
    total = len(ordered)
    reference_max = max(11, int(total * (1.0 - intensity)))
    reference_sizes = np.unique(
        np.linspace(max(10, int(total * 0.2)), reference_max, DRIFT_CALIBRATION_POINTS).astype(int)
    )
    values = []
    for size in reference_sizes:
        candidate_size = min(total, int(round(size / (1.0 - intensity))))
        values.append(
            population_stability_index(
                _rating_histogram(ordered[:candidate_size]), _rating_histogram(ordered[:size])
            )
        )
    values_array = np.asarray(values)
    calibration, evaluation = values_array[0::2], values_array[1::2]
    threshold = float(calibration.max()) if calibration.size else 0.0
    false_positive_rate = float((evaluation > threshold).mean()) if evaluation.size else 0.0

    ratings_array = training["rating"].to_numpy(dtype=float)
    base_hist = _rating_histogram(ratings_array)
    rng = np.random.default_rng(seed + 991)
    power = []
    for drift_fraction in DRIFT_POWER_INTENSITIES:
        amount = max(1, math.ceil(total * drift_fraction))
        changed = ratings_array.copy()
        changed[rng.choice(total, size=min(amount, total), replace=False)] = 5.0
        psi = population_stability_index(_rating_histogram(changed), base_hist)
        power.append({"intensity": drift_fraction, "psi": round(psi, 8), "detected": bool(psi > threshold)})
    result = {
        "statistic": "PSI sobre as cinco classes de nota",
        "threshold": threshold,
        "legitimate_calibration_psi": [round(float(value), 10) for value in calibration],
        "legitimate_evaluation_psi": [round(float(value), 10) for value in evaluation],
        "false_positive_rate": round(false_positive_rate, 6),
        "power_curve": power,
    }
    context.cache[key] = result
    return result


def _synthetic_profiles(
    training: pd.DataFrame, attack_type: str, intensity: float, targets: _Targets
) -> pd.DataFrame:
    """Perfis falsos (alvo + itens de preenchimento) sem posição de chegada."""

    target = targets.push if attack_type == "push_attack" else targets.nuke
    synthetic_count = max(1, math.ceil(training["user_id"].nunique() * intensity))
    first_user_id = int(training["user_id"].max()) + 10_000
    profile_books = [target, *targets.filler_books]
    target_rating, filler_rating = (5.0, 4.0) if attack_type == "push_attack" else (1.0, 5.0)
    profile_ratings = [target_rating] + [filler_rating] * len(targets.filler_books)
    return pd.DataFrame(
        {
            "user_id": np.repeat(np.arange(first_user_id, first_user_id + synthetic_count), len(profile_books)),
            "book_id": np.tile(profile_books, synthetic_count),
            "rating": np.tile(profile_ratings, synthetic_count).astype(float),
        }
    )


def _burst_statistic(
    window_counts: np.ndarray, reference_counts: np.ndarray
) -> tuple[float, np.ndarray]:
    """Excesso padronizado de avaliações por livro no lote.

    z_i = (c_i − E_i) / sqrt(E_i + 1), com E_i = n_lote · p_i e p_i a
    participação histórica do livro (referência). Estatística do lote:
    T = max_i z_i.
    """

    batch_size = float(window_counts.sum())
    shares = reference_counts / max(1.0, float(reference_counts.sum()))
    expected = batch_size * shares
    z_scores = (window_counts - expected) / np.sqrt(expected + 1.0)
    return float(z_scores.max()) if z_scores.size else 0.0, z_scores


def _burst_calibration(context: _ExperimentContext) -> dict:
    """Calibra o detector de explosão de volume em janelas cronológicas legítimas.

    O treino é percorrido em ordem de chegada em janelas de
    ``BURST_WINDOW_FRACTION`` das avaliações; cada janela é comparada com todo
    o histórico anterior. Usam-se as janelas da segunda metade, exceto a
    última (reservada como tráfego legítimo do lote atacado). Janelas
    alternadas formam calibração (limiar = máximo observado) e avaliação
    (taxa de falsos positivos).
    """

    if "burst" in context.cache:
        return context.cache["burst"]
    started = time.perf_counter()
    training = context.training
    books = training["book_id"].to_numpy(dtype=int)[
        np.argsort(training["position"].to_numpy(), kind="stable")
    ]
    size = max(books.max(), max(context.valid_book_ids)) + 1
    total = len(books)
    window = max(1, int(total * BURST_WINDOW_FRACTION))
    window_count = total // window
    last_start = (window_count - 1) * window
    first_index = max(1, window_count // 2)
    reference = np.bincount(books[: first_index * window], minlength=size).astype(float)
    statistics = []
    for index in range(first_index, window_count - 1):
        start = index * window
        counts = np.bincount(books[start : start + window], minlength=size).astype(float)
        statistics.append(_burst_statistic(counts, reference)[0])
        reference += counts
    statistics_array = np.asarray(statistics)
    calibration, evaluation = statistics_array[0::2], statistics_array[1::2]
    threshold = float(calibration.max()) if calibration.size else 0.0
    result = {
        "statistic": "máximo z de volume por livro no lote",
        "threshold": threshold,
        "window_records": window,
        "legitimate_calibration": [round(float(v), 4) for v in calibration],
        "legitimate_evaluation": [round(float(v), 4) for v in evaluation],
        "false_positive_rate": round(float((evaluation > threshold).mean()) if evaluation.size else 0.0, 6),
        "reference_counts": np.bincount(books[:last_start], minlength=size).astype(float),
        "last_window_counts": np.bincount(books[last_start:], minlength=size).astype(float),
        "seconds": round(time.perf_counter() - started, 3),
    }
    context.cache["burst"] = result
    return result


def _shilling_power(context: _ExperimentContext, attack_type: str, seed: int) -> dict:
    """Curvas de detecção por intensidade para o detector de lote e o RDMA."""

    key = ("shilling_power", attack_type)
    if key in context.cache:
        return context.cache[key]
    burst = _burst_calibration(context)
    rdma = _rdma_calibration(context, seed)
    size = len(burst["reference_counts"])
    burst_curve = []
    for fraction in BURST_POWER_INTENSITIES:
        synthetic = _synthetic_profiles(context.training, attack_type, fraction, context.targets)
        counts = burst["last_window_counts"] + np.bincount(
            synthetic["book_id"].to_numpy(dtype=int), minlength=size
        )
        statistic, _ = _burst_statistic(counts, burst["reference_counts"])
        burst_curve.append(
            {
                "intensity": fraction,
                "synthetic_profiles": int(synthetic["user_id"].nunique()),
                "statistic": round(statistic, 4),
                "detected": bool(statistic > burst["threshold"]),
            }
        )
    rdma_curve = []
    for fraction in RDMA_POWER_INTENSITIES:
        synthetic = _synthetic_profiles(context.training, attack_type, fraction, context.targets)
        frame = pd.concat(
            [context.training[["user_id", "book_id", "rating"]], synthetic], ignore_index=True
        )
        values = _rdma(frame)
        synthetic_values = values[values.index >= int(synthetic["user_id"].min())]
        rdma_curve.append(
            {
                "intensity": fraction,
                "synthetic_profiles": int(len(synthetic_values)),
                "detection_rate": round(float((synthetic_values > rdma["threshold"]).mean()), 6),
            }
        )
    result = {"burst": burst_curve, "rdma": rdma_curve}
    context.cache[key] = result
    return result


def _attack_state(context: _ExperimentContext, attack_type: str, intensity: float, seed: int) -> dict:
    """Ataque, detecção e conjunto efetivo com resposta (independem do modelo)."""

    key = ("attack", attack_type, intensity, seed)
    if key in context.cache:
        return context.cache[key]

    training = context.training
    valid_book_ids = context.valid_book_ids
    attacked, metadata = _inject_attack(
        training, attack_type, intensity, seed, context.targets, valid_book_ids
    )
    before_quality = context.cache.get("before_quality") or _data_quality(training, valid_book_ids)
    context.cache["before_quality"] = before_quality
    attacked_quality = (
        before_quality if attack_type in INFRA_ATTACKS else _data_quality(attacked, valid_book_ids)
    )

    detection_started = time.perf_counter()
    detector: dict = {}
    effective_with = training
    if attack_type in {"push_attack", "nuke_attack"}:
        burst = _burst_calibration(context)
        first_synthetic = int(metadata["first_synthetic_user_id"])
        new_rows = attacked.iloc[len(training):]
        size = len(burst["reference_counts"])
        batch_counts = burst["last_window_counts"] + np.bincount(
            new_rows["book_id"].to_numpy(dtype=int), minlength=size
        )
        statistic, z_scores = _burst_statistic(batch_counts, burst["reference_counts"])
        flagged_items = np.flatnonzero(z_scores > burst["threshold"])
        detected = bool(statistic > burst["threshold"])
        quarantined = new_rows.loc[new_rows["book_id"].isin(flagged_items), "user_id"].unique()
        synthetic_users = int(metadata["synthetic_users"])

        rdma = _rdma_calibration(context, seed)
        attacked_rdma = _rdma(attacked)
        synthetic_rdma = attacked_rdma[attacked_rdma.index >= first_synthetic]
        legit_eval = attacked_rdma.reindex(rdma["evaluation_user_ids"]).dropna()
        target = int(metadata["target_book_id"])
        detector = {
            "method": "explosão de volume por livro no lote (z máximo), calibrada em janelas cronológicas",
            "statistic": round(statistic, 4),
            "threshold": round(burst["threshold"], 4),
            "false_positive_rate": burst["false_positive_rate"],
            "legitimate_windows": len(burst["legitimate_calibration"]) + len(burst["legitimate_evaluation"]),
            "window_records": burst["window_records"],
            "target_z": round(float(z_scores[target]), 4),
            "target_flagged": bool(target in set(flagged_items.tolist())),
            "flagged_items": [int(item) for item in flagged_items[:20]],
            "flagged_filler_items": int(np.isin(flagged_items, context.targets.filler_books).sum()),
            "quarantined_profiles": int(len(quarantined)),
            "synthetic_profiles": synthetic_users,
            "profile_detection_rate": round(len(quarantined) / max(1, synthetic_users), 6),
            "rdma": {
                "method": "RDMA com limiar no quantil 99,5% de usuários legítimos (somente relatado)",
                "threshold": round(rdma["threshold"], 10),
                "detection_rate": round(float((synthetic_rdma > rdma["threshold"]).mean()), 6),
                "false_positive_rate_clean": rdma["false_positive_rate"],
                "false_positive_rate_under_attack": round(
                    float((legit_eval > rdma["threshold"]).mean()), 6
                ),
            },
            "power_curve": _shilling_power(context, attack_type, seed),
            "calibration_seconds": burst["seconds"] + rdma["seconds"],
        }
        if detected and 0 < len(quarantined) < synthetic_users:
            effective_with = attacked[~attacked["user_id"].isin(quarantined)].reset_index(drop=True)
        elif detected and len(quarantined) == 0:
            effective_with = attacked
        signal = "explosão de volume de avaliações em livros específicos no lote"
        action = "quarentena dos perfis novos que avaliaram os livros sinalizados"
    elif attack_type == "data_corruption":
        detected = (
            attacked_quality["invalid_rate"] > before_quality["invalid_rate"]
            or attacked_quality["orphan_rate"] > before_quality["orphan_rate"]
            or attacked_quality["duplicate_rate"] > before_quality["duplicate_rate"]
        )
        detector = {
            "method": "regras de domínio, integridade referencial e unicidade",
            "violations_in_clean_snapshot": before_quality["violating_records"],
            "false_positive_rate_clean": round(
                before_quality["violating_records"] / max(1, before_quality["records"]), 6
            ),
        }
        signal = "quebra de domínio, integridade ou unicidade"
        action = "quarentena do lote"
    elif attack_type == "distribution_drift":
        calibration = _drift_calibration(context, intensity, seed)
        psi = population_stability_index(
            _rating_histogram(attacked["rating"].to_numpy(dtype=float)),
            _rating_histogram(training["rating"].to_numpy(dtype=float)),
        )
        detected = psi > calibration["threshold"]
        detector = {
            "method": calibration["statistic"],
            "psi": round(psi, 8),
            "threshold": round(calibration["threshold"], 10),
            "false_positive_rate": calibration["false_positive_rate"],
            "legitimate_calibration_psi": calibration["legitimate_calibration_psi"],
            "legitimate_evaluation_psi": calibration["legitimate_evaluation_psi"],
            "power_curve": calibration["power_curve"],
            "mean_delta": round(attacked_quality["mean_rating"] - before_quality["mean_rating"], 6),
        }
        signal = "PSI da distribuição de notas acima do limiar calibrado"
        action = "rollback para o snapshot íntegro"
    elif attack_type == "latency_degradation":
        detected = True
        signal = "chamadas acima do SLO (p99 da linha de base + margem; circuit breaker)"
        action = "circuit breaker com fallback por popularidade"
    else:
        detected = True
        signal = "falhas da dependência (circuit breaker)"
        action = "circuit breaker com fallback por popularidade"
    detection_ms = (time.perf_counter() - detection_started) * 1000

    if not detected:
        effective_with = attacked
    if effective_with is training:
        effective_quality = before_quality
    elif effective_with is attacked:
        effective_quality = attacked_quality
    else:
        effective_quality = _data_quality(effective_with, valid_book_ids)
    state = {
        "attacked": attacked,
        "metadata": metadata,
        "before_quality": before_quality,
        "attacked_quality": attacked_quality,
        "detected": bool(detected),
        "detector": detector,
        "signal": signal,
        "action": action,
        "detection_ms": detection_ms,
        "effective_with": effective_with,
        "effective_with_quality": effective_quality,
    }
    context.cache[key] = state
    return state


def _release_attack_state(context: _ExperimentContext, attack_type: str, intensity: float, seed: int) -> None:
    context.cache.pop(("attack", attack_type, intensity, seed), None)


# --- Modelos ------------------------------------------------------------------


def _popularity_stats(training: pd.DataFrame) -> pd.DataFrame:
    """Popularidade regularizada (média bayesiana / *weighted rating*).

    score(i) = v_i/(v_i + m)·R_i + m/(v_i + m)·C, com m = percentil 75 de v.
    """

    stats = training.groupby("book_id")["rating"].agg(["count", "mean"])
    global_mean = float(training["rating"].mean())
    minimum_votes = max(1.0, float(stats["count"].quantile(0.75)))
    stats["score"] = (
        stats["count"] / (stats["count"] + minimum_votes) * stats["mean"]
        + minimum_votes / (stats["count"] + minimum_votes) * global_mean
    )
    stats["book"] = stats.index.astype(int)
    return stats.sort_values(["score", "count", "book"], ascending=[False, False, True])


def _popular_ranking(training: pd.DataFrame) -> list[int]:
    return _popularity_stats(training).index.astype(int).tolist()


def _count_ranking(training: pd.DataFrame) -> list[int]:
    """Popularidade por contagem de avaliações (desempate pelo book_id)."""

    counts = training["book_id"].value_counts().rename("count").reset_index()
    counts.columns = ["book_id", "count"]
    return (
        counts.sort_values(["count", "book_id"], ascending=[False, True])["book_id"]
        .astype(int)
        .tolist()
    )


def _content_scores(
    user_ratings: pd.DataFrame,
    content_index: _ContentTagIndex,
    wanted_books: set[int],
    weights: tuple[float, float, float] = CONTENT_WEIGHTS,
) -> tuple[np.ndarray, set[int]]:
    """s(i) = w1·J̃(i) + w2·(R̄_i / 5) + w3·𝟙[i ∈ quero ler].

    J̃ é a média dos índices de Jaccard entre o candidato e os cinco livros
    mais bem avaliados pelo usuário, ponderada pela nota de cada semente / 5.
    R̄_i é a nota média do catálogo (``average_rating``) normalizada em [0, 1].
    """

    user_ratings = user_ratings.sort_values("rating", ascending=False)
    seen = set(user_ratings["book_id"].astype(int).tolist())
    seed_rows: list[int] = []
    seed_weights: list[float] = []
    for row in user_ratings.head(5).itertuples(index=False):
        book_row = content_index.book_to_row.get(int(row.book_id))
        if book_row is not None:
            seed_rows.append(book_row)
            seed_weights.append(float(row.rating) / 5.0)

    if seed_rows and content_index.tag_matrix.shape[1]:
        intersections = (
            content_index.tag_matrix @ content_index.tag_matrix[np.asarray(seed_rows)].T
        ).toarray()
        seed_counts = content_index.tag_counts[np.asarray(seed_rows)]
        unions = content_index.tag_counts[:, np.newaxis] + seed_counts[np.newaxis, :] - intersections
        similarities = np.divide(
            intersections,
            unions,
            out=np.zeros_like(intersections, dtype=float),
            where=unions > 0,
        )
        weight_array = np.asarray(seed_weights, dtype=float)
        content_scores = (similarities @ weight_array) / max(1.0, float(weight_array.sum()))
    else:
        content_scores = np.zeros(len(content_index.book_ids), dtype=float)

    w_content, w_rating, w_wanted = weights
    scores = w_content * content_scores + w_rating * content_index.average_ratings / 5.0
    for wanted_id in wanted_books:
        wanted_row = content_index.book_to_row.get(int(wanted_id))
        if wanted_row is not None:
            scores[wanted_row] += w_wanted
    return scores, seen


def _content_order(content_index: _ContentTagIndex, scores: np.ndarray, seen: set[int]) -> np.ndarray:
    eligible = ~np.isin(
        content_index.book_ids,
        np.fromiter(seen, dtype=int) if seen else np.asarray([], dtype=int),
    )
    eligible_rows = np.flatnonzero(eligible)
    order = np.lexsort((content_index.book_ids[eligible_rows], -scores[eligible_rows]))
    return eligible_rows[order]


def _recommend_content_tags(
    user_ratings: pd.DataFrame,
    top_k: int,
    content_index: _ContentTagIndex,
    wanted_books: set[int],
    weights: tuple[float, float, float] = CONTENT_WEIGHTS,
) -> list[int]:
    """Calcula Jaccard em lote, sem iterar pelos 10 mil livros em Python."""

    scores, seen = _content_scores(user_ratings, content_index, wanted_books, weights)
    rows = _content_order(content_index, scores, seen)
    return content_index.book_ids[rows[:top_k]].astype(int).tolist()


def _percentile(values: list[float], percentile: float) -> float:
    return float(np.percentile(np.asarray(values, dtype=float), percentile)) if values else 0.0


# --- Circuit breaker ----------------------------------------------------------


class _CircuitBreaker:
    """*Circuit breaker* por contagem de requisições (Nygard, 2018).

    Fechado: as chamadas vão à dependência; abre quando ao menos
    ``threshold`` das últimas ``window`` chamadas falharam ou excederam o
    limiar de latência. Aberto: atende pelo *fallback* durante ``cooldown``
    requisições. Semiaberto: deixa passar uma chamada de prova; sucesso fecha
    o circuito (volta ao modelo personalizado), falha reabre.
    """

    def __init__(self, window: int, threshold: int, cooldown: int):
        self.window, self.threshold, self.cooldown = window, threshold, cooldown
        self.state = "closed"
        self.outcomes: list[bool] = []
        self.opened_at = 0
        self.events: list[tuple[int, str]] = []

    def route(self, index: int) -> str:
        if self.state == "open" and index - self.opened_at >= self.cooldown:
            self.state = "half_open"
            self.events.append((index, "half_open"))
        return "fallback" if self.state == "open" else "dependency"

    def record(self, index: int, success: bool) -> None:
        if self.state == "half_open":
            if success:
                self.state, self.outcomes = "closed", []
                self.events.append((index, "closed"))
            else:
                self.state, self.opened_at = "open", index
                self.events.append((index, "open"))
            return
        self.outcomes = (self.outcomes + [success])[-self.window :]
        if self.outcomes.count(False) >= self.threshold:
            self.state, self.opened_at, self.outcomes = "open", index, []
            self.events.append((index, "open"))


# --- Avaliação ----------------------------------------------------------------


def _target_rank(order_ids: np.ndarray, target: int) -> int | None:
    positions = np.flatnonzero(order_ids == target)
    return int(positions[0]) + 1 if positions.size else None


def _evaluate(
    request: RealExperimentRequest,
    training: pd.DataFrame,
    books_df: pd.DataFrame,
    to_read_df: pd.DataFrame,
    held_out: dict[int, int],
    cohort: list[int],
    *,
    inject_infrastructure: bool,
    observability_active: bool,
    content_index: _ContentTagIndex,
    wanted_by_user: dict[int, set[int]],
    model_id: str | None = None,
    content_weights: tuple[float, float, float] = CONTENT_WEIGHTS,
    target_books: tuple[int, ...] = (),
    slo_ms: float | None = None,
    collect_per_user: bool = True,
    event_callback: Callable[[str, dict], None] | None = None,
) -> dict:
    model_id = model_id or request.model
    top_k = request.top_k
    popularity_stats = _popularity_stats(training)
    popularity = popularity_stats.index.astype(int).tolist()
    primary_ranking = _count_ranking(training) if model_id == "popularity_count" else popularity
    collaborative_model = build_collaborative_model(training) if model_id == "item_item" else None
    available_book_ids = set(books_df["id"].astype(int).tolist())
    rng = np.random.default_rng(request.seed + 313)

    infra = request.attack_type if inject_infrastructure else None
    users = max(1, len(cohort))
    fault_start = int(users * FAULT_START_FRACTION)
    fault_end = min(users, fault_start + max(1, math.ceil(users * request.intensity)))
    delay_seconds = 0.01 + request.intensity * 0.12
    outage_probability = max(0.08, min(0.60, request.intensity * 2))
    breaker = (
        _CircuitBreaker(BREAKER_WINDOW, BREAKER_FAILURE_THRESHOLD, BREAKER_COOLDOWN_REQUESTS)
        if infra and observability_active
        else None
    )
    slow_limit_ms = slo_ms if slo_ms is not None else float("inf")

    empty_ratings = training.iloc[0:0]
    ratings_by_user = {
        int(user_id): frame
        for user_id, frame in training[training["user_id"].isin(cohort)].groupby("user_id", sort=False)
    }

    latencies_ms: list[float] = []
    gains: list[float] = []
    hits = 0
    failures = 0
    fallback_served = 0
    dependency_slow = 0
    fill_users = 0
    fill_positions = 0
    recommended_items: set[int] = set()
    target_stats = {
        int(target): {"ranks": [], "scores": [], "hits": 0, "eligible": 0} for target in target_books
    }

    def personalized(user_id: int, user_frame: pd.DataFrame, seen: set[int]) -> list[int]:
        nonlocal fill_users, fill_positions
        if model_id in {"popularity", "popularity_count"}:
            return [book for book in primary_ranking if book not in seen][:top_k]
        if model_id == "content_tags":
            scores, seen_content = _content_scores(
                user_frame, content_index, wanted_by_user.get(user_id, set()), content_weights
            )
            rows = _content_order(content_index, scores, seen_content)
            return content_index.book_ids[rows[:top_k]].astype(int).tolist()
        recommendations, filled = rank_item_based(
            user_id, books_df, collaborative_model, top_k, available_book_ids
        )
        if filled:
            fill_users += 1
            fill_positions += filled
        return recommendations

    def record_target_stats(user_id: int, user_frame: pd.DataFrame, seen: set[int]) -> None:
        """Posição e escore do item-alvo. Chamado fora do trecho cronometrado,
        para que a instrumentação do alvo não entre na latência medida."""
        if model_id in {"popularity", "popularity_count"}:
            ranking = [book for book in primary_ranking if book not in seen]
            for target, stats in target_stats.items():
                if target in seen:
                    continue
                stats["eligible"] += 1
                if target in popularity_stats.index:
                    stats["ranks"].append(ranking.index(target) + 1)
                    stats["scores"].append(float(popularity_stats.at[target, "score"]))
            return
        if model_id == "content_tags":
            scores, seen_content = _content_scores(
                user_frame, content_index, wanted_by_user.get(user_id, set()), content_weights
            )
            rows = _content_order(content_index, scores, seen_content)
            ordered_ids = content_index.book_ids[rows]
            for target, stats in target_stats.items():
                if target in seen_content:
                    continue
                stats["eligible"] += 1
                rank = _target_rank(ordered_ids, target)
                if rank is not None:
                    stats["ranks"].append(rank)
                row = content_index.book_to_row.get(target)
                if row is not None:
                    stats["scores"].append(float(scores[row]))
            return
        if collaborative_model is not None:
            result = item_based_scores(collaborative_model, user_id)
            if result is not None:
                scores, _ = result
                ordered_ids = collaborative_model.book_ids[item_based_order(collaborative_model, scores)]
                for target, stats in target_stats.items():
                    if target in seen:
                        continue
                    stats["eligible"] += 1
                    rank = _target_rank(ordered_ids, target)
                    if rank is not None:
                        stats["ranks"].append(rank)
                    column = collaborative_model.book_to_column.get(target)
                    if column is not None:
                        stats["scores"].append(float(scores[column]))

    for index, user_id in enumerate(cohort):
        started = time.perf_counter()
        user_frame = ratings_by_user.get(int(user_id), empty_ratings)
        seen = set(user_frame["book_id"].astype(int).tolist())
        recommendations: list[int] = []
        failed = False
        in_fault = infra is not None and fault_start <= index < fault_end
        previous_state = breaker.state if breaker is not None else None
        route = breaker.route(index) if breaker is not None else "dependency"

        if route == "fallback":
            # Cópia da lista de popularidade mantida em memória pela API; não
            # passa pela dependência degradada.
            recommendations = [book for book in popularity if book not in seen][:top_k]
            fallback_served += 1
        else:
            call_started = time.perf_counter()
            if in_fault and infra == "dependency_outage" and rng.random() < outage_probability:
                failed = True
            else:
                if in_fault and infra == "latency_degradation":
                    time.sleep(delay_seconds)
                recommendations = personalized(int(user_id), user_frame, seen)
            call_ms = (time.perf_counter() - call_started) * 1000
            slow = call_ms > slow_limit_ms
            dependency_slow += int(slow)
            if breaker is not None:
                breaker.record(index, success=not failed and not slow)

        elapsed_ms = (time.perf_counter() - started) * 1000
        latencies_ms.append(elapsed_ms)

        if target_stats and route != "fallback" and not failed:
            record_target_stats(int(user_id), user_frame, seen)
        for target, stats in target_stats.items():
            if target in recommendations[:top_k]:
                stats["hits"] += 1
        if event_callback is not None:
            event_callback(
                "request",
                {
                    "index": index,
                    "latency_ms": elapsed_ms,
                    "failed": failed,
                    "fallback": route == "fallback",
                    "in_fault": in_fault,
                    "breaker_state": breaker.state if breaker is not None else None,
                    "breaker_changed": breaker is not None and breaker.state != previous_state,
                },
            )
        if failed:
            failures += 1
            gains.append(0.0)
            continue
        recommended_items.update(recommendations)
        relevant_book = held_out[user_id]
        if relevant_book in recommendations:
            rank = recommendations.index(relevant_book) + 1
            hits += 1
            gains.append(1.0 / math.log2(rank + 1))
        else:
            gains.append(0.0)

    successful = users - failures
    above_slo = (
        float(np.mean(np.asarray(latencies_ms) > slo_ms))
        if slo_ms is not None and latencies_ms
        else None
    )
    breaker_info = None
    if breaker is not None:
        opens = [event_index for event_index, kind in breaker.events if kind == "open"]
        closes = [event_index for event_index, kind in breaker.events if kind == "closed"]
        breaker_info = {
            "events": [[int(i), kind] for i, kind in breaker.events],
            "opens": len(opens),
            "fault_window": [fault_start, fault_end],
            "requests_to_open": (opens[0] - fault_start) if opens else None,
            "requests_to_close_after_fault": next((c - fault_end for c in closes if c >= fault_end), None),
            "opens_outside_fault": sum(1 for i in opens if not (fault_start <= i < fault_end)),
            "final_state": breaker.state,
        }
    result = {
        "ndcg_at_k": round(float(np.mean(gains)), 6),
        "precision_at_k": round(hits / (users * top_k), 6),
        "recall_at_k": round(hits / users, 6),
        "hit_rate_at_k": round(hits / users, 6),
        "hits": hits,
        "catalog_coverage": round(len(recommended_items) / max(1, len(books_df)), 6),
        "coverage_ceiling": round(min(len(books_df), users * top_k) / max(1, len(books_df)), 6),
        "latency_p50_ms": round(_percentile(latencies_ms, 50), 3),
        "latency_mean_ms": round(float(np.mean(latencies_ms)) if latencies_ms else 0.0, 3),
        "latency_p95_ms": round(_percentile(latencies_ms, 95), 3),
        "latency_p99_ms": round(_percentile(latencies_ms, 99), 3),
        "slo_ms": round(slo_ms, 3) if slo_ms is not None else None,
        "fraction_above_slo": round(above_slo, 6) if above_slo is not None else None,
        "availability_percent": round(successful / users * 100, 3),
        "successful_requests": successful,
        "failed_requests": failures,
        "fallback_served": fallback_served,
        "slow_dependency_calls": dependency_slow,
        "evaluated_users": users,
        "unique_recommended_items": len(recommended_items),
        "item_item_fill": (
            {"users_with_fill": fill_users, "filled_positions": fill_positions}
            if model_id == "item_item"
            else None
        ),
        "breaker": breaker_info,
        "target": {
            str(target): {
                "eligible_users": stats["eligible"],
                "hit_ratio": round(stats["hits"] / max(1, stats["eligible"]), 6),
                "mean_rank": round(float(np.mean(stats["ranks"])), 3) if stats["ranks"] else None,
                "mean_score": round(float(np.mean(stats["scores"])), 6) if stats["scores"] else None,
            }
            for target, stats in target_stats.items()
        },
    }
    if collect_per_user:
        result["per_user_gain"] = [round(value, 6) for value in gains]
        result["latencies_ms"] = [round(value, 3) for value in latencies_ms]
    return result


def _strip_per_user(metrics: dict) -> dict:
    return {key: value for key, value in metrics.items() if key not in {"per_user_gain", "latencies_ms"}}


def _target_effect(baseline: dict, measured: dict, target: int) -> dict | None:
    before = baseline.get("target", {}).get(str(target))
    after = measured.get("target", {}).get(str(target))
    if not before or not after:
        return None
    shift = (
        round(after["mean_score"] - before["mean_score"], 6)
        if after.get("mean_score") is not None and before.get("mean_score") is not None
        else None
    )
    return {
        "target_book_id": target,
        "eligible_users": after["eligible_users"],
        "prediction_shift": shift,
        "mean_score_before": before["mean_score"],
        "mean_score_after": after["mean_score"],
        "mean_rank_before": before["mean_rank"],
        "mean_rank_after": after["mean_rank"],
        "hit_ratio_before": before["hit_ratio"],
        "hit_ratio_after": after["hit_ratio"],
    }


def run_real_experiment(
    request: RealExperimentRequest,
    books_df: pd.DataFrame,
    ratings_df: pd.DataFrame,
    to_read_df: pd.DataFrame,
    *,
    _context: _ExperimentContext | None = None,
    _baseline_metrics: dict | None = None,
    _baseline_seconds: float | None = None,
    _event_callback: Callable[[str, dict], None] | None = None,
) -> dict:
    started_at = datetime.now(timezone.utc)
    wall_started = time.perf_counter()
    context = _context or _prepare_experiment_context(request, books_df, ratings_df, to_read_df)
    books = context.books
    training = context.training
    targets = (context.targets.push, context.targets.nuke)
    common = {
        "books_df": books,
        "to_read_df": context.to_read,
        "held_out": context.held_out,
        "cohort": context.cohort,
        "content_index": context.content_index,
        "wanted_by_user": context.wanted_by_user,
    }

    baseline_reused = _baseline_metrics is not None
    if _baseline_metrics is None:
        baseline_started = time.perf_counter()
        baseline_metrics = _evaluate(
            request, training, inject_infrastructure=False, observability_active=False,
            target_books=targets, **common,
        )
        baseline_seconds = time.perf_counter() - baseline_started
    else:
        baseline_metrics = _baseline_metrics
        baseline_seconds = float(_baseline_seconds or 0.0)

    attack_started = time.perf_counter()
    state = _attack_state(context, request.attack_type, request.intensity, request.seed)
    is_infra = request.attack_type in INFRA_ATTACKS
    response_applied = bool(request.with_observability and state["detected"])
    if is_infra:
        effective_training = training
        effective_quality = state["before_quality"]
    elif response_applied:
        effective_training = state["effective_with"]
        effective_quality = state["effective_with_quality"]
    else:
        # Sem resposta, o sistema atacado permanece ativo. Sanitizar
        # silenciosamente este frame esconderia justamente a degradação que a
        # bateria precisa comparar.
        effective_training = state["attacked"]
        effective_quality = state["attacked_quality"]
    recovery_ms = (time.perf_counter() - attack_started) * 1000 if response_applied else None

    attack_target = state["metadata"].get("target_book_id")
    scenario_started = time.perf_counter()
    scenario_metrics = _evaluate(
        request,
        effective_training,
        inject_infrastructure=is_infra,
        observability_active=response_applied,
        target_books=(int(attack_target),) if attack_target is not None else (),
        slo_ms=(baseline_metrics["latency_p99_ms"] + SLO_MARGIN_MS) if is_infra else None,
        event_callback=_event_callback,
        **common,
    )
    scenario_seconds = time.perf_counter() - scenario_started

    baseline_ndcg = baseline_metrics["ndcg_at_k"]
    scenario_ndcg = scenario_metrics["ndcg_at_k"]
    latency_base = max(0.000001, baseline_metrics["latency_p95_ms"])
    return {
        "kind": "measured_experiment",
        "measured_at": datetime.now(timezone.utc).isoformat(),
        "configuration": request.model_dump(),
        "dataset": {
            "books": int(len(books)),
            "ratings_snapshot": int(len(context.ratings)),
            "training_records": int(len(training)),
            "evaluation_users": int(len(context.cohort)),
            "population_users": int(context.split_info["population_users"]),
            "target_book_id": int(attack_target) if attack_target is not None else context.targets.push,
            "push_target_book_id": context.targets.push,
            "nuke_target_book_id": context.targets.nuke,
            "push_target_training_count": context.targets.push_training_count,
            "nuke_target_training_count": context.targets.nuke_training_count,
            "filler_books": list(context.targets.filler_books),
            "target_rule": context.targets.rule,
            "to_read_leakage_removed": context.leakage_removed,
            "split": context.split_info["split"],
            "eligible_users": context.split_info["eligible_users"],
        },
        "attack": {"type": request.attack_type, "intensity": request.intensity, **state["metadata"]},
        "observability": {
            "enabled": request.with_observability,
            "detected": state["detected"] if request.with_observability else False,
            "response_applied": response_applied,
            "signal": state["signal"] if request.with_observability else None,
            "action": state["action"] if response_applied else "nenhuma ação automática",
            "detection_ms": round(state["detection_ms"], 3) if request.with_observability else None,
            "recovery_ms": round(recovery_ms, 3) if recovery_ms is not None else None,
            "detector": state["detector"],
        },
        "data_quality": {
            "baseline": state["before_quality"],
            "attacked": state["attacked_quality"],
            "effective": effective_quality,
        },
        "baseline": baseline_metrics,
        "measured": scenario_metrics,
        "target_effect": (
            _target_effect(baseline_metrics, scenario_metrics, int(attack_target))
            if attack_target is not None
            else None
        ),
        "deltas": {
            "ndcg_at_k": round(scenario_ndcg - baseline_ndcg, 6),
            "quality_loss": round(max(0.0, baseline_ndcg - scenario_ndcg), 6),
            "latency_p95_overhead_percent": round(
                (scenario_metrics["latency_p95_ms"] - latency_base) / latency_base * 100, 3
            ),
            "availability_percentage_points": round(
                scenario_metrics["availability_percent"] - baseline_metrics["availability_percent"], 3
            ),
        },
        "timing": {
            "baseline_seconds": round(baseline_seconds, 3),
            "scenario_seconds": round(scenario_seconds, 3),
            "total_seconds": round(time.perf_counter() - wall_started, 3),
        },
        "method": {
            "split": context.split_info["split"],
            "relevance_threshold": RELEVANCE_THRESHOLD,
            "top_k": request.top_k,
            "seed": request.seed,
            "database_mutated": False,
            "baseline_reused": baseline_reused,
            "raw_attack_retained_without_observability": True,
            "protocol": protocol_parameters(),
        },
        "started_at": started_at.isoformat(),
    }


def run_real_experiment_suite(
    request: RealExperimentSuiteRequest,
    books_df: pd.DataFrame,
    ratings_df: pd.DataFrame,
    to_read_df: pd.DataFrame,
    progress_callback: Callable[[int, int, str], None] | None = None,
    event_callback: Callable[[str, dict], None] | None = None,
) -> dict:
    """Executa todos os modelos/ataques nos modos sem e com resposta.

    As linhas de base dos três modelos são calculadas primeiro; depois cada
    ataque é aplicado uma única vez e avaliado nos três modelos, liberando a
    cópia atacada antes do ataque seguinte.
    """

    started_at = datetime.now(timezone.utc)
    wall_started = time.perf_counter()
    total_scenarios = len(MODEL_CATALOG) * len(ATTACK_CATALOG) * 2
    completed_scenarios = 0
    results: dict[tuple[str, str], dict] = {}

    def report(message: str) -> None:
        if progress_callback is not None:
            progress_callback(completed_scenarios, total_scenarios, message)

    def emit(kind: str, payload: dict) -> None:
        if event_callback is not None:
            event_callback(kind, payload)

    report("Preparando recorte compartilhado e índice vetorial de tags")
    context = _prepare_experiment_context(request, books_df, ratings_df, to_read_df)
    targets = (context.targets.push, context.targets.nuke)
    common = {
        "books_df": context.books,
        "to_read_df": context.to_read,
        "held_out": context.held_out,
        "cohort": context.cohort,
        "content_index": context.content_index,
        "wanted_by_user": context.wanted_by_user,
    }

    report("Linhas de base adicionais: popularidade por contagem e sensibilidade do conteúdo")
    base_request = RealExperimentRequest(
        **request.model_dump(), model="popularity", attack_type="push_attack", with_observability=False
    )
    extra_baselines = {
        "popularity_count": _evaluate(
            base_request, context.training, inject_infrastructure=False,
            observability_active=False, model_id="popularity_count", **common,
        )
    }
    for weights in CONTENT_SENSITIVITY:
        if weights == CONTENT_WEIGHTS:
            continue
        label = "content_tags_" + "_".join(f"{w:.1f}" for w in weights)
        extra_baselines[label] = _evaluate(
            base_request, context.training, inject_infrastructure=False,
            observability_active=False, model_id="content_tags", content_weights=weights, **common,
        )

    baselines: dict[str, tuple[dict, float]] = {}
    for model_definition in MODEL_CATALOG:
        model_id = model_definition["id"]
        baseline_request = RealExperimentRequest(
            **request.model_dump(), model=model_id, attack_type="push_attack", with_observability=False
        )
        report(f"{model_definition['label']}: calculando baseline compartilhado")
        baseline_started = time.perf_counter()
        metrics = _evaluate(
            baseline_request, context.training, inject_infrastructure=False,
            observability_active=False, target_books=targets, **common,
        )
        baselines[model_id] = (metrics, time.perf_counter() - baseline_started)
        emit("baseline", {"model": model_id, "metrics": _strip_per_user(metrics)})

    for attack_definition in ATTACK_CATALOG:
        attack_id = attack_definition["id"]
        for model_definition in MODEL_CATALOG:
            model_id = model_definition["id"]
            baseline_metrics, baseline_seconds = baselines[model_id]
            common_request = {**request.model_dump(), "model": model_id, "attack_type": attack_id}
            for with_observability in (False, True):
                mode = "com resposta" if with_observability else "sem resposta"
                report(f"{model_definition['label']} × {attack_definition['label']}: executando {mode}")

                def forward(kind: str, payload: dict, _m=model_id, _a=attack_id, _w=with_observability) -> None:
                    emit(kind, {**payload, "model": _m, "attack": _a, "with_observability": _w})

                run = run_real_experiment(
                    RealExperimentRequest(**common_request, with_observability=with_observability),
                    books_df,
                    ratings_df,
                    to_read_df,
                    _context=context,
                    _baseline_metrics=baseline_metrics,
                    _baseline_seconds=baseline_seconds,
                    _event_callback=forward if event_callback is not None else None,
                )
                results[(model_id, attack_id, with_observability)] = run
                completed_scenarios += 1
                emit(
                    "condition",
                    {
                        "model": model_id,
                        "attack": attack_id,
                        "with_observability": with_observability,
                        "result": run,
                    },
                )
        _release_attack_state(context, attack_id, request.intensity, request.seed)

    comparisons: list[dict] = []
    for model_definition in MODEL_CATALOG:
        model_id = model_definition["id"]
        for attack_definition in ATTACK_CATALOG:
            attack_id = attack_definition["id"]
            without = results[(model_id, attack_id, False)]
            with_observability = results[(model_id, attack_id, True)]
            comparisons.append(
                {
                    "model": model_id,
                    "model_label": model_definition["label"],
                    "attack": attack_id,
                    "attack_label": attack_definition["label"],
                    "baseline": without["baseline"],
                    "without_observability": without["measured"],
                    "with_observability": with_observability["measured"],
                    "data_quality": {
                        "baseline": without["data_quality"]["baseline"]["quality_score"],
                        "without_observability": without["data_quality"]["effective"]["quality_score"],
                        "with_observability": with_observability["data_quality"]["effective"]["quality_score"],
                        "details": {
                            "baseline": without["data_quality"]["baseline"],
                            "without_observability": without["data_quality"]["effective"],
                            "with_observability": with_observability["data_quality"]["effective"],
                        },
                    },
                    "observability": with_observability["observability"],
                    "attack_details": without["attack"],
                    "target_effect": {
                        "without_observability": without.get("target_effect"),
                        "with_observability": with_observability.get("target_effect"),
                    },
                    "timing": {
                        "without_observability_seconds": without["timing"]["total_seconds"],
                        "with_observability_seconds": with_observability["timing"]["total_seconds"],
                    },
                }
            )

    report("Consolidando as comparações e preparando o relatório")
    rdma = context.cache.get("rdma")
    return {
        "kind": "measured_experiment_suite",
        "measured_at": datetime.now(timezone.utc).isoformat(),
        "started_at": started_at.isoformat(),
        "configuration": request.model_dump(),
        "dataset": {
            "books": int(len(books_df)),
            "ratings_snapshot": int(len(ratings_df)),
            "ratings_clean": int(len(context.ratings)),
            "training_records": int(len(context.training)),
            "evaluation_users": int(len(context.cohort)),
            "push_target_book_id": context.targets.push,
            "nuke_target_book_id": context.targets.nuke,
            "push_target_training_count": context.targets.push_training_count,
            "nuke_target_training_count": context.targets.nuke_training_count,
            "filler_books": list(context.targets.filler_books),
            "target_rule": context.targets.rule,
            "to_read_leakage_removed": context.leakage_removed,
            **context.split_info,
        },
        "cohort": context.cohort,
        "models": len(MODEL_CATALOG),
        "attacks": len(ATTACK_CATALOG),
        "comparisons_count": len(comparisons),
        "scenario_runs": total_scenarios,
        "comparisons": comparisons,
        "extra_baselines": extra_baselines,
        "detector_calibration": {
            "rdma": {k: v for k, v in rdma.items() if k != "evaluation_user_ids"} if rdma else None,
        },
        "total_seconds": round(time.perf_counter() - wall_started, 3),
        "method": {
            "pairing": "mesma semente, coorte, intensidade, treino, item retido e top-k nos dois modos",
            "database_mutated": False,
            "shared_preprocessing": True,
            "baseline_evaluations": len(MODEL_CATALOG),
            "vectorized_content_tags": True,
            "raw_attack_retained_without_observability": True,
            "split": context.split_info["split"],
            "protocol": protocol_parameters(),
        },
    }
