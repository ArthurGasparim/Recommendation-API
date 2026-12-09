"""Rodada de observabilidade da revisão (comentário 1, opção b).

Executa uma semente adicional, sequencialmente, com as métricas da bateria
publicadas para o Prometheus (pilha em revisao/observabilidade/), e depois:

* consulta a série ALERTS no Prometheus e mede, para cada alerta, o tempo entre
  o início da perturbação (evento ``fault_start`` ou publicação da condição) e
  o primeiro disparo (estado ``firing``);
* conta disparos fora da perturbação correspondente (alarmes indevidos);
* salva as consultas PromQL usadas, as respostas brutas e capturas dos painéis
  do Grafana (grafana-image-renderer);
* grava ``resumo_observabilidade.json``, lido por revisao/scripts/aplicar_revisao.py.

Uso: python revisao/observabilidade/rodada_observabilidade.py [--semente 31]
Pré-requisito: ``docker compose up -d`` em revisao/observabilidade/.
"""

from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROM = "http://localhost:9090"
GRAFANA = "http://localhost:3000"
AUTH = "Basic " + base64.b64encode(b"admin:revisao").decode()
PORTA = 9109

# alerta -> (cenário que o justifica, modo em que se espera o disparo, referência temporal)
ESPERADOS = {
    "LatenciaP95Elevada": ("latency_degradation", "fault_start"),
    "FalhasDeDependencia": ("dependency_outage", "fault_start"),
    "CircuitBreakerAberto": ({"latency_degradation", "dependency_outage"}, "fault_start"),
    "QualidadeDosDadosDegradada": ("data_corruption", "condition"),
    "DetectorDeDadosAcimaDoLimiar": ({"push_attack", "nuke_attack", "distribution_drift"}, "condition_start"),
}
NOMES_CENARIO = {
    "push_attack": "push", "nuke_attack": "nuke", "data_corruption": "corrupção",
    "distribution_drift": "deslocamento abrupto", "latency_degradation": "latência",
    "dependency_outage": "indisponibilidade",
}


def get_json(url: str, auth: bool = False) -> dict:
    request = urllib.request.Request(url)
    if auth:
        request.add_header("Authorization", AUTH)
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read().decode())


def prom_range(query: str, start: float, end: float, step: str = "1s") -> dict:
    params = urllib.parse.urlencode({"query": query, "start": f"{start:.3f}", "end": f"{end:.3f}", "step": step})
    return get_json(f"{PROM}/api/v1/query_range?{params}")


def capturar_painel(panel_id: int, inicio_ms: int, fim_ms: int, destino: Path) -> None:
    params = urllib.parse.urlencode({
        "orgId": 1, "panelId": panel_id, "from": inicio_ms, "to": fim_ms,
        "width": 1400, "height": 500, "tz": "America/Sao_Paulo", "theme": "light",
    })
    request = urllib.request.Request(f"{GRAFANA}/render/d-solo/bateria-revisao/bateria?{params}")
    request.add_header("Authorization", AUTH)
    with urllib.request.urlopen(request, timeout=180) as response:
        destino.write_bytes(response.read())


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--semente", type=int, default=31)
    parser.add_argument("--saida", type=Path, default=ROOT / "revisao/resultados/observabilidade")
    parser.add_argument("--reaproveitar", action="store_true", help="não reexecuta; usa eventos e janela já gravados")
    op = parser.parse_args()
    saida = op.saida
    execucao = saida / "execucao"
    execucao.mkdir(parents=True, exist_ok=True)

    build = get_json(f"{PROM}/api/v1/status/buildinfo")["data"]["version"]
    grafana = get_json(f"{GRAFANA}/api/health", auth=True)["version"]
    janela_path = saida / "janela.json"
    if not op.reaproveitar:
        inicio = time.time()
        comando = [
            sys.executable, str(ROOT / "scripts/run_revisao_suite.py"),
            "--data-dir", "revisao/dados_goodbooks_atual", "--seeds", str(op.semente), "--users", "1000",
            "--workers", "1", "--threads-per-worker", "4", "--out-dir", str(execucao),
            "--metrics-port", str(PORTA),
        ]
        with (execucao / "log.txt").open("w", encoding="utf-8") as log:
            subprocess.run(comando, cwd=ROOT, check=True, stdout=log, stderr=subprocess.STDOUT)
        time.sleep(15)  # última raspagem e avaliação das regras
        fim = time.time()
        janela_path.write_text(json.dumps({"inicio": inicio, "fim": fim}), encoding="utf-8")
    janela = json.loads(janela_path.read_text(encoding="utf-8"))
    inicio, fim = janela["inicio"], janela["fim"]

    eventos = [json.loads(linha) for linha in (execucao / f"eventos_seed_{op.semente}.jsonl").read_text(encoding="utf-8").splitlines()]
    inicio_falha: dict[tuple, float] = {}
    fim_falha: dict[tuple, float] = {}
    condicao: dict[tuple, float] = {}
    for evento in eventos:
        if evento["kind"] in ("fault_start", "fault_end", "condition"):
            chave = tuple(evento["labels"])
            alvo = {"fault_start": inicio_falha, "fault_end": fim_falha, "condition": condicao}[evento["kind"]]
            alvo.setdefault(chave, evento["t"])

    # Início de cada condição: fim da condição anterior (os eventos são sequenciais).
    ordem = sorted(condicao.items(), key=lambda kv: kv[1])
    inicio_condicao = {}
    anterior = inicio
    for chave, t in ordem:
        inicio_condicao[chave] = anterior
        anterior = t

    consultas = {
        "alertas_disparados": 'ALERTS{alertstate="firing"}',
        "latencia_p95": 'histogram_quantile(0.95, sum by (le, model, attack, mode) (rate(revisao_request_latency_seconds_bucket[5s])))',
        "proporcao_falhas": 'sum by (model, attack, mode) (rate(revisao_requests_total{outcome="failure"}[5s])) / sum by (model, attack, mode) (rate(revisao_requests_total[5s]))',
        "breaker_aberto": "revisao_breaker_open",
        "qualidade": "revisao_data_quality_score",
        "detector": "revisao_detector_statistic",
        "limiar": "revisao_detector_threshold",
    }
    brutos = {nome: prom_range(expr, inicio, fim) for nome, expr in consultas.items()}
    (saida / "consultas_promql.json").write_text(json.dumps(consultas, ensure_ascii=False, indent=1), encoding="utf-8")
    (saida / "respostas_prometheus.json").write_text(json.dumps(brutos), encoding="utf-8")
    regras = (ROOT / "revisao/observabilidade/prometheus/alertas_revisao.yml").read_text(encoding="utf-8")
    (saida / "regras_de_alerta.yml").write_text(regras, encoding="utf-8")

    # Primeiro disparo por série de alerta
    disparos = []
    for serie in brutos["alertas_disparados"]["data"]["result"]:
        m = serie["metric"]
        tempos = [float(t) for t, v in serie["values"] if v == "1"]
        if tempos:
            disparos.append({"alerta": m["alertname"], "model": m.get("model"), "attack": m.get("attack"),
                             "mode": m.get("mode"), "primeiro": min(tempos), "ultimo": max(tempos)})

    medidas, indevidos = [], []
    for d in disparos:
        cenario_ok, referencia = ESPERADOS[d["alerta"]]
        cenarios = cenario_ok if isinstance(cenario_ok, set) else {cenario_ok}
        if d["attack"] not in cenarios:
            indevidos.append(d)
            continue
        if d["alerta"] == "DetectorDeDadosAcimaDoLimiar":
            candidatos = [k for k in condicao if k[1] == d["attack"]]
            t0 = min(condicao[k] for k in candidatos)
        else:
            chave = (d["model"], d["attack"], d["mode"])
            t0 = {"fault_start": inicio_falha, "condition": condicao}[referencia].get(chave)
            if referencia == "fault_start" and t0 is not None and d["primeiro"] > fim_falha.get(chave, fim) + 10:
                indevidos.append(d)
                continue
        if t0 is None:
            indevidos.append(d)
            continue
        medidas.append({**d, "referencia": referencia, "atraso_s": round(d["primeiro"] - t0, 1)})
    (saida / "disparos.json").write_text(json.dumps({"medidas": medidas, "indevidos": indevidos}, ensure_ascii=False, indent=1),
                                         encoding="utf-8")

    # Alertas esperados que não dispararam
    esperados_sem_disparo = []
    for chave, t in inicio_falha.items():
        model, attack, mode = chave
        # Sem resposta, espera-se o alerta do sintoma; com resposta, o do circuit breaker aberto, que contém o sintoma.
        alerta = ("CircuitBreakerAberto" if mode == "com" else
                  {"latency_degradation": "LatenciaP95Elevada", "dependency_outage": "FalhasDeDependencia"}.get(attack))
        if attack in ("latency_degradation", "dependency_outage") and not any(m["alerta"] == alerta and (m["model"], m["attack"], m["mode"]) == chave for m in medidas):
            esperados_sem_disparo.append({"alerta": alerta, "labels": chave})

    def resumo_alerta(alerta: str, cenario: str, modo: str | None) -> dict:
        valores = [m["atraso_s"] for m in medidas if m["alerta"] == alerta and m["attack"] == cenario
                   and (modo is None or m["mode"] == modo)]
        return {"alerta": alerta, "cenario": NOMES_CENARIO[cenario] + (f", {modo} resposta" if modo else ""),
                "atraso_s": max(valores) if valores else None, "series": len(valores)}

    alertas = [
        resumo_alerta("LatenciaP95Elevada", "latency_degradation", "sem"),
        resumo_alerta("CircuitBreakerAberto", "latency_degradation", "com"),
        resumo_alerta("FalhasDeDependencia", "dependency_outage", "sem"),
        resumo_alerta("CircuitBreakerAberto", "dependency_outage", "com"),
        resumo_alerta("QualidadeDosDadosDegradada", "data_corruption", "sem"),
        resumo_alerta("DetectorDeDadosAcimaDoLimiar", "push_attack", None),
        resumo_alerta("DetectorDeDadosAcimaDoLimiar", "distribution_drift", None),
    ]
    observacao = (
        f"Houve {len(indevidos)} disparo(s) fora da perturbação correspondente e "
        f"{len(esperados_sem_disparo)} janela(s) de falha sem o alerta esperado. Os atrasos são o máximo entre os "
        "modelos; para os alertas de dados, a referência é a publicação da métrica da condição, pois a detecção "
        "ocorre antes da avaliação."
    )
    resumo = {
        "semente": op.semente, "prometheus_versao": build, "grafana_versao": grafana, "intervalo_coleta_s": 1,
        "inicio": inicio, "fim": fim, "alertas": alertas, "indevidos": len(indevidos),
        "janelas_sem_alerta": esperados_sem_disparo, "observacao": observacao,
    }
    (saida / "resumo_observabilidade.json").write_text(json.dumps(resumo, ensure_ascii=False, indent=1), encoding="utf-8")

    capturas = saida / "capturas"
    capturas.mkdir(exist_ok=True)
    for panel_id in range(1, 9):
        try:
            capturar_painel(panel_id, int(inicio * 1000), int(fim * 1000), capturas / f"painel_{panel_id}.png")
        except Exception as erro:  # noqa: BLE001
            print(f"captura do painel {panel_id} falhou: {erro}")
    print(json.dumps(resumo, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
