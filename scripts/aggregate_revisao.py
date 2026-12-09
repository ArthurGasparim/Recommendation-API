"""Agrega as sementes da bateria da revisão em tabelas e estatísticas.

Entradas: ``<execucoes>/seed_*.json.gz`` (scripts/run_revisao_suite.py).
Saídas em ``<saida>``:

* ``condicoes_por_semente.csv``: uma linha por semente × modelo × cenário ×
  estado (inicial, sem resposta, com resposta);
* ``condicoes_agregadas.csv``: média ± desvio-padrão entre sementes, IC 95%
  por bootstrap sobre unidades usuário-semente (NDCG) e IC de Wilson (Hit
  Rate) para as 36 condições experimentais e as linhas de base;
* ``comparacoes_pareadas.csv``: diferenças pareadas de NDCG (sem e com
  resposta menos o estado inicial) com IC 95% por bootstrap pareado;
* ``modelos_pareados.csv``: diferenças de NDCG inicial entre modelos;
* ``latencia_por_modelo.csv`` e ``latencia_conjunta.csv``;
* ``detectores.csv``, ``curvas_de_poder.csv``, ``alvo.csv``,
  ``qualidade_dados.csv``, ``item_item_preenchimento.csv``;
* ``material_suplementar.xlsx`` com todas as tabelas;
* ``resumo.json`` com os números citados no texto.
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

STATES = {"baseline": "inicial", "without_observability": "sem resposta", "with_observability": "com resposta"}
BOOTSTRAP = 2000
CHUNK = 100


def wilson(hits: int, total: int, z: float = 1.959964) -> tuple[float, float]:
    if total == 0:
        return (float("nan"), float("nan"))
    p = hits / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return centre - half, centre + half


def bootstrap_mean(values: np.ndarray, rng: np.random.Generator) -> tuple[float, float]:
    values = np.asarray(values, dtype=float)
    if values.size == 0:
        return (float("nan"), float("nan"))
    if np.all(values == values[0]):
        return float(values[0]), float(values[0])
    means = []
    for _ in range(BOOTSTRAP // CHUNK):
        index = rng.integers(0, values.size, size=(CHUNK, values.size))
        means.append(values[index].mean(axis=1))
    means = np.concatenate(means)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def load_runs(directory: Path) -> list[dict]:
    runs = []
    for path in sorted(directory.glob("seed_*.json.gz"), key=lambda p: int(p.stem.split("_")[1].split(".")[0])):
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            runs.append(json.load(handle))
    if not runs:
        raise SystemExit(f"Nenhuma semente em {directory}")
    return runs


def metric_row(seed: int, model: str, attack: str, state: str, metrics: dict, quality: dict | None) -> dict:
    row = {
        "semente": seed,
        "modelo": model,
        "cenario": attack,
        "estado": state,
        "ndcg_at_10": metrics["ndcg_at_k"],
        "precision_at_10": metrics["precision_at_k"],
        "recall_at_10": metrics["recall_at_k"],
        "hit_rate_at_10": metrics["hit_rate_at_k"],
        "acertos": metrics.get("hits"),
        "usuarios": metrics["evaluated_users"],
        "cobertura": metrics["catalog_coverage"],
        "teto_cobertura": metrics.get("coverage_ceiling"),
        "cobertura_normalizada": (
            metrics["catalog_coverage"] / metrics["coverage_ceiling"] if metrics.get("coverage_ceiling") else None
        ),
        "itens_distintos": metrics["unique_recommended_items"],
        "latencia_p50_ms": metrics["latency_p50_ms"],
        "latencia_media_ms": metrics.get("latency_mean_ms"),
        "latencia_p95_ms": metrics["latency_p95_ms"],
        "latencia_p99_ms": metrics["latency_p99_ms"],
        "slo_ms": metrics.get("slo_ms"),
        "fracao_acima_slo": metrics.get("fraction_above_slo"),
        "disponibilidade_pct": metrics["availability_percent"],
        "falhas": metrics["failed_requests"],
        "atendidas_fallback": metrics.get("fallback_served"),
        "chamadas_lentas": metrics.get("slow_dependency_calls"),
    }
    breaker = metrics.get("breaker") or {}
    row.update(
        {
            "breaker_aberturas": breaker.get("opens"),
            "breaker_reqs_ate_abrir": breaker.get("requests_to_open"),
            "breaker_reqs_ate_fechar_apos_falha": breaker.get("requests_to_close_after_fault"),
            "breaker_aberturas_fora_da_falha": breaker.get("opens_outside_fault"),
        }
    )
    fill = metrics.get("item_item_fill") or {}
    row.update(
        {
            "item_item_usuarios_com_preenchimento": fill.get("users_with_fill"),
            "item_item_posicoes_preenchidas": fill.get("filled_positions"),
        }
    )
    if quality:
        row.update(
            {
                "indice_qualidade_uniao": quality["quality_score"],
                "indice_qualidade_soma": quality.get("quality_score_sum"),
                "registros": quality["records"],
                "invalidas": quality["invalid_records"],
                "orfas": quality["orphan_records"],
                "duplicadas": quality["duplicate_records"],
                "com_alguma_violacao": quality.get("violating_records"),
                "invalidas_e_duplicadas": quality.get("invalid_and_duplicate"),
                "orfas_e_duplicadas": quality.get("orphan_and_duplicate"),
                "media_notas": quality["mean_rating"],
            }
        )
    return row


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--execucoes", type=Path, default=Path("revisao/resultados/execucoes"))
    parser.add_argument("--saida", type=Path, default=Path("revisao/resultados"))
    options = parser.parse_args()
    runs = load_runs(options.execucoes)
    options.saida.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(20261209)

    rows: list[dict] = []
    gains: dict[tuple[str, str, str], list[np.ndarray]] = {}
    latencies: dict[tuple[str, str, str], list[np.ndarray]] = {}
    target_rows, detector_rows, power_rows, fill_rows = [], [], [], []
    extra_rows = []

    for run in runs:
        seed = run["seed"]
        for name, metrics in run.get("extra_baselines", {}).items():
            extra_rows.append(metric_row(seed, name, "linha de base adicional", "inicial", metrics, None))
            gains.setdefault((name, "-", "inicial"), []).append(np.asarray(metrics["per_user_gain"]))
        for comparison in run["comparisons"]:
            model, attack = comparison["model"], comparison["attack"]
            details = comparison["data_quality"]["details"]
            for key, state in STATES.items():
                metrics = comparison[key]
                rows.append(metric_row(seed, model, attack, state, metrics, details[key]))
                gains.setdefault((model, attack, state), []).append(np.asarray(metrics["per_user_gain"]))
                latencies.setdefault((model, attack, state), []).append(np.asarray(metrics["latencies_ms"]))
            for mode_key, mode in (("without_observability", "sem resposta"), ("with_observability", "com resposta")):
                effect = (comparison.get("target_effect") or {}).get(mode_key)
                if effect:
                    target_rows.append({"semente": seed, "modelo": model, "cenario": attack, "estado": mode, **effect})
            detector = comparison["observability"].get("detector") or {}
            if model == "popularity" and detector:
                flat = {k: v for k, v in detector.items() if not isinstance(v, (dict, list))}
                rdma = detector.get("rdma") or {}
                flat.update({f"rdma_{k}": v for k, v in rdma.items() if not isinstance(v, (dict, list))})
                flat.update(
                    {
                        "detectado": comparison["observability"]["detected"],
                        "lote_injetado": comparison["attack_details"].get("injected_records"),
                        "perfis_sinteticos": comparison["attack_details"].get("synthetic_users"),
                    }
                )
                detector_rows.append({"semente": seed, "cenario": attack, **flat})
                curves = detector.get("power_curve")
                if isinstance(curves, dict):
                    for detector_name, points in curves.items():
                        for point in points:
                            power_rows.append({"semente": seed, "cenario": attack, "detector": detector_name, **point})
                elif isinstance(curves, list):
                    for point in curves:
                        power_rows.append({"semente": seed, "cenario": attack, "detector": "psi", **point})

    per_seed = pd.DataFrame(rows)
    per_seed.to_csv(options.saida / "condicoes_por_semente.csv", index=False)
    extras = pd.DataFrame(extra_rows)

    numeric = [c for c in per_seed.columns if c not in {"semente", "modelo", "cenario", "estado"}]

    def summarize(frame: pd.DataFrame, keys: list[str], gain_key) -> list[dict]:
        out = []
        for group, block in frame.groupby(keys, sort=False):
            group = group if isinstance(group, tuple) else (group,)
            record = dict(zip(keys, group))
            record["sementes"] = int(block["semente"].nunique())
            for column in numeric:
                if column in block and pd.api.types.is_numeric_dtype(block[column]) and block[column].notna().any():
                    record[f"{column}_media"] = float(block[column].mean())
                    record[f"{column}_dp"] = float(block[column].std(ddof=1)) if len(block) > 1 else 0.0
            pooled = np.concatenate(gains[gain_key(record)])
            low, high = bootstrap_mean(pooled, rng)
            record["ndcg_ic95_inf"], record["ndcg_ic95_sup"] = low, high
            total_hits = int(block["acertos"].sum())
            total_users = int(block["usuarios"].sum())
            record["hit_rate_agregado"] = total_hits / total_users
            record["hit_rate_wilson_inf"], record["hit_rate_wilson_sup"] = wilson(total_hits, total_users)
            record["acertos_totais"], record["avaliacoes_totais"] = total_hits, total_users
            out.append(record)
        return out

    aggregated = pd.DataFrame(
        summarize(per_seed, ["modelo", "cenario", "estado"], lambda r: (r["modelo"], r["cenario"], r["estado"]))
    )
    aggregated.to_csv(options.saida / "condicoes_agregadas.csv", index=False)

    baseline_rows = per_seed[(per_seed["estado"] == "inicial") & (per_seed["cenario"] == "push_attack")]
    baselines = pd.DataFrame(
        summarize(baseline_rows, ["modelo"], lambda r: (r["modelo"], "push_attack", "inicial"))
        + (summarize(extras, ["modelo"], lambda r: (r["modelo"], "-", "inicial")) if not extras.empty else [])
    )
    baselines.to_csv(options.saida / "linhas_de_base.csv", index=False)

    def paired(a: list[np.ndarray], b: list[np.ndarray]) -> dict:
        diff = np.concatenate(a) - np.concatenate(b)
        low, high = bootstrap_mean(diff, rng)
        per_seed_diff = np.array([x.mean() - y.mean() for x, y in zip(a, b)])
        return {
            "diferenca_media": float(diff.mean()),
            "ic95_inf": low,
            "ic95_sup": high,
            "sementes_com_queda": int((per_seed_diff < 0).sum()),
            "sementes_iguais": int((per_seed_diff == 0).sum()),
            "sementes_com_aumento": int((per_seed_diff > 0).sum()),
            "identico_em_todas": bool(np.all(diff == 0)),
            "classificacao": (
                "igual" if np.all(diff == 0)
                else "queda" if high < 0
                else "aumento" if low > 0
                else "sem diferença detectável"
            ),
        }

    paired_rows = []
    for (model, attack) in per_seed[["modelo", "cenario"]].drop_duplicates().itertuples(index=False):
        base = gains[(model, attack, "inicial")]
        for state in ("sem resposta", "com resposta"):
            paired_rows.append({"modelo": model, "cenario": attack, "comparacao": f"{state} − inicial", **paired(gains[(model, attack, state)], base)})
    pd.DataFrame(paired_rows).to_csv(options.saida / "comparacoes_pareadas.csv", index=False)

    model_names = ["popularity", "content_tags", "item_item"] + [k[0] for k in gains if k[1] == "-"]
    base_gain = {m: gains[(m, "push_attack", "inicial")] for m in ["popularity", "content_tags", "item_item"]}
    base_gain.update({k[0]: v for k, v in gains.items() if k[1] == "-"})
    model_pairs = []
    names = list(base_gain)
    for i, first in enumerate(names):
        for second in names[i + 1 :]:
            model_pairs.append({"modelo_a": first, "modelo_b": second, **paired(base_gain[first], base_gain[second])})
    pd.DataFrame(model_pairs).to_csv(options.saida / "modelos_pareados.csv", index=False)

    latency_rows = []
    for (model, attack, state), arrays in latencies.items():
        if attack not in {"latency_degradation", "dependency_outage"}:
            continue
        pooled = np.concatenate(arrays)
        latency_rows.append(
            {
                "modelo": model, "cenario": attack, "estado": state,
                "p50_ms": float(np.percentile(pooled, 50)),
                "media_ms": float(pooled.mean()),
                "p95_ms": float(np.percentile(pooled, 95)),
                "p99_ms": float(np.percentile(pooled, 99)),
                "requisicoes": int(pooled.size),
            }
        )
    pd.DataFrame(latency_rows).to_csv(options.saida / "latencia_por_modelo.csv", index=False)
    joint = []
    for attack in ("latency_degradation", "dependency_outage"):
        for state in STATES.values():
            pooled = np.concatenate([np.concatenate(v) for (m, a, s), v in latencies.items() if a == attack and s == state])
            joint.append({"cenario": attack, "estado": state, "p50_ms": float(np.percentile(pooled, 50)),
                          "media_ms": float(pooled.mean()), "p95_ms": float(np.percentile(pooled, 95)),
                          "requisicoes": int(pooled.size)})
    pd.DataFrame(joint).to_csv(options.saida / "latencia_conjunta.csv", index=False)

    targets = pd.DataFrame(target_rows)
    detectors = pd.DataFrame(detector_rows)
    powers = pd.DataFrame(power_rows)
    targets.to_csv(options.saida / "alvo.csv", index=False)
    detectors.to_csv(options.saida / "detectores.csv", index=False)
    powers.to_csv(options.saida / "curvas_de_poder.csv", index=False)
    quality = per_seed[per_seed["cenario"] == "data_corruption"][
        ["semente", "modelo", "estado", "registros", "invalidas", "orfas", "duplicadas", "com_alguma_violacao",
         "invalidas_e_duplicadas", "orfas_e_duplicadas", "indice_qualidade_uniao", "indice_qualidade_soma"]
    ]
    quality[quality["modelo"] == "popularity"].to_csv(options.saida / "qualidade_dados.csv", index=False)

    with pd.ExcelWriter(options.saida / "material_suplementar.xlsx") as writer:
        readme = pd.DataFrame(
            {
                "Aba": ["agregadas", "por_semente", "pareadas", "modelos", "linhas_de_base", "latencia", "latencia_conjunta",
                        "alvo", "detectores", "curvas_de_poder", "qualidade_dados"],
                "Conteúdo": [
                    "36 condições experimentais (3 modelos × 6 cenários × 2 condições) e estado inicial: média, DP, IC 95%",
                    "Valores por semente",
                    "Diferenças pareadas de NDCG@10 em relação ao estado inicial, IC 95% por bootstrap",
                    "Diferenças pareadas de NDCG@10 inicial entre modelos",
                    "Estado inicial dos modelos, popularidade por contagem e sensibilidade dos pesos do conteúdo",
                    "Latência por modelo (distribuição de todas as sementes)",
                    "Latência da distribuição conjunta dos três modelos",
                    "Efeito de push e nuke sobre o item-alvo",
                    "Detectores: estatística, limiar, taxa de falsos positivos e detecção",
                    "Detecção por intensidade",
                    "Contagens absolutas por violação na corrupção",
                ],
            }
        )
        readme.to_excel(writer, sheet_name="leia-me", index=False)
        aggregated.to_excel(writer, sheet_name="agregadas", index=False)
        per_seed.to_excel(writer, sheet_name="por_semente", index=False)
        pd.DataFrame(paired_rows).to_excel(writer, sheet_name="pareadas", index=False)
        pd.DataFrame(model_pairs).to_excel(writer, sheet_name="modelos", index=False)
        baselines.to_excel(writer, sheet_name="linhas_de_base", index=False)
        pd.DataFrame(latency_rows).to_excel(writer, sheet_name="latencia", index=False)
        pd.DataFrame(joint).to_excel(writer, sheet_name="latencia_conjunta", index=False)
        targets.to_excel(writer, sheet_name="alvo", index=False)
        detectors.to_excel(writer, sheet_name="detectores", index=False)
        powers.to_excel(writer, sheet_name="curvas_de_poder", index=False)
        quality.to_excel(writer, sheet_name="qualidade_dados", index=False)

    first = runs[0]
    summary = {
        "sementes": [run["seed"] for run in runs],
        "usuarios_por_semente": first["dataset"]["evaluation_users"],
        "dados": first.get("dataset_loading"),
        "registros_treino_media": float(np.mean([r["dataset"]["training_records"] for r in runs])),
        "usuarios_elegiveis": first["dataset"].get("eligible_users"),
        "vazamento_quero_ler_removido_total": int(sum(r["dataset"].get("to_read_leakage_removed", 0) for r in runs)),
        "tempo_por_semente_s": float(np.mean([r.get("wall_seconds", r["total_seconds"]) for r in runs])),
        "alvos": [
            {k: r["dataset"][k] for k in ("push_target_book_id", "push_target_training_count", "nuke_target_book_id", "nuke_target_training_count")}
            for r in runs
        ],
    }
    (options.saida / "resumo.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{len(runs)} sementes agregadas em {options.saida}")


if __name__ == "__main__":
    main()
