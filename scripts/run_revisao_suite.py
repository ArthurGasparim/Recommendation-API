"""Bateria medida da revisão do artigo, em várias sementes.

Uso típico (base completa, coorte de 1.000 usuários, 30 sementes):

    python scripts/run_revisao_suite.py \\
        --data-dir revisao/dados_goodbooks_atual --seeds 1-30 --users 1000 \\
        --split leave_last_out --workers 4 --out-dir revisao/resultados/execucoes

Cada semente gera ``seed_<n>.json.gz`` com o resultado completo da bateria
(inclusive ganhos por usuário para o bootstrap). ``ambiente.json`` registra
commit, hashes SHA-256 dos CSVs, versões, sistema operacional, CPU e RAM.
Com ``--metrics-port`` (uma única semente por vez), o processo expõe métricas
Prometheus em /metrics e grava os eventos com carimbo de tempo em
``eventos_seed_<n>.jsonl`` para medir o tempo até o disparo dos alertas.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def parse_seeds(text: str) -> list[int]:
    seeds: list[int] = []
    for part in text.split(","):
        if "-" in part:
            start, end = part.split("-")
            seeds.extend(range(int(start), int(end) + 1))
        elif part:
            seeds.append(int(part))
    return seeds


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_dataset(data_dir: Path):
    """Lê o Goodbooks-10k (versão 2017 ou atual) e consolida duplicatas.

    Regra de consolidação: pares (usuário, livro) repetidos recebem a média
    das notas, arredondada com meia unidade para cima (floor(x + 0,5)) e
    limitada a [1, 5]. A posição de chegada é a ordem das linhas do arquivo
    (na versão atual, cronológica); o par consolidado mantém a primeira
    posição.
    """

    import numpy as np
    import pandas as pd

    from recommender import attach_tags_to_books, create_useful_book_dataframe

    books_source = pd.read_csv(data_dir / "books.csv")
    if "goodreads_book_id" in books_source.columns:
        schema = "atual (book_id interno, goodreads_book_id externo, ratings em ordem cronológica)"
        books_source = books_source.rename(columns={"book_id": "id", "goodreads_book_id": "book_id"})
    else:
        schema = "2017 (id interno, book_id externo, ratings ordenadas por livro)"
    books = create_useful_book_dataframe(books_source)
    valid_book_ids = set(books["id"].astype(int))
    book_tags = pd.read_csv(data_dir / "book_tags.csv")
    book_tags = book_tags.groupby(["goodreads_book_id", "tag_id"], as_index=False, sort=False)["count"].max()
    books = attach_tags_to_books(books, book_tags)

    raw = pd.read_csv(data_dir / "ratings.csv", usecols=["user_id", "book_id", "rating"])
    raw_rows = len(raw)
    raw["position"] = np.arange(raw_rows, dtype=np.int64)
    raw = raw[raw["book_id"].isin(valid_book_ids)]
    duplicated_rows = int(raw.duplicated(["user_id", "book_id"], keep=False).sum())
    grouped = raw.groupby(["user_id", "book_id"], as_index=False, sort=False).agg(
        rating=("rating", "mean"), position=("position", "min")
    )
    half_up = np.floor(grouped["rating"] + 0.5)
    bankers = grouped["rating"].round()
    ratings = grouped.assign(rating=half_up.clip(1, 5).astype(int))
    to_read = pd.read_csv(data_dir / "to_read.csv")
    to_read = to_read[to_read["book_id"].isin(valid_book_ids)]
    info = {
        "schema": schema,
        "books": int(len(books)),
        "ratings_raw_rows": int(raw_rows),
        "ratings_rows_in_duplicated_pairs": duplicated_rows,
        "ratings_rows_removed_by_consolidation": int(len(raw) - len(ratings)),
        "pairs_with_fractional_mean": int((grouped["rating"] % 1 != 0).sum()),
        "pairs_where_half_up_differs_from_bankers": int((half_up != bankers).sum()),
        "ratings_persisted": int(len(ratings)),
        "users": int(ratings["user_id"].nunique()),
        "book_tags_rows": int(len(book_tags)),
        "to_read_rows": int(len(to_read)),
        "rounding_rule": "média dos pares repetidos, floor(x + 0,5), limitada a [1, 5]",
        "max_ratings_per_book": int(ratings["book_id"].value_counts().max()),
        "median_ratings_per_book": float(ratings["book_id"].value_counts().median()),
    }
    return books, ratings, to_read, info


def environment(data_dir: Path, workers: int, threads: int) -> dict:
    def run(command: list[str]) -> str:
        try:
            return subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
        except Exception as error:  # noqa: BLE001 - registro best effort
            return f"indisponível: {error}"

    cpu = "desconhecida"
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    memory_kb = None
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal"):
                memory_kb = int(line.split()[1])
    except OSError:
        pass
    return {
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "git_commit": run(["git", "rev-parse", "HEAD"]),
        "git_dirty_files": run(["git", "status", "--porcelain", "--", "experiments", "recommender.py", "scripts/run_revisao_suite.py"]),
        "python": sys.version,
        "platform": platform.platform(),
        "cpu": cpu,
        "logical_cpus": os.cpu_count(),
        "memory_gib": round(memory_kb / 1024 / 1024, 2) if memory_kb else None,
        "workers": workers,
        "blas_threads_per_worker": threads,
        "pip_freeze": run([sys.executable, "-m", "pip", "freeze"]).splitlines(),
        "data_dir": str(data_dir),
        "data_sha256": {path.name: sha256_of(path) for path in sorted(data_dir.glob("*.csv"))},
    }


_DATA = None


def _init_worker(data_dir: str) -> None:
    global _DATA
    sys.path.insert(0, str(ROOT))
    _DATA = load_dataset(Path(data_dir))


class _PrometheusBridge:
    """Publica o andamento da bateria como métricas Prometheus."""

    def __init__(self, port: int, events_path: Path):
        from prometheus_client import Counter, Gauge, Histogram, start_http_server

        labels = ["model", "attack", "mode"]
        self.latency = Histogram(
            "revisao_request_latency_seconds",
            "Latência por requisição da bateria",
            labels,
            buckets=(0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.15, 0.25, 0.5, 1.0),
        )
        self.requests = Counter("revisao_requests_total", "Requisições da bateria", labels + ["outcome"])
        self.fault = Gauge("revisao_fault_active", "Janela de falha injetada ativa", labels)
        self.breaker = Gauge("revisao_breaker_open", "Circuit breaker aberto (1) ou não (0)", labels)
        self.ndcg = Gauge("revisao_ndcg_at_10", "NDCG@10 da condição", labels)
        self.quality = Gauge("revisao_data_quality_score", "Índice de qualidade dos dados efetivo", labels)
        self.detector = Gauge("revisao_detector_statistic", "Estatística do detector de dados", ["attack"])
        self.threshold = Gauge("revisao_detector_threshold", "Limiar calibrado do detector", ["attack"])
        self.availability = Gauge("revisao_availability_ratio", "Disponibilidade da condição", labels)
        self.events = events_path.open("a", encoding="utf-8")
        start_http_server(port)

    def log(self, kind: str, payload: dict) -> None:
        self.events.write(json.dumps({"t": time.time(), "kind": kind, **payload}, ensure_ascii=False) + "\n")
        self.events.flush()

    def __call__(self, kind: str, payload: dict) -> None:
        if kind == "request":
            labels = (payload["model"], payload["attack"], "com" if payload["with_observability"] else "sem")
            self.latency.labels(*labels).observe(payload["latency_ms"] / 1000)
            outcome = "failure" if payload["failed"] else ("fallback" if payload["fallback"] else "success")
            self.requests.labels(*labels, outcome).inc()
            previous = self.fault.labels(*labels)._value.get()
            self.fault.labels(*labels).set(1 if payload["in_fault"] else 0)
            if bool(previous) != bool(payload["in_fault"]):
                self.log("fault_start" if payload["in_fault"] else "fault_end", {"labels": labels})
            if payload["breaker_state"] is not None:
                self.breaker.labels(*labels).set(1 if payload["breaker_state"] == "open" else 0)
                if payload["breaker_changed"]:
                    self.log("breaker", {"labels": labels, "state": payload["breaker_state"]})
            # Ritmo de produção: 20 ms entre requisições para que o
            # Prometheus (raspagem de 1 s) observe as janelas de falha.
            time.sleep(0.02)
        elif kind == "condition":
            result = payload["result"]
            labels = (payload["model"], payload["attack"], "com" if payload["with_observability"] else "sem")
            self.ndcg.labels(*labels).set(result["measured"]["ndcg_at_k"])
            self.quality.labels(*labels).set(result["data_quality"]["effective"]["quality_score"])
            self.availability.labels(*labels).set(result["measured"]["availability_percent"] / 100)
            detector = result["observability"].get("detector") or {}
            statistic = detector.get("statistic", detector.get("psi"))
            if isinstance(statistic, (int, float)):
                self.detector.labels(payload["attack"]).set(statistic)
                self.threshold.labels(payload["attack"]).set(detector.get("threshold", 0))
            self.log("condition", {"labels": labels, "ndcg": result["measured"]["ndcg_at_k"]})
        elif kind == "baseline":
            self.log("baseline", {"model": payload["model"]})


def run_seed(seed: int, args: dict) -> str:
    sys.path.insert(0, str(ROOT))
    from experiments.real_runner import RealExperimentSuiteRequest, run_real_experiment_suite

    books, ratings, to_read, info = _DATA
    out_dir = Path(args["out_dir"])
    request = RealExperimentSuiteRequest(
        intensity=args["intensity"],
        seed=seed,
        sample_users=args["users"],
        top_k=args["top_k"],
        training_users=args["training_users"],
        split=args["split"],
    )
    bridge = None
    if args.get("metrics_port"):
        bridge = _PrometheusBridge(args["metrics_port"], out_dir / f"eventos_seed_{seed}.jsonl")
        bridge.log("suite_start", {"seed": seed})
    started = time.perf_counter()
    result = run_real_experiment_suite(
        request,
        books,
        ratings,
        to_read,
        progress_callback=lambda done, total, message: print(
            f"[semente {seed}] {done}/{total} {message}", flush=True
        ),
        event_callback=bridge,
    )
    result["seed"] = seed
    result["dataset_loading"] = info
    result["wall_seconds"] = round(time.perf_counter() - started, 3)
    path = out_dir / f"seed_{seed}.json.gz"
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, default=lambda value: value.tolist() if hasattr(value, "tolist") else str(value))
    if bridge is not None:
        bridge.log("suite_end", {"seed": seed})
    return str(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--seeds", default="1")
    parser.add_argument("--users", type=int, default=1000)
    parser.add_argument("--intensity", type=float, default=0.30)
    parser.add_argument("--top-k", type=int, default=10)
    parser.add_argument("--training-users", type=int, default=None)
    parser.add_argument("--split", choices=["random", "leave_last_out"], default="leave_last_out")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--threads-per-worker", type=int, default=4)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--metrics-port", type=int, default=None)
    parser.add_argument("--skip-existing", action="store_true")
    options = parser.parse_args()

    for variable in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[variable] = str(options.threads_per_worker)
    options.out_dir.mkdir(parents=True, exist_ok=True)
    seeds = parse_seeds(options.seeds)
    if options.skip_existing:
        seeds = [seed for seed in seeds if not (options.out_dir / f"seed_{seed}.json.gz").exists()]
    if options.metrics_port and options.workers != 1:
        parser.error("--metrics-port exige --workers 1")

    env = environment(options.data_dir.resolve(), options.workers, options.threads_per_worker)
    env["arguments"] = {key: str(value) for key, value in vars(options).items()}
    (options.out_dir / "ambiente.json").write_text(json.dumps(env, ensure_ascii=False, indent=2), encoding="utf-8")

    args = {
        "out_dir": str(options.out_dir),
        "intensity": options.intensity,
        "users": options.users,
        "top_k": options.top_k,
        "training_users": options.training_users,
        "split": options.split,
        "metrics_port": options.metrics_port,
    }
    if options.workers == 1:
        _init_worker(str(options.data_dir.resolve()))
        print("dados:", json.dumps(_DATA[3], ensure_ascii=False), flush=True)
        for seed in seeds:
            print("concluída:", run_seed(seed, args), flush=True)
        return
    with ProcessPoolExecutor(
        max_workers=options.workers, initializer=_init_worker, initargs=(str(options.data_dir.resolve()),)
    ) as pool:
        futures = {pool.submit(run_seed, seed, args): seed for seed in seeds}
        for future in as_completed(futures):
            print("concluída:", future.result(), flush=True)


if __name__ == "__main__":
    main()
