"""Acesso aos resultados agregados da bateria e formatação pt-BR.

Todo número inserido no artigo passa por este módulo: o valor vem dos CSVs de
``revisao/resultados/`` e cada citação é registrada em ``self.citados``
(gravado em ``revisao/resultados/numeros_citados.json``), o que permite à
verificação da Fase 5 conferir texto × resultados.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pandas as pd

MODELOS = {"popularity": "popularidade", "content_tags": "conteúdo", "item_item": "item-item"}
CENARIOS = {
    "push_attack": "push",
    "nuke_attack": "nuke",
    "data_corruption": "corrupção",
    "distribution_drift": "deslocamento abrupto",
    "latency_degradation": "latência",
    "dependency_outage": "indisponibilidade",
}


def br(value: float, decimals: int = 2) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        raise ValueError("valor ausente")
    text = f"{value:,.{decimals}f}"
    text = text.replace(",", "X").replace(".", ",").replace("X", ".")
    if text.startswith("-"):
        text = "−" + text[1:]
        if text.strip("−0,.") == "":
            text = text[1:]
    return text


def br_int(value: float) -> str:
    return br(round(float(value)), 0)


class Resultados:
    def __init__(self, pasta: str | Path):
        self.pasta = Path(pasta)
        read = lambda name: pd.read_csv(self.pasta / name)  # noqa: E731
        self.agregadas = read("condicoes_agregadas.csv")
        self.por_semente = read("condicoes_por_semente.csv")
        self.linhas_base = read("linhas_de_base.csv")
        self.pareadas = read("comparacoes_pareadas.csv")
        self.modelos = read("modelos_pareados.csv")
        self.latencia = read("latencia_por_modelo.csv")
        self.latencia_conjunta = read("latencia_conjunta.csv")
        self.alvo = read("alvo.csv")
        self.detectores = read("detectores.csv")
        self.curvas = read("curvas_de_poder.csv")
        self.qualidade = read("qualidade_dados.csv")
        self.resumo = json.loads((self.pasta / "resumo.json").read_text(encoding="utf-8"))
        self.citados: list[dict] = []

    # ---------------------------------------------------------------- registro
    def _cite(self, chave: str, valor: float, texto: str) -> str:
        self.citados.append({"chave": chave, "valor": float(valor), "texto": texto})
        return texto

    def num(self, chave: str, valor: float, casas: int = 2) -> str:
        return self._cite(chave, valor, br(valor, casas))

    def inteiro(self, chave: str, valor: float) -> str:
        return self._cite(chave, valor, br_int(valor))

    def pct(self, chave: str, fracao: float, casas: int = 1) -> str:
        return self._cite(chave, fracao, br(100 * fracao, casas) + "%")

    def salvar_citados(self, destino: Path) -> None:
        destino.write_text(json.dumps(self.citados, ensure_ascii=False, indent=1), encoding="utf-8")

    # ---------------------------------------------------------------- consultas
    def cond(self, modelo: str, cenario: str, estado: str) -> pd.Series:
        bloco = self.agregadas[
            (self.agregadas["modelo"] == modelo)
            & (self.agregadas["cenario"] == cenario)
            & (self.agregadas["estado"] == estado)
        ]
        if len(bloco) != 1:
            raise KeyError((modelo, cenario, estado))
        return bloco.iloc[0]

    def media(self, modelo, cenario, estado, coluna, casas=4, com_dp=True) -> str:
        linha = self.cond(modelo, cenario, estado)
        chave = f"{modelo}|{cenario}|{estado}|{coluna}"
        m = float(linha[f"{coluna}_media"])
        texto = br(m, casas)
        if com_dp:
            texto += " ± " + br(float(linha[f"{coluna}_dp"]), casas)
        return self._cite(chave, m, texto)

    def valor(self, modelo, cenario, estado, coluna) -> float:
        return float(self.cond(modelo, cenario, estado)[coluna])

    def base(self, modelo: str) -> pd.Series:
        bloco = self.linhas_base[self.linhas_base["modelo"] == modelo]
        if len(bloco) != 1:
            raise KeyError(modelo)
        return bloco.iloc[0]

    def base_txt(self, modelo, coluna, casas=4, com_dp=True) -> str:
        linha = self.base(modelo)
        m = float(linha[f"{coluna}_media"])
        texto = br(m, casas)
        if com_dp:
            texto += " ± " + br(float(linha[f"{coluna}_dp"]), casas)
        return self._cite(f"base|{modelo}|{coluna}", m, texto)

    def ic_ndcg(self, linha: pd.Series, chave: str, casas=4) -> str:
        texto = f"[{br(float(linha['ndcg_ic95_inf']), casas)}; {br(float(linha['ndcg_ic95_sup']), casas)}]"
        return self._cite(chave + "|ic", float(linha["ndcg_ic95_inf"]), texto)

    def wilson(self, linha: pd.Series, chave: str, casas=2) -> str:
        texto = (f"{br(100 * float(linha['hit_rate_wilson_inf']), casas)}% a "
                 f"{br(100 * float(linha['hit_rate_wilson_sup']), casas)}%")
        return self._cite(chave + "|wilson", float(linha["hit_rate_wilson_inf"]), texto)

    def par(self, modelo, cenario, estado) -> pd.Series:
        bloco = self.pareadas[
            (self.pareadas["modelo"] == modelo)
            & (self.pareadas["cenario"] == cenario)
            & (self.pareadas["comparacao"].str.startswith(estado))
        ]
        if len(bloco) != 1:
            raise KeyError((modelo, cenario, estado))
        return bloco.iloc[0]

    def modelo_par(self, a, b) -> pd.Series:
        bloco = self.modelos[(self.modelos["modelo_a"] == a) & (self.modelos["modelo_b"] == b)]
        if len(bloco) == 1:
            return bloco.iloc[0]
        raise KeyError((a, b))

    def lat(self, modelo, cenario, estado) -> pd.Series:
        bloco = self.latencia[
            (self.latencia["modelo"] == modelo) & (self.latencia["cenario"] == cenario) & (self.latencia["estado"] == estado)
        ]
        return bloco.iloc[0]

    def alvo_media(self, modelo, cenario, estado, coluna) -> float:
        bloco = self.alvo[(self.alvo["modelo"] == modelo) & (self.alvo["cenario"] == cenario) & (self.alvo["estado"] == estado)]
        return float(bloco[coluna].mean())

    def detector(self, cenario) -> pd.DataFrame:
        return self.detectores[self.detectores["cenario"] == cenario]

    def curva(self, cenario, detector) -> pd.DataFrame:
        bloco = self.curvas[(self.curvas["cenario"] == cenario) & (self.curvas["detector"] == detector)]
        coluna = "detection_rate" if detector == "rdma" else "detected"
        resumo = bloco.groupby("intensity")[coluna].apply(lambda s: s.astype(float).mean()).reset_index()
        return resumo.rename(columns={coluna: "taxa"})

    def menor_intensidade_detectada(self, cenario, detector, minimo=1.0) -> float | None:
        curva = self.curva(cenario, detector)
        ok = curva[curva["taxa"] >= minimo]
        return float(ok["intensity"].min()) if not ok.empty else None
