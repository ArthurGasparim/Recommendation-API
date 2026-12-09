"""Aplica a revisão do artigo com controle de alterações (Fase 3).

Entrada: revisao/Artigo_revisado_Arthur.ORIGINAL.docx (nunca alterado) e os
resultados agregados em revisao/resultados/. Saída:
revisao/Artigo_corrigido.docx, revisao/RESPOSTAS_AOS_COMENTARIOS.md e
revisao/resultados/numeros_citados.json.

Todo número do texto é lido dos resultados por ``Resultados`` (resultados.py)
e registrado; constantes do protocolo (30%, 1.000 usuários, K = 10 etc.) vêm
de ``ambiente.json``/``resumo.json`` ou da configuração da bateria.

Uso: python revisao/scripts/aplicar_revisao.py [--resultados revisao/resultados]
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import statistics
import subprocess
import sys
import zipfile
from pathlib import Path

from lxml import etree

sys.path.insert(0, str(Path(__file__).resolve().parent))
from resultados import Resultados, br, br_int  # noqa: E402
from trackdocx import (  # noqa: E402
    NS, TrackedDocument, macc, mbar, mdelim, mfrac, mfunc, mnary, mr, mrad, msub, msup, q,
)

ROOT = Path(__file__).resolve().parents[2]
AUTOR = "Arthur Guarizi Gasparim"
INICIAIS = "AGG"
SKILL = Path("/home/arthur/.claude/skills/synced/494f31d2-a0cf-41f4-a713-dc02c0cd967c_69ad0f6c-ec7e-4a35-8aa1-554ac9d65e11/docx/scripts")

ITALICO = [
    "shilling attacks", "shilling attack", "shilling", "push attack", "nuke attack", "push", "nuke", "rollback",
    "fallback", "circuit breaker", "drift", "snapshot", "baseline", "cold start", "hold-one-out", "leave-last-out",
    "cache", "endpoint", "endpoints", "dashboard", "timeout", "logs", "traces", "logging", "tracing", "feedback",
    "pipeline", "ranking", "rankings", "backend", "frontend", "manifests", "token", "hash", "prediction shift",
    "hit ratio", "bootstrap", "weighted rating", "concept drift", "gauges", "histogramas", "DataFrames",
    "Top-K", "off-line", "on-line", "batch", "Population Stability Index", "half-open",
]
# Nomes próprios ou siglas que permanecem sem itálico: Prometheus, Grafana, FastAPI, React, PostgreSQL, Docker.
NAO_ITALICO = {"histogramas", "Top-K", "off-line", "on-line"}


def termos_italico() -> list[str]:
    return [t for t in ITALICO if t not in NAO_ITALICO]


# ----------------------------------------------------------------------------
# Equações (OMML)
# ----------------------------------------------------------------------------

def eq_wr() -> str:
    v, m_, R, C = msub(mr("v"), mr("i")), mr("m"), msub(mr("R"), mr("i")), mr("C")
    return (msub(mr("WR"), mr("i")) + mr("=") + mfrac(v, v + mr("+") + m_) + mr("·") + R + mr("+")
            + mfrac(m_, v + mr("+") + m_) + mr("·") + C)


def eq_jaccard() -> str:
    num = mdelim(mr("A∩B"), "|", "|")
    den = mdelim(mr("A∪B"), "|", "|")
    return mr("J") + mdelim(mr("A,B")) + mr("=") + mfrac(num, den)


def eq_conteudo() -> str:
    jt = macc(mr("J"), "̃")
    rbar = mbar(msub(mr("R"), mr("c")))
    ind = mr("1", italic=False)
    return (mr("s") + mdelim(mr("u,c")) + mr("=") + mr("0,7", italic=False) + mr("·") + jt + mdelim(mr("u,c"))
            + mr("+") + mr("0,2", italic=False) + mr("·") + mfrac(rbar, mr("5", italic=False)) + mr("+")
            + mr("0,1", italic=False) + mr("·") + msub(mr("𝟙"), mr("")) + mdelim(mr("c∈") + msub(mr("L"), mr("u")), "[", "]"))


def eq_cosseno() -> str:
    ri, rj = msub(mr("r"), mr("i")), msub(mr("r"), mr("j"))
    return (mr("sim") + mdelim(mr("i,j")) + mr("=") + mfrac(ri + mr("·") + rj,
            mdelim(ri, "‖", "‖") + mdelim(rj, "‖", "‖")))


def eq_predicao() -> str:
    sub = mr("j∈") + msub(mr("I"), mr("u"))
    num = mnary("∑", sub, "", mr("sim") + mdelim(mr("i,j")) + mr("·") + msub(mr("r"), mr("u,j")))
    den = mnary("∑", sub, "", mdelim(mr("sim") + mdelim(mr("i,j")), "|", "|"))
    return macc(mr("p"), "̂") + mdelim(mr("u,i")) + mr("=") + mfrac(num, den)


def eq_ndcg() -> str:
    rank = msub(mr("rank"), mr("u"))
    termo = mfrac(mr("𝟙") + mdelim(rank + mr("≤10"), "[", "]"),
                  msub(mr("log", italic=False), mr("2", italic=False)) + mdelim(rank + mr("+1")))
    return (mr("NDCG@10", italic=False) + mr("=") + mfrac(mr("1"), mdelim(mr("U"), "|", "|"))
            + mnary("∑", mr("u∈U"), "", termo))


def eq_qualidade() -> str:
    return mr("Q") + mr("=") + mr("1") + mr("−") + mfrac(mdelim(mr("I∪O∪D"), "|", "|"), mr("N"))


def eq_burst() -> str:
    ci, ei = msub(mr("c"), mr("i")), msub(mr("E"), mr("i"))
    z = msub(mr("z"), mr("i")) + mr("=") + mfrac(ci + mr("−") + ei, mrad(ei + mr("+1")))
    t = (mr(",   ") + mr("T") + mr("=")
         + f"<m:func><m:fName><m:limLow><m:e>{mr('max', italic=False)}</m:e><m:lim>{mr('i')}</m:lim></m:limLow></m:fName>"
           f"<m:e>{msub(mr('z'), mr('i'))}</m:e></m:func>")
    return z + t


def eq_psi() -> str:
    ak, ek = msub(mr("a"), mr("k")), msub(mr("e"), mr("k"))
    corpo = mdelim(ak + mr("−") + ek) + mfunc("ln", mfrac(ak, ek))
    return mr("PSI") + mr("=") + mnary("∑", mr("k=1"), mr("5"), corpo)


# ----------------------------------------------------------------------------
# Textos dependentes dos resultados
# ----------------------------------------------------------------------------

NOMES = {"popularity": "popularidade", "content_tags": "conteúdo", "item_item": "item-item",
         "popularity_count": "popularidade por contagem"}
CEN = {"push_attack": "*push*", "nuke_attack": "*nuke*", "data_corruption": "corrupção",
       "distribution_drift": "deslocamento abrupto", "latency_degradation": "latência",
       "dependency_outage": "indisponibilidade"}
MODELOS = ["popularity", "content_tags", "item_item"]
ARTIGO = {"popularity": "na", "content_tags": "no", "item_item": "no", "popularity_count": "na"}
CENARIOS = list(CEN)


class Texto:
    """Gera os trechos do artigo a partir dos resultados."""

    def __init__(self, R: Resultados, ambiente: dict, observ: dict | None, arred: dict):
        self.R, self.amb, self.obs, self.arred = R, ambiente, observ, arred
        self.rascunho = False
        self.sementes = len(R.resumo["sementes"])
        self.usuarios = R.resumo["usuarios_por_semente"]

    # ---- utilidades
    def ndcg(self, modelo, cenario, estado, dp=True):
        return self.R.media(modelo, cenario, estado, "ndcg_at_10", 4, dp)

    def dif(self, modelo, cenario, estado) -> tuple[str, str]:
        """(texto da diferença com IC, classificação). O número só é registrado se o texto for impresso:
        use ``dif_txt`` para isso."""
        p = self.R.par(modelo, cenario, estado)
        if bool(p["identico_em_todas"]):
            return "idêntico ao inicial em todas as sementes", "igual"
        txt = (f"{br(float(p['diferenca_media']), 4)} "
               f"(IC 95% [{br(float(p['ic95_inf']), 4)}; {br(float(p['ic95_sup']), 4)}])")
        return txt, str(p["classificacao"])

    def dif_txt(self, modelo, cenario, estado) -> str:
        p = self.R.par(modelo, cenario, estado)
        if bool(p["identico_em_todas"]):
            return "idêntico ao inicial em todas as sementes"
        return (f"{self.R.num(f'par|{modelo}|{cenario}|{estado}', float(p['diferenca_media']), 4)} "
                f"(IC 95% [{br(float(p['ic95_inf']), 4)}; {br(float(p['ic95_sup']), 4)}])")

    def ic_modelos(self, a, b):
        try:
            p = self.R.modelo_par(a, b)
            sinal = 1
        except KeyError:
            p = self.R.modelo_par(b, a)
            sinal = -1
        d, lo, hi = sinal * float(p["diferenca_media"]), sinal * float(p["ic95_inf"]), sinal * float(p["ic95_sup"])
        lo, hi = min(lo, hi), max(lo, hi)
        classe = "diferença detectável" if (lo > 0 or hi < 0) else "sem diferença detectável"
        ic = self.R._cite(f"modelos|{a}|{b}|ic", lo, f"[{br(lo, 4)}; {br(hi, 4)}]")
        return f"{self.R.num(f'modelos|{a}|{b}', d, 4)} (IC 95% {ic}; {classe})", classe

    def hits_media(self, modelo, cenario, estado):
        return self.R.media(modelo, cenario, estado, "acertos", 1, True)

    def det(self, cenario):
        return self.R.detector(cenario)

    # ---- resumo e abstract
    def resumo(self) -> str:
        R = self.R
        q0 = R.media("popularity", "data_corruption", "sem resposta", "indice_qualidade_uniao", 3, False)
        d_ii = R.valor("item_item", "distribution_drift", "sem resposta", "ndcg_at_10_media")
        b_ii = R.valor("item_item", "distribution_drift", "inicial", "ndcg_at_10_media")
        queda = R.pct("resumo|drift_ii_queda", 1 - d_ii / b_ii, 0)
        disp0 = R.media("item_item", "dependency_outage", "sem resposta", "disponibilidade_pct", 1, False)
        disp1 = R.media("item_item", "dependency_outage", "com resposta", "disponibilidade_pct", 1, False)
        return (
            "**RESUMO:** Sistemas de recomendação podem continuar respondendo e, ainda assim, entregar listas piores, "
            "situação aqui denominada degradação silenciosa. Esta prova de conceito desenvolveu um protótipo de "
            "recomendação de livros (React, FastAPI, PostgreSQL, Prometheus e Grafana) e avaliou como respostas "
            "condicionadas a sinais alteram relevância, cobertura, integridade dos dados, latência e disponibilidade. "
            f"Com a versão atual do Goodbooks-10k ({br_int(R.resumo['dados']['ratings_persisted'])} avaliações), três "
            "modelos e seis cenários de perturbação, o protocolo pareado somou 36 condições experimentais, repetidas em "
            f"{self.sementes} sementes com {br_int(self.usuarios)} usuários. Sem resposta, a corrupção reduziu o índice de "
            f"qualidade dos dados para {q0}, e o deslocamento abrupto de distribuição reduziu o NDCG@10 do item-item em "
            f"{queda}; quarentena e *rollback* restauram o estado inicial por construção. O *circuit breaker* conteve "
            f"a latência e o *fallback* elevou a disponibilidade de {disp0}% para {disp1}%, ambos ao custo de "
            "recomendações não personalizadas. Detectores de volume por livro e de PSI, calibrados em dados legítimos, "
            "sinalizaram as perturbações; o RDMA não detectou os perfis falsos. As perturbações são sintéticas, o que "
            "limita a generalização."
        )

    def abstract(self) -> str:
        R = self.R
        q0 = float(R.valor("popularity", "data_corruption", "sem resposta", "indice_qualidade_uniao_media"))
        d_ii = R.valor("item_item", "distribution_drift", "sem resposta", "ndcg_at_10_media")
        b_ii = R.valor("item_item", "distribution_drift", "inicial", "ndcg_at_10_media")
        disp0 = R.valor("item_item", "dependency_outage", "sem resposta", "disponibilidade_pct_media")
        disp1 = R.valor("item_item", "dependency_outage", "com resposta", "disponibilidade_pct_media")
        en = lambda x, d: f"{x:,.{d}f}"  # noqa: E731
        return (
            "**ABSTRACT:** Recommender systems may keep responding while delivering worse lists, a condition referred "
            "to here as silent degradation. This proof of concept developed a book recommendation prototype (React, "
            "FastAPI, PostgreSQL, Prometheus and Grafana) and evaluated how signal-conditioned responses change "
            "relevance, coverage, data integrity, latency and availability. Using the current version of Goodbooks-10k "
            f"({en(R.resumo['dados']['ratings_persisted'], 0)} ratings), three models and six perturbation scenarios, "
            f"the paired protocol comprised 36 experimental conditions, repeated over {self.sementes} seeds with "
            f"{en(self.usuarios, 0)} users. Without a response, data corruption reduced the data-quality index to "
            f"{en(q0, 3)}, and the abrupt distribution shift reduced the item-item NDCG@10 by "
            f"{en(100 * (1 - d_ii / b_ii), 0)}%; quarantine and rollback restore the initial state by construction. "
            f"The circuit breaker contained latency and the fallback raised availability from {en(disp0, 1)}% to "
            f"{en(disp1, 1)}%, both at the cost of non-personalized recommendations. Per-book volume and PSI "
            "detectors, calibrated on legitimate data, flagged the perturbations; RDMA did not detect the fake "
            "profiles. The perturbations are synthetic, which limits generalization."
        )

    # ---- seção 3
    def dados(self) -> dict:
        d = self.R.resumo["dados"]
        return d

    def sensibilidade(self) -> str:
        R = self.R
        base = R.base_txt("content_tags", "ndcg_at_10", 4, False)
        variantes = R.linhas_base[R.linhas_base["modelo"].str.startswith("content_tags_")]
        partes = []
        for _, linha in variantes.iterrows():
            pesos = linha["modelo"].replace("content_tags_", "")
            partes.append((pesos, R.num(f"base|{linha['modelo']}|ndcg", float(linha["ndcg_at_10_media"]), 4)))
        if not partes:
            raise KeyError("variantes de peso do conteúdo ausentes")
        txt = "; ".join(f"{v} com {self._pesos(p)}" for p, v in partes)
        return f"{txt}, contra {base} na configuração adotada"

    @staticmethod
    def _pesos(chave: str) -> str:
        numeros = re.findall(r"\d+(?:[._]\d+)?", chave)
        valores = [n.replace("_", ".") for n in numeros]
        valores = [br(float(v) if "." in v else float(v) / 10 if len(v) == 1 else float("0." + v), 1) for v in valores]
        return "(" + "; ".join(valores) + ")"

    def vazamento(self) -> str:
        return self.R.inteiro("vazamento_total", self.R.resumo["vazamento_quero_ler_removido_total"])

    def preenchimento_total(self) -> int:
        ps = self.R.por_semente
        return int(ps[(ps["modelo"] == "item_item") & (ps["estado"] == "inicial")
                      & (ps["cenario"] == "push_attack")]["item_item_usuarios_com_preenchimento"].sum())

    def preenchimento(self) -> str:
        """Frase com a frequência do preenchimento (sem número quando não ocorreu)."""
        total = self.preenchimento_total()
        if total == 0:
            return "isso não ocorreu para nenhum usuário"
        return f"isso ocorreu para {self.R.inteiro('item_item_preenchimento_total', total)} usuários"

    # ---- seção 4
    def tabela2(self) -> list[list[str]]:
        R = self.R
        linhas = [["Modelo", "NDCG@10 (média ± DP)", "IC 95% do NDCG@10", "Hit Rate@10 (IC de Wilson)", "Cobertura"]]
        for modelo, nome in (("popularity", "Popularidade (média bayesiana)"), ("popularity_count", "Popularidade (contagem)"),
                             ("content_tags", "Conteúdo"), ("item_item", "Item-item")):
            b = R.base(modelo)
            linhas.append([
                nome,
                R.base_txt(modelo, "ndcg_at_10", 4),
                R.ic_ndcg(b, f"base|{modelo}"),
                f"{R.num(f'base|{modelo}|hr', 100 * float(b['hit_rate_agregado']), 2)}% ({R.wilson(b, f'base|{modelo}')})",
                R.base_txt(modelo, "cobertura", 4, False),
            ])
        return linhas

    def resultados_41(self) -> tuple[str, str]:
        R = self.R
        ii, ct, pop, pc = (R.base_txt(m, "ndcg_at_10", 4) for m in ("item_item", "content_tags", "popularity", "popularity_count"))
        bii = R.base("item_item")
        d_ii_ct, c1 = self.ic_modelos("item_item", "content_tags")
        d_ii_pc, c2 = self.ic_modelos("item_item", "popularity_count")
        d_pc_pb, c3 = self.ic_modelos("popularity_count", "popularity")
        p1 = (
            f"Com {self.sementes} sementes de {br_int(self.usuarios)} usuários, o item-item obteve o maior NDCG@10 "
            f"inicial, {ii} (média ± desvio-padrão entre sementes; IC 95% {R.ic_ndcg(bii, 'base|item_item|p')}), "
            f"com Hit Rate@10 de {R.num('base|item_item|hr_txt', 100 * float(bii['hit_rate_agregado']), 2)}% "
            f"(IC de Wilson de {R.wilson(bii, 'base|item_item|p')}). O conteúdo alcançou {ct}; a popularidade por "
            f"contagem, {pc}; e a popularidade regularizada, {pop}. A diferença pareada entre item-item e conteúdo foi "
            f"de {d_ii_ct} e, entre item-item e popularidade por contagem, de {d_ii_pc}. Os valores "
            "absolutos permanecem baixos porque há um único item relevante retido por usuário entre 10.000 livros; o "
            "objetivo central é comparar cada modelo consigo mesmo sob o mesmo cenário. A Tabela 2 consolida o estado "
            "inicial."
        )
        distintos = R.por_semente[(R.por_semente["modelo"] == "popularity") & (R.por_semente["estado"] == "inicial")
                                  & (R.por_semente["cenario"] == "push_attack")]["itens_distintos"]
        cob_ii = R.base_txt("item_item", "cobertura", 4, False)
        p2 = (
            "Com a base completa, a popularidade deixou de ter NDCG nulo. A popularidade por contagem diferiu da média "
            f"bayesiana em {d_pc_pb}. A média bayesiana privilegia livros bem avaliados, e não os mais "
            "consumidos, o que é coerente com o alerta de Ferrari Dacrema, Cremonesi e Jannach (2019) de que "
            "referências não personalizadas bem ajustadas são competitivas e devem compor as comparações. A "
            f"popularidade expôs entre {R.inteiro('pop_distintos_min', distintos.min())} e "
            f"{R.inteiro('pop_distintos_max', distintos.max())} livros distintos por semente, contra "
            f"{R.base_txt('item_item', 'itens_distintos', 0, False)} do item-item, em média (cobertura de {cob_ii})."
            + ("" if self.preenchimento_total() == 0 else
               f" O preenchimento por popularidade ocorreu para "
               f"{R.inteiro('item_item_preenchimento_total_41', self.preenchimento_total())} usuários do item-item; "
               "NDCG e cobertura desse modelo incluem, portanto, itens dessa outra estratégia.")
        )
        return p1, p2

    def alvo(self) -> tuple[str, str, str]:
        R = self.R
        alvos = R.resumo["alvos"]
        push_c = [a["push_target_training_count"] for a in alvos]
        nuke_c = [a["nuke_target_training_count"] for a in alvos]
        A = lambda m, c, col, est="sem resposta": R.alvo_media(m, c, est, col)  # noqa: E731

        def bloco(m, c, nome):
            ps = R.num(f"alvo|{m}|{c}|shift", A(m, c, "prediction_shift"), 3)
            r0 = R.num(f"alvo|{m}|{c}|r0", A(m, c, "mean_rank_before"), 0)
            r1 = R.num(f"alvo|{m}|{c}|r1", A(m, c, "mean_rank_after"), 0)
            h0 = R.num(f"alvo|{m}|{c}|h0", A(m, c, "hit_ratio_before"), 3)
            h1 = R.num(f"alvo|{m}|{c}|h1", A(m, c, "hit_ratio_after"), 3)
            return f"na {nome}, *prediction shift* de {ps}, posição média de {r0} para {r1} e *hit ratio* de {h0} para {h1}"

        p1 = (
            f"Nas {self.sementes} sementes, o alvo do *push* tinha mediana de "
            f"{R.inteiro('alvo|push|mediana', statistics.median(push_c))} avaliações no treino (de "
            f"{R.inteiro('alvo|push|min', min(push_c))} a {R.inteiro('alvo|push|max', max(push_c))}), e o do *nuke*, "
            f"mediana de {R.inteiro('alvo|nuke|mediana', statistics.median(nuke_c))}. Sem resposta, o *push* produziu, "
            f"{bloco('popularity', 'push_attack', 'popularidade')}; e, {bloco('item_item', 'push_attack', 'item-item').replace('na item-item', 'no item-item')}. "
            f"No *nuke*, observou-se, {bloco('popularity', 'nuke_attack', 'popularidade')}; e, "
            f"{bloco('item_item', 'nuke_attack', 'item-item').replace('na item-item', 'no item-item')}. "
            "O modelo de conteúdo não foi afetado por construção: seu escore usa tags e a nota média externa do "
            "Goodreads, e os perfis injetados não pertencem à coorte."
        )
        dp, dn = self.det("push_attack"), self.det("nuke_attack")
        fpr = R.pct("burst|fpr", float(dp["false_positive_rate"].mean()), 1)
        det_p = R.inteiro("burst|push|detectado", dp["detectado"].astype(bool).sum())
        det_n = R.inteiro("burst|nuke|detectado", dn["detectado"].astype(bool).sum())
        perf = R.pct("burst|perfis", float(dp["profile_detection_rate"].mean()), 1)
        i_push = R.menor_intensidade_detectada("push_attack", "burst")
        i_nuke = R.menor_intensidade_detectada("nuke_attack", "burst")
        rdma_media = float(dp["rdma_detection_rate"].mean())
        rdma_max = R.curvas[(R.curvas["detector"] == "rdma")]["detection_rate"].max()
        rdma_fpr = R.pct("rdma|fpr", float(dp["rdma_false_positive_rate_clean"].mean()), 2)
        poder = (f"a partir de {R.pct('burst|push|min_int', i_push, 0 if i_push >= 0.01 else 2)} de intensidade no *push* e de "
                 f"{R.pct('burst|nuke|min_int', i_nuke, 0 if i_nuke >= 0.01 else 2)} no *nuke*") if i_push and i_nuke else "apenas em parte das intensidades"
        p2 = (
            f"O detector de volume sinalizou o lote em {det_p} das {self.sementes} sementes no *push* e em {det_n} no "
            f"*nuke*, e a quarentena removeu {perf} dos perfis injetados, restaurando escores, posições e *hit ratio* "
            f"do alvo. Nas janelas legítimas reservadas para avaliação, a taxa de falsos positivos foi de {fpr} por "
            f"janela (média entre sementes). Na curva de poder, a detecção ocorreu em todas as sementes {poder}. O "
            + (f"RDMA não detectou nenhum perfil sintético em nenhuma intensidade testada, com {rdma_fpr} de falsos "
               if float(rdma_max) == 0 else
               f"RDMA não detectou os perfis sintéticos (taxa média de {R.num('rdma|deteccao', rdma_media, 3)} em 30% e máxima de "
               f"{R.num('rdma|max', float(rdma_max), 3)} entre as intensidades testadas), com {rdma_fpr} de falsos ")
            + "positivos entre usuários legítimos, provavelmente porque esses perfis desviam pouco das médias dos "
            "livros populares que avaliam."
        )
        p3 = (
            "O efeito sobre o NDCG@10 do item retido foi pequeno (Subseção 4.5), pois o ataque visa um alvo específico; "
            "por isso, as métricas do alvo (Mobasher et al., 2007) são o indicador principal desses cenários."
        )
        return p1, p2, p3

    def corrupcao(self) -> tuple[list[list[str]], str, str]:
        R = self.R
        qd = R.qualidade[R.qualidade["estado"] == "sem resposta"]
        colunas = [("registros", "Linhas no lote (N)"), ("invalidas", "Domínio inválido (I)"), ("orfas", "Referência órfã (O)"),
                   ("duplicadas", "Duplicidade (D)"), ("invalidas_e_duplicadas", "I ∩ D"), ("orfas_e_duplicadas", "O ∩ D"),
                   ("com_alguma_violacao", "Alguma violação (I ∪ O ∪ D)")]
        tabela = [["Contagem", "Linhas (média por semente)"]]
        for col, nome in colunas:
            tabela.append([nome, R.inteiro(f"qual|{col}", qd[col].mean())])
        uniao = R.media("popularity", "data_corruption", "sem resposta", "indice_qualidade_uniao", 6, False)
        soma = R.media("popularity", "data_corruption", "sem resposta", "indice_qualidade_soma", 6, False)
        inv = float(qd["invalidas"].mean())
        orf_dup = float(qd["orfas_e_duplicadas"].mean())
        p1 = (
            "A Tabela 3 apresenta as contagens absolutas por violação na corrupção. A duplicidade inclui as linhas "
            "originais cujas chaves foram copiadas, as cópias "
            "com nota 9 e com nota 5 e as cópias órfãs repetidas para um mesmo usuário "
            f"({R.inteiro('qual|orf_dup_txt', orf_dup)} em média), pois todas as órfãs recebem o mesmo identificador "
            f"inexistente. As cópias com nota 9 ({R.inteiro('qual|inv_txt', inv)}) são também duplicadas, razão pela "
            f"qual o índice por soma ({soma}) penalizava duas vezes a mesma linha; pelo índice por união, o valor foi "
            f"{uniao}. A quarentena restaurou o índice para 1 por construção."
        )
        partes = []
        for m in MODELOS:
            txt, cl = self.dif(m, "data_corruption", "sem resposta")
            partes.append(f"{ARTIGO[m]} {NOMES[m]}, {self.ndcg(m, 'data_corruption', 'inicial', False)} → "
                          f"{self.ndcg(m, 'data_corruption', 'sem resposta', False)} ({cl}; "
                          f"{self.hits_media(m, 'data_corruption', 'inicial')} → "
                          f"{self.hits_media(m, 'data_corruption', 'sem resposta')} acertos por semente)")
        p2 = (
            "Sobre a relevância, a corrupção alterou o NDCG@10 da seguinte forma: " + "; ".join(partes) + ". "
            "Como cada acerto adicional vale ao menos 1/log~2~(11)/1.000 no NDCG médio, variações que não "
            "correspondem a um número inteiro de acertos indicam também mudanças de posição dos acertos existentes."
        )
        if any(self.dif(m, "data_corruption", "sem resposta")[1] == "aumento" for m in MODELOS):
            p2 += (" O aumento não torna a corrupção desejável: as cópias com nota 5 reforçam livros que o próprio "
                   "usuário já avaliou bem, alterando perfis e similaridades.")
        return tabela, p1, p2

    def deslocamento(self) -> str:
        R = self.R
        d = self.det("distribution_drift")
        limiar = R.num("psi|limiar", float(d["threshold"].mean()), 4)
        psi = R.num("psi|ataque", float(d["psi"].mean()), 3)
        fpr = R.pct("psi|fpr", float(d["false_positive_rate"].mean()), 1)
        detect = R.inteiro("psi|detectado", d["detectado"].astype(bool).sum())
        i_min = R.menor_intensidade_detectada("distribution_drift", "psi")
        partes = []
        for m in MODELOS:
            txt, cl = self.dif(m, "distribution_drift", "sem resposta")
            partes.append(f"{NOMES[m]}, de {self.ndcg(m, 'distribution_drift', 'inicial', False)} para "
                          f"{self.ndcg(m, 'distribution_drift', 'sem resposta', False)} ({cl})")
        media0 = R.media("popularity", "distribution_drift", "inicial", "media_notas", 3, False)
        media1 = R.media("popularity", "distribution_drift", "sem resposta", "media_notas", 3, False)
        return (
            f"No deslocamento abrupto de distribuição (sintético), a média das notas passou de {media0} para {media1}, "
            f"sem alterar a validade dos registros. O PSI do lote foi {psi}, contra limiar médio de {limiar}; o detector "
            f"disparou em {detect} das {self.sementes} sementes, sem falsos positivos nas atualizações legítimas de "
            f"avaliação ({fpr}), e detectou o deslocamento em todas as sementes a partir de "
            f"{R.pct('psi|min_int', i_min, 0)} de notas alteradas. Sem resposta, o NDCG@10 variou assim: "
            + "; ".join(partes) + ". O *rollback* recuperou os valores iniciais por construção."
        )

    def tabela_operacional(self) -> list[list[str]]:
        R = self.R
        linhas = [["Modelo", "Condição", "p50 (ms)", "Média (ms)", "p95 (ms)", "Acima do SLO", "NDCG@10"]]
        for c in ("latency_degradation",):
            for m in MODELOS:
                for est in ("inicial", "sem resposta", "com resposta"):
                    if c == "dependency_outage" and est == "inicial":
                        continue
                    lat = R.lat(m, c, est)
                    acima = R.valor(m, c, est, "fracao_acima_slo_media") if est != "inicial" else float("nan")
                    linhas.append([
                        NOMES[m].capitalize(), est.capitalize(),
                        R.num(f"lat|{m}|{c}|{est}|p50", float(lat["p50_ms"]), 1),
                        R.num(f"lat|{m}|{c}|{est}|media", float(lat["media_ms"]), 1),
                        R.num(f"lat|{m}|{c}|{est}|p95", float(lat["p95_ms"]), 1),
                        "–" if est == "inicial" else R.pct(f"lat|{m}|{c}|{est}|slo", acima, 1),
                        self.ndcg(m, c, est, False),
                    ])
        return linhas

    def latencia(self) -> tuple[str, str, str]:
        R = self.R
        ps = R.por_semente
        lat = ps[(ps["cenario"] == "latency_degradation") & (ps["estado"] == "com resposta")]
        abrir = lat["breaker_reqs_ate_abrir"]
        fechar = lat["breaker_reqs_ate_fechar_apos_falha"]
        fora = int(lat["breaker_aberturas_fora_da_falha"].sum())
        fb = R.media("item_item", "latency_degradation", "com resposta", "atendidas_fallback", 0, False)
        partes = []
        fr = {m: (br(100 * R.valor(m, "latency_degradation", "sem resposta", "fracao_acima_slo_media"), 1),
                  br(100 * R.valor(m, "latency_degradation", "com resposta", "fracao_acima_slo_media"), 1)) for m in MODELOS}
        if len(set(fr.values())) == 1:
            m = MODELOS[0]
            s0 = R.pct("slo|todos|sem", R.valor(m, "latency_degradation", "sem resposta", "fracao_acima_slo_media"), 1)
            s1 = R.pct("slo|todos|com", R.valor(m, "latency_degradation", "com resposta", "fracao_acima_slo_media"), 1)
            partes.append(f"de {s0} para {s1} nos três modelos")
        else:
            for m in MODELOS:
                s0 = R.pct(f"slo|{m}|sem", R.valor(m, "latency_degradation", "sem resposta", "fracao_acima_slo_media"), 1)
                s1 = R.pct(f"slo|{m}|com", R.valor(m, "latency_degradation", "com resposta", "fracao_acima_slo_media"), 1)
                partes.append(f"{NOMES[m]}, de {s0} para {s1}")
        p1 = (
            "No cenário de latência, a espera atingiu 30% das requisições; sem resposta, a fração de requisições acima "
            "do SLO foi próxima a essa proporção em todos os modelos. Com o *circuit breaker*, o circuito abriu após "
            f"{R.num('breaker|abrir_media', float(abrir.mean()), 1)} requisições degradadas em média (de {br_int(abrir.min())} "
            f"a {br_int(abrir.max())}) e fechou "
            f"{R.num('breaker|fechar_media', float(fechar.mean()), 1)} requisições, em média, após o fim da janela; "
            + ("sem aberturas fora da janela de falha. " if fora == 0 else
               f"houve {R.inteiro('breaker|fora', fora)} aberturas fora da janela de falha. ")
            + "A fração acima do SLO caiu: "
            + "; ".join(partes) + ". A Tabela 4 apresenta p50, média e p95 por modelo, sem agregá-los entre modelos."
        )
        partes_ndcg = []
        for m in ("content_tags", "item_item"):
            partes_ndcg.append(f"{NOMES[m]}, de {self.ndcg(m, 'latency_degradation', 'sem resposta', False)} para "
                               f"{self.ndcg(m, 'latency_degradation', 'com resposta', False)}")
        p2 = (
            f"O custo foi a perda de personalização: em média {fb} das 1.000 requisições foram atendidas pelo "
            "*fallback*, e o NDCG@10 caiu no " + " e no ".join(partes_ndcg) + ". Sem resposta, a espera não altera a "
            "lista, e o NDCG permaneceu igual ao inicial; o p95 e a fração acima do SLO, e não o NDCG, evidenciam o "
            "problema."
        )
        partes_o = []
        for m in MODELOS:
            f0 = R.media(m, "dependency_outage", "sem resposta", "falhas", 1, False)
            f1 = R.media(m, "dependency_outage", "com resposta", "falhas", 1, False)
            partes_o.append(f"{NOMES[m]}: {f0} → {f1} falhas")
        iguais = len({tuple(ps[(ps["cenario"] == "dependency_outage") & (ps["modelo"] == m) & (ps["estado"] != "inicial")]
                            .sort_values(["semente", "estado"])["falhas"]) for m in MODELOS}) == 1
        if iguais:
            partes_o = [partes_o[0].split(": ", 1)[1] + " por semente, idênticas nos três modelos"]
        d0 = R.media("item_item", "dependency_outage", "sem resposta", "disponibilidade_pct", 1, False)
        d1 = R.media("item_item", "dependency_outage", "com resposta", "disponibilidade_pct", 1, False)
        n_ct = [self.ndcg("content_tags", "dependency_outage", e, False) for e in ("inicial", "sem resposta", "com resposta")]
        n_ii = [self.ndcg("item_item", "dependency_outage", e, False) for e in ("inicial", "sem resposta", "com resposta")]
        ab = ps[(ps["cenario"] == "dependency_outage") & (ps["estado"] == "com resposta")]["breaker_reqs_ate_abrir"]
        p3 = (
            f"Na indisponibilidade, a disponibilidade passou de 100% para {d0}% sem resposta e para {d1}% com resposta "
            f"(média por modelo; {'; '.join(partes_o)}). Como a falha é sorteada pela mesma sequência "
            "pseudoaleatória nos três modelos, esses valores são a mesma observação repetida, e não três observações "
            f"independentes. As falhas restantes ocorrem antes da abertura do circuito "
            f"({R.num('breaker|out_abrir', float(ab.mean()), 1)} requisições em média) e nas chamadas de teste do estado "
            "semiaberto, ou seja, decorrem do desenho do *circuit breaker*. O NDCG@10 do "
            f"conteúdo foi {n_ct[0]} no estado inicial, {n_ct[1]} sem resposta e {n_ct[2]} com resposta; o do "
            f"item-item, {n_ii[0]}, {n_ii[1]} e {n_ii[2]}. "
        )
        menor = {m: R.valor(m, "dependency_outage", "com resposta", "ndcg_at_10_media")
                 < R.valor(m, "dependency_outage", "sem resposta", "ndcg_at_10_media") for m in ("content_tags", "item_item")}
        if all(menor.values()):
            p3 += ("Assim, embora o *fallback* tenha reduzido as falhas, as listas não personalizadas acertaram menos "
                   "itens retidos do que as requisições personalizadas que não falharam: recuperar disponibilidade não "
                   "equivale a preservar relevância. ")
        elif any(menor.values()):
            pior = [NOMES[m] for m, v in menor.items() if v][0]
            melhor = [NOMES[m] for m, v in menor.items() if not v][0]
            p3 += (f"No {pior}, as listas não personalizadas do *fallback* acertaram menos itens retidos do que as "
                   f"requisições personalizadas que não falharam; no {melhor}, o *fallback* recuperou parte "
                   "da perda. Recuperar disponibilidade, portanto, não garante preservar relevância. ")
        p3 += "Um *fallback* mais adequado reutilizaria listas personalizadas em *cache*."
        return p1, p2, p3

    def sintese(self) -> str:
        grupos: dict[str, list[str]] = {}
        for c in CENARIOS:
            for m in MODELOS:
                _, cl = self.dif(m, c, "sem resposta")
                grupos.setdefault(cl, []).append(f"{NOMES[m]}/{CEN[c]}")
        ordem = ["queda", "aumento", "sem diferença detectável", "igual"]
        nomes = {"queda": "com queda", "aumento": "com aumento", "sem diferença detectável": "sem diferença detectável",
                 "igual": "idênticas ao inicial em todas as sementes"}
        partes = []
        for k in ordem:
            if k in grupos:
                n = len(grupos[k])
                lista = f" ({', '.join(grupos[k])})" if k in ("queda", "aumento") else ""
                partes.append(f"{self.R.inteiro(f'sintese|{k}', n)} {nomes[k]}{lista}")
        return (
            "Entre as 18 comparações pareadas de NDCG@10 entre o estado inicial e a condição sem resposta, houve "
            + "; ".join(partes) + ". Classificou-se como queda ou aumento a diferença cujo IC 95% por *bootstrap* não "
            "incluiu zero."
        )

    def observabilidade(self) -> list[str]:
        o = self.obs
        if not o:
            if self.rascunho:
                return ["[PENDENTE: resultados da rodada de observabilidade]"]
            raise SystemExit("resumo da rodada de observabilidade ausente (revisao/resultados/observabilidade/)")
        R = self.R
        rotulo = {
            "LatenciaP95Elevada": "latência p95 elevada", "FalhasDeDependencia": "falhas de dependência",
            "CircuitBreakerAberto": "circuit breaker aberto", "QualidadeDosDadosDegradada": "qualidade dos dados degradada",
            "DetectorDeDadosAcimaDoLimiar": "detector acima do limiar",
        }
        partes = []
        for item in o["alertas"]:
            atraso = item.get("atraso_s")
            chave = "obs|" + item["alerta"] + "|" + item["cenario"]
            partes.append(f"{rotulo[item['alerta']]} ({item['cenario']}), "
                          + (f"{R.num(chave, atraso, 1)} s" if atraso is not None else "sem disparo"))
        indevidos = o.get("indevidos", 0)
        sem_alerta = len(o.get("janelas_sem_alerta", []))
        fechamento = (
            "Nenhum alerta disparou fora da perturbação correspondente"
            if indevidos == 0 else
            f"Houve {R.inteiro('obs|indevidos', indevidos)} disparo(s) fora da perturbação correspondente"
        ) + (
            ", e toda janela de falha gerou o alerta esperado." if sem_alerta == 0 else
            f", e {R.inteiro('obs|sem_alerta', sem_alerta)} janela(s) de falha não geraram o alerta esperado."
        )
        p = (
            f"Uma semente adicional (semente {o['semente']}) foi executada sequencialmente com Prometheus "
            f"{o['prometheus_versao']} coletando as métricas exportadas a cada {o['intervalo_coleta_s']} s, regras de "
            f"alerta avaliadas no mesmo intervalo e Grafana {o['grafana_versao']} exibindo o painel da bateria. "
            "O tempo entre o início de cada perturbação e o primeiro disparo do alerta correspondente (máximo entre os "
            "modelos) foi: " + "; ".join(partes) + ". Para os alertas de dados, a referência é a publicação das "
            "métricas da condição. " + fechamento + " Consultas PromQL, regras e capturas do painel estão no material "
            "suplementar."
        )
        return [p]


# ----------------------------------------------------------------------------
# Edição do documento
# ----------------------------------------------------------------------------

def substituir_imagem(doc: TrackedDocument, legenda_p, nova: Path, nome_media: str,
                      largura_cm: float | None = None) -> None:
    """Exclui (com marca) o desenho do parágrafo seguinte à legenda e insere a nova imagem."""
    alvo = legenda_p.getnext()
    while alvo is not None and not list(alvo.iter(q("w:drawing"))):
        alvo = alvo.getnext()
    desenho_run = next(r for r in alvo.iter(q("w:r")) if r.find(q("w:drawing")) is not None)
    blip = next(desenho_run.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}blip"))
    rels_path = doc.root_dir / "word/_rels/document.xml.rels"
    rels = etree.parse(str(rels_path))
    ids = [int(r.get("Id")[3:]) for r in rels.getroot() if r.get("Id", "").startswith("rId")]
    novo_id = f"rId{max(ids) + 1}"
    rel = etree.SubElement(rels.getroot(), "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship")
    rel.set("Id", novo_id)
    rel.set("Type", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image")
    rel.set("Target", f"media/{nome_media}")
    rels.write(str(rels_path), xml_declaration=True, encoding="UTF-8", standalone=True)
    shutil.copy(nova, doc.root_dir / "word/media" / nome_media)
    novo_run = etree.fromstring(etree.tostring(desenho_run))
    novo_blip = next(novo_run.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}blip"))
    novo_blip.set("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed", novo_id)
    # mantém a largura; ajusta a altura à proporção da nova imagem
    from PIL import Image  # noqa: PLC0415
    with Image.open(nova) as img:
        w, h = img.size
    for ext in novo_run.iter("{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}extent",
                             "{http://schemas.openxmlformats.org/drawingml/2006/main}ext"):
        cx = int(largura_cm * 360000) if largura_cm else int(ext.get("cx"))
        ext.set("cx", str(cx))
        ext.set("cy", str(int(cx * h / w)))
    for doc_pr in novo_run.iter("{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}docPr"):
        doc_pr.set("id", str(9000 + int(novo_id[3:])))
    _ = blip
    wrapper_del = doc._mark("w:del")
    desenho_run.addprevious(wrapper_del)
    wrapper_del.append(desenho_run)
    wrapper_ins = doc._mark("w:ins")
    wrapper_ins.append(novo_run)
    wrapper_del.addnext(wrapper_ins)


def ajustar_rel_tipo_png(root: Path) -> None:
    ct = root / "[Content_Types].xml"
    texto = ct.read_text(encoding="utf-8")
    if 'Extension="png"' not in texto:
        texto = texto.replace("<Types ", "<Types ", 1).replace(
            "</Types>", '<Default Extension="png" ContentType="image/png"/></Types>')
        ct.write_text(texto, encoding="utf-8")


def responder(unpacked: Path, parent: int, texto: str) -> int:
    saida = subprocess.run(
        [sys.executable, str(SKILL / "comment.py"), str(unpacked), texto, "--parent", str(parent),
         "--author", AUTOR, "--initials", INICIAIS],
        check=True, capture_output=True, text=True,
    ).stdout
    novo = int(re.search(r"id=(\d+)", saida).group(1))
    return novo


def ancorar_respostas(doc: TrackedDocument, pares: list[tuple[int, int]]) -> None:
    corpo = doc.body
    for parent, novo in pares:
        inicio = next(e for e in corpo.iter(q("w:commentRangeStart")) if e.get(q("w:id")) == str(parent))
        fim = next(e for e in corpo.iter(q("w:commentRangeEnd")) if e.get(q("w:id")) == str(parent))
        ref_run = next(e for e in corpo.iter(q("w:commentReference")) if e.get(q("w:id")) == str(parent)).getparent()
        s = etree.Element(q("w:commentRangeStart"))
        s.set(q("w:id"), str(novo))
        inicio.addnext(s)
        e = etree.Element(q("w:commentRangeEnd"))
        e.set(q("w:id"), str(novo))
        fim.addprevious(e)
        r = etree.fromstring(etree.tostring(ref_run))
        r.find(q("w:commentReference")).set(q("w:id"), str(novo))
        ref_run.addnext(r)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--resultados", type=Path, default=ROOT / "revisao/resultados")
    parser.add_argument("--saida", type=Path, default=ROOT / "revisao/Artigo_corrigido.docx")
    parser.add_argument("--trabalho", type=Path, default=ROOT / "revisao/trabalho/build")
    parser.add_argument("--figuras", type=Path, default=ROOT / "revisao/figuras")
    parser.add_argument("--data", default="2026-12-09T12:00:00Z")
    parser.add_argument("--rascunho", action="store_true", help="permite gerar sem a rodada de observabilidade")
    op = parser.parse_args()

    R = Resultados(op.resultados)
    ambiente = json.loads((op.resultados / "execucoes/ambiente.json").read_text(encoding="utf-8"))
    obs_path = op.resultados / "observabilidade/resumo_observabilidade.json"
    observ = json.loads(obs_path.read_text(encoding="utf-8")) if obs_path.exists() else None
    arred = json.loads((ROOT / "revisao/resultados/arredondamento_2017.json").read_text(encoding="utf-8"))
    T = Texto(R, ambiente, observ, arred)
    T.rascunho = op.rascunho

    if op.trabalho.exists():
        shutil.rmtree(op.trabalho)
    shutil.copytree(ROOT / "revisao/trabalho/unpacked", op.trabalho)
    doc = TrackedDocument(op.trabalho, AUTOR, op.data)
    P = doc.paragraph
    respostas: dict[int, tuple[str, str]] = {}
    originais = doc.tables()  # referências estáveis às 9 tabelas do original
    tab1, eq_tabs, quadro_tpl = originais[0], [originais[1], originais[2], originais[3], originais[5]], originais[4]

    # ------------------------------------------------------------------ resumo
    doc.replace_paragraph(P("RESUMO: Os sistemas de recomendação"), T.resumo())
    doc.replace_paragraph(P("ABSTRACT: Recommender systems depend"), T.abstract())

    # ------------------------------------------------------------- introdução
    doc.replace_paragraph(
        P("A utilidade da recomendação, no entanto"),
        "A utilidade da recomendação, no entanto, não depende apenas do algoritmo. Avaliações artificiais podem "
        "promover ou prejudicar um item; alterações na distribuição das notas podem deslocar o *ranking*; registros "
        "inválidos podem contaminar o treinamento; e falhas de dependência podem tornar o serviço indisponível. Em "
        "todos esses casos, o sistema pode responder com código de sucesso e, ainda assim, oferecer uma lista pior "
        "ou não personalizada.")
    doc.replace_paragraph(
        P("Essa característica é particularmente relevante"),
        "Esse aspecto é relevante porque recomendadores operam em ciclos de realimentação: a lista apresentada "
        "influencia avaliações futuras, que alimentam novas listas. Liu e Dean (2022) tratam esses sistemas como "
        "estruturas sociotécnicas cuja segurança depende de reconhecer desvios; uma degradação não detectada pode, "
        "assim, permanecer no ciclo e afetar a confiança do usuário e o próprio modelo.")
    doc.replace_paragraph(
        P("Ataques de injeção de perfis, denominados"),
        "Ataques de injeção de perfis (*shilling attacks*) exploram essa dependência: no *push attack*, perfis "
        "artificiais elevam um item-alvo; no *nuke attack*, rebaixam-no. Como os dados injetados são sintaticamente "
        "válidos, a avaliação deve considerar o impacto sobre o alvo, e não apenas uma medida agregada de acurácia "
        "(Gunes et al., 2014).")
    doc.replace_paragraph(
        P("Nesse contexto, a observabilidade permite inferir"),
        "Nesse contexto, a observabilidade permite inferir o estado interno do sistema a partir de seus sinais: "
        "métricas, *logs* e *traces*. A instrumentação, isoladamente, não corrige um *ranking*; o benefício surge "
        "quando um sinal acionável é associado a uma medida do dano e a uma ação, como quarentena, *rollback*, "
        "*circuit breaker* ou *fallback*. No protótipo, Prometheus e Grafana cobrem o pilar de métricas, e sua "
        "capacidade de registrar os eventos da bateria foi verificada experimentalmente; *logs* e *traces* "
        "centralizados ficaram fora do escopo.")
    doc.replace_paragraph(
        P("Estudos aplicados também evidenciam"),
        "Trabalhos sobre validação de dados para aprendizado de máquina, deriva de conceito, robustez de "
        "recomendadores a ataques e padrões de resiliência tratam essas dimensões de forma separada. A Subseção 2.5 "
        "compara esses trabalhos e situa a lacuna abordada nesta pesquisa: medir, sob um mesmo protocolo, o dano de "
        "cada perturbação e o custo de cada resposta.")
    doc.replace_paragraph(
        P("Diante disso, formulou-se a seguinte pergunta"),
        "Diante disso, formularam-se duas perguntas de pesquisa. Dado que um sinal de degradação está disponível, "
        "como respostas específicas alteram relevância, cobertura, integridade, latência e disponibilidade? E "
        "detectores calibrados apenas em dados legítimos, sem conhecer os perfis ou as linhas injetadas, produzem "
        "esse sinal, com que taxa de falsos positivos? O objetivo geral foi desenvolver uma aplicação funcional de "
        "recomendação de livros e avaliar essas questões de maneira controlada. Para isso, foram implementados três "
        "modelos, um laboratório com seis cenários de perturbação, três detectores calibrados e uma bateria pareada, "
        f"repetida em {T.sementes} sementes, que compara o estado inicial, a condição sem resposta e a condição com "
        "resposta.")
    doc.replace_paragraph(
        P("As contribuições do trabalho são"),
        "As contribuições do trabalho são: um protótipo web integrado, implantável localmente ou em Kubernetes/EKS; "
        "um protocolo pareado e reprodutível, que não altera o banco principal e registra versão dos dados, código e "
        "ambiente; a mensuração conjunta de qualidade da recomendação, qualidade dos dados e operação, com "
        "variabilidade entre sementes; a avaliação de detectores calibrados em dados legítimos; e a discussão do "
        "custo de cada resposta. Uma simulação exploratória disponível na interface foi usada apenas para "
        "planejamento e não compõe as conclusões.")

    # ------------------------------------------------------------- seção 2
    doc.replace_paragraph(
        P("Um sistema de recomendação estima quais itens"),
        "Um sistema de recomendação estima a utilidade dos itens para um usuário e os organiza em uma lista. A "
        "recomendação baseada em conteúdo representa os itens por atributos; a filtragem colaborativa usa padrões "
        "compartilhados de interação, supondo que usuários ou itens com históricos semelhantes terão comportamento "
        "semelhante (Khusro; Ali; Ullah, 2016).")
    doc.replace_paragraph(
        P("Na abordagem baseada em conteúdo, a qualidade depende"),
        "No domínio de livros, tags comunitárias podem formar o perfil do item. Neste trabalho, as tags foram "
        "tratadas como conjuntos e comparadas pelo índice de Jaccard, diretamente interpretável, embora não pondere a "
        "importância global de cada tag, como faria o TF-IDF.")
    doc.replace_paragraph(
        P("Na filtragem colaborativa item-item, cada livro"),
        "Na filtragem colaborativa item-item, cada livro é descrito pelo vetor de avaliações recebidas, e a "
        "similaridade entre vetores indica livros avaliados de maneira próxima. Linden, Smith e York (2003) mostraram "
        "que essa estratégia escala para catálogos de comércio eletrônico; no protótipo, usa-se uma matriz esparsa "
        "usuário–item, sem materializar a matriz densa de similaridades.")
    doc.replace_paragraph(
        P("Um ranking de popularidade foi mantido como referência"),
        "Um *ranking* de popularidade foi mantido como referência não personalizada e como *fallback*, em duas "
        "versões: a média regularizada pelo volume de avaliações e a contagem de avaliações, referência recomendada "
        "para comparações justas (Ferrari Dacrema; Cremonesi; Jannach, 2019). A comparação entre os modelos não "
        "pretende eleger um vencedor universal, pois relevância, cobertura, custo e tolerância a falhas são dimensões "
        "diferentes (Herlocker et al., 2004).")
    doc.replace_paragraph(
        P("Além de ataques intencionais, erros de integração"),
        "Além de ataques, erros de integração produzem valores fora do domínio, chaves inexistentes e registros "
        "repetidos, que afetam o modelo mesmo com todos os componentes disponíveis. Por isso, a qualidade dos dados "
        "foi tratada como uma dimensão composta por validade de domínio, integridade referencial e unicidade, medida "
        "por um índice operacional específico do protótipo, que orienta a quarentena do lote.")
    doc.replace_paragraph(
        P("O desvio de distribuição (drift) representa"),
        "A deriva de distribuição (*drift*) designa a mudança da distribuição dos dados ao longo do tempo (Gama et "
        "al., 2014): o novo valor pode ser válido e, ainda assim, alterar o comportamento estatístico. O cenário "
        "construído neste trabalho é mais restrito: 30% das notas são deslocadas para o valor máximo de uma só vez, o "
        "que caracteriza um deslocamento abrupto de distribuição (sintético), mais próximo de uma corrupção de rótulos "
        "do que de uma deriva gradual. Regras de esquema não detectam esse caso, que exige acompanhar a distribuição.")
    doc.replace_paragraph(
        P("Observabilidade corresponde à capacidade de compreender"),
        "Observabilidade corresponde à capacidade de compreender o estado de um sistema a partir de seus sinais. O "
        "termo provém da teoria de controle, na qual um sistema é observável quando seu estado interno pode ser "
        "determinado a partir das saídas (Kalman, 1960). Em sistemas distribuídos, Sridharan (2018) organiza essa "
        "capacidade em torno de métricas, *logs* e *traces*, também apresentados como pilares complementares na "
        "documentação do Kubernetes (Kubernetes Authors, 2026); Kratzke (2022) acrescenta que o registro estruturado "
        "facilita a análise de aplicações nativas de nuvem.")
    doc.replace_paragraph(
        P("Prometheus coleta métricas por endpoints HTTP"),
        "Prometheus coleta métricas por *endpoints* HTTP, armazena séries temporais identificadas por nomes e rótulos "
        "e avalia regras de alerta (Prometheus Authors, 2026); Grafana consome essas séries para visualização. No "
        "sistema, a API expõe métricas HTTP, duração dos experimentos, NDCG, latência, qualidade dos dados e "
        "quantidade de registros, com regras de alerta para latência e indisponibilidade.")
    doc.replace_paragraph(
        P("Para serviços on-line, latência, tráfego"),
        "Para serviços *on-line*, latência, tráfego, erros e saturação são sinais fundamentais, e percentis elevados "
        "evidenciam a cauda que a média oculta (Beyer et al., 2016). Por isso, foram calculados p50, média, p95 e p99 "
        "por modelo e a proporção de requisições acima de um objetivo de nível de serviço (SLO). A disponibilidade foi "
        "a proporção de solicitações bem-sucedidas, avaliada separadamente da relevância.")
    doc.replace_paragraph(
        P("O princípio que orientou o experimento"),
        "O princípio do experimento foi alinhar o mecanismo da falha ao sinal, à resposta e à métrica: corrupção "
        "requer regras de dados e quarentena; deslocamento de distribuição, comparação estatística e *rollback*; "
        "latência, percentis e desvio do caminho degradado; indisponibilidade, contagem de erros e *fallback*; e "
        "*push* e *nuke*, sinais de perfis atípicos e medidas do item-alvo. Não se espera, portanto, que toda "
        "perturbação reduza o NDCG.")

    # 2.5 trabalhos relacionados
    p24_head = P("2.4. Relação entre sinal, resposta e métrica")
    p24 = P("O princípio do experimento foi alinhar")
    h25 = doc.insert_paragraph_after(p24, "2.5. Trabalhos relacionados", template=p24_head)
    t25 = doc.insert_paragraph_after(
        h25,
        "O Quadro 1 compara trabalhos que tratam, separadamente, as dimensões combinadas neste estudo: validação de "
        "lotes de dados (Breck et al., 2019; Schelter et al., 2018), dívida técnica e falhas silenciosas em "
        "aprendizado de máquina (Sculley et al., 2015), deriva (Gama et al., 2014), ataques a recomendadores "
        "(Mobasher et al., 2007; Deldjoo; Di Noia; Merra, 2021) e padrões de estabilidade, como *circuit breaker* "
        "(Nygard, 2018). Entre esses trabalhos, nenhum "
        "mede, sob um mesmo protocolo pareado, o dano de cada perturbação e o custo da resposta sobre relevância, "
        "cobertura, integridade, latência e disponibilidade de um recomendador; esta é a lacuna que o presente "
        "estudo aborda, em escala de prova de conceito (AM: aprendizado de máquina).",
        template=p24)
    q1_caption_tpl = P("Quadro 1 – Estratégias de recomendação implementadas")
    cap = doc.insert_paragraph_after(t25, "Quadro 1 – Trabalhos relacionados e lacuna abordada", template=q1_caption_tpl)
    quadro = [
        ["Trabalho", "Foco e contexto", "Detecção", "Resposta", "Lacuna"],
        ["Breck et al. (2019)", "Validação de dados para AM", "Esquema e estatísticas", "Bloqueio do lote", "Sem efeito no *ranking*"],
        ["Schelter et al. (2018)", "Qualidade de dados em larga escala", "Restrições declarativas", "Relatório", "Sem recomendação"],
        ["Sculley et al. (2015)", "Dívida técnica em AM", "Discute monitoramento", "Não avaliada", "Não experimental"],
        ["Gama et al. (2014)", "Deriva de conceito", "Testes de deriva", "Adaptação do modelo", "Sem listas Top-K"],
        ["Mobasher et al. (2007)", "Ataques a filtragem colaborativa", "Atributos de perfil", "Algoritmos robustos", "Sem dados ou operação"],
        ["Deldjoo, Di Noia e Merra (2021)", "Recomendadores adversariais", "Detecção de ataques", "Treino robusto", "Sem operação"],
        ["Nygard (2018)", "Estabilidade em produção", "Falhas e *timeouts*", "*Circuit breaker*", "Sem relevância"],
        ["Este estudo", "Livros, três modelos", "Volume, PSI, RDMA e regras", "Quarentena, *rollback*, *circuit breaker*, *fallback*", "Dano e custo em conjunto"],
    ]
    tq = doc.new_table_after(cap, quadro_tpl, quadro, widths_twips=[1700, 2100, 1700, 1700, 1872])
    fonte_ref = [x for x in doc.paragraphs() if doc.text_of(x).startswith("Fonte: Elaborado pelos autores")][0]
    doc.insert_paragraph_after(tq, "Fonte: Elaborado pelos autores (2026).", template=fonte_ref)
    # renumeração dos quadros existentes
    cap_q1 = P("Quadro 1 – Estratégias de recomendação implementadas")
    doc.replace(cap_q1, "Quadro 1", "Quadro 2")
    cap_q2 = P("Quadro 2 – Cenários de perturbação, sinais, respostas")
    doc.replace(cap_q2, "Quadro 2", "Quadro 3")

    # ------------------------------------------------------------- 3.1
    doc.replace_paragraph(
        P("A pesquisa foi aplicada, quantitativa e experimental."),
        "A pesquisa foi aplicada, quantitativa e experimental. Desenvolveu-se um protótipo e realizou-se uma bateria "
        "controlada sobre cópias de seu *snapshot*. O desenho foi pareado: para cada combinação entre modelo e "
        "cenário, as condições sem e com resposta usaram a mesma semente, coorte, intensidade, treino, item retido e "
        f"Top-K, e a repetição em {T.sementes} sementes permite estimar a variabilidade entre coortes.")
    p = P("Foram avaliados três modelos e seis cenários de perturbação")
    doc.replace_paragraph(
        p,
        "Foram avaliados três modelos e seis cenários de perturbação: dois ataques por injeção de perfis, dois "
        "incidentes de dados e duas falhas operacionais. Cada combinação originou duas condições (sem e com "
        "resposta), totalizando 3 × 6 × 2 = 36 condições experimentais e 18 comparações pareadas, cada uma com o "
        f"estado inicial como referência. A bateria foi repetida com as sementes 1 a {T.sementes}; em cada semente, "
        f"sortearam-se {br_int(T.usuarios)} usuários de avaliação, a intensidade foi 30% e K foi igual a 10. *Push* e "
        "*nuke* usaram alvos distintos, sorteados a cada semente: no *push*, um livro cuja quantidade de avaliações no "
        "treino está entre os quantis de 10% e 25% (item pouco popular, alvo típico de promoção); no *nuke*, um dos "
        "100 livros mais avaliados (alvo típico de supressão) (Mobasher et al., 2007). Os itens de preenchimento "
        "foram os cinco livros mais avaliados, excluído o alvo. As alterações foram aplicadas apenas em cópias dos "
        "dados; o banco principal não foi modificado.")
    doc.delete_paragraph(P("O sistema também possui um simulador temporal"))

    # ------------------------------------------------------------- 3.2
    dados = T.dados()
    doc.replace_paragraph(
        P("Utilizou-se a base pública Goodbooks-10k"),
        "Utilizou-se a versão atual da base pública Goodbooks-10k (Zając, 2017), obtida do repositório do autor em "
        "9 de dezembro de 2026 (commit 6dd165b), que reúne livros, avaliações, tags comunitárias e marcações de "
        "leitura futura. Essa versão foi preferida à versão inicial de 2017, distribuída no Kaggle, por dois motivos: "
        "a versão inicial limita cada livro a no máximo 100 avaliações, o que torna a contagem inadequada como medida "
        "de popularidade; e a versão atual não contém pares repetidos e mantém as avaliações em ordem cronológica. "
        "A Tabela 1 apresenta as dimensões após a validação.")
    linha_av = tab1.findall(q("w:tr"))[2]
    celulas = linha_av.findall(q("w:tc"))
    for celula, antigo, novo in ((celulas[2], "981.756", br_int(dados["ratings_raw_rows"])),
                                 (celulas[3], "979.478", br_int(dados["ratings_persisted"]))):
        doc.replace(celula.find(q("w:p")), antigo, novo)
    p = P("O pipeline foi composto por leitura dos CSVs")
    doc.replace_paragraph(
        p,
        "O *pipeline* lê os CSVs, valida tipos e identificadores, filtra livros válidos, consolida chaves repetidas, "
        "insere os dados em transação e constrói o *snapshot* dos recomendadores. Pares repetidos de usuário e livro são agrupados pela média, arredondada pela regra explícita da meia "
        "unidade para cima, ⌊x + 0,5⌋, e limitada ao intervalo de 1 a 5. A versão adotada não contém pares repetidos "
        f"de avaliação ({R.inteiro('dados|pares_repetidos', dados['ratings_rows_in_duplicated_pairs'])} linhas "
        "afetadas). Na versão de 2017, a consolidação removia "
        f"{R.inteiro('2017|removidas', arred['linhas_removidas_na_consolidacao'])} linhas, e o arredondamento "
        "bancário da versão submetida (no qual 4,5 resulta em 4) diferia da regra atual em "
        f"{R.inteiro('2017|diferentes', arred['pares_com_resultado_diferente'])} pares. As relações livro–tag "
        "repetidas foram agrupadas preservando-se a maior contagem, o que as reduziu de 999.912 para "
        f"{br_int(dados['book_tags_rows'])}.")
    doc.replace_paragraph(
        P("Para avaliação off-line, foram considerados usuários"),
        "Para a avaliação *off-line*, consideraram-se elegíveis os usuários com pelo menos cinco avaliações cuja "
        f"avaliação mais recente tinha nota maior ou igual a 4 ({R.inteiro('dados|elegiveis', R.resumo['usuarios_elegiveis'])} "
        f"usuários). Em cada semente, {br_int(T.usuarios)} deles foram sorteados, e a avaliação mais recente de cada um "
        "foi retirada como verdade de referência (*leave-last-out*). O treinamento usou todas as demais avaliações da "
        f"base, inclusive as dos usuários não sorteados, num total de "
        f"{R.inteiro('dados|treino', R.resumo['registros_treino_media'])} registros. Antes de qualquer sorteio, as "
        "avaliações foram ordenadas por usuário, posição cronológica e livro, de modo que o resultado não depende da "
        "ordem física das linhas.")

    # ------------------------------------------------------------- 3.3
    doc.replace_paragraph(
        P("O protótipo é composto por interface React"),
        "O protótipo, denominado BookMarket, é composto por interface React servida por Nginx, API FastAPI, banco "
        "PostgreSQL e módulos de recomendação em Python. A autenticação usa senha com *hash* e *token* assinado, e "
        "operações administrativas, como carga, reconstrução e experimentação, exigem privilégio validado no "
        "*backend*. Quando avaliações, tags ou listas de leitura mudam, a API reconstrói o *snapshot* dos "
        "recomendadores. A Figura 1 apresenta os componentes e seus principais fluxos.")
    doc.replace_paragraph(
        P("A aplicação disponibiliza catálogo, detalhes de livros"),
        "A aplicação oferece catálogo, detalhes de livros, avaliações, tags, lista “quero ler” e recomendações por "
        "livro e por usuário (Figura 2). O empacotamento usa Docker, e os *manifests* permitem execução em "
        "Kubernetes ou Amazon EKS; o ambiente em nuvem foi usado temporariamente e removido após os testes.")
    doc.replace_paragraph(
        P("A API é instrumentada com contadores, gauges"),
        "A API é instrumentada com contadores, *gauges* e histogramas Prometheus, além das métricas HTTP do FastAPI, "
        "coletadas por ServiceMonitor e exibidas no Grafana. As decisões de quarentena, *rollback*, *circuit breaker* "
        "e *fallback* são executadas pelo orquestrador do laboratório a partir dos detectores definidos no código, e "
        "não pelo Alertmanager; para a Subseção 4.6, o orquestrador também publicou as métricas da bateria em um "
        "*endpoint* coletado por Prometheus.")

    # ------------------------------------------------------------- 3.4 equações
    p = P("A linha de base agrega contagem e média por livro.")
    doc.replace(p, "Seja v_i a quantidade de avaliações do item i, R_i sua média, C a média global e m o percentil 75 "
                   "de v. O escore é dado pela Equação 1.",
                "Seja v~i~ a quantidade de avaliações do item i, R~i~ sua média, C a média global e m o percentil 75 "
                "das quantidades. O escore é a média ponderada da Equação 1, conhecida como *weighted rating* e usada, "
                "por exemplo, no *ranking* do IMDb (IMDb, 2026).")
    doc.insert_equation_paragraph_after(eq_tabs[0], eq_wr(), "1")
    doc.delete_table(eq_tabs[0])
    doc.insert_equation_paragraph_after(eq_tabs[1], eq_jaccard(), "2")
    doc.delete_table(eq_tabs[1])
    p = P("Para formar o perfil, selecionaram-se os cinco livros")
    doc.replace_paragraph(
        p,
        "Para formar o perfil, selecionaram-se os cinco livros mais bem avaliados pelo usuário no treino. O escore de "
        "um candidato c é dado pela Equação 3, em que J̃(u,c) é a média do índice de Jaccard entre c e esses livros, "
        "ponderada pela nota de cada um dividida por 5; R̄~c~ é a nota média do livro no Goodreads (atributo "
        "average_rating do arquivo books.csv), dividida por 5 para ficar no intervalo [0, 1]; e o indicador vale 1 "
        "quando c está na lista “quero ler” L~u~ do usuário. Os três termos são parcelas aditivas com coeficientes "
        "0,7, 0,2 e 0,1, fixados heuristicamente antes dos experimentos. Na análise de sensibilidade, o NDCG@10 "
        f"inicial foi {T.sensibilidade()}. Para evitar vazamento, o item retido foi removido da lista “quero ler” "
        f"do próprio usuário ({T.vazamento()} ocorrências nas {T.sementes} sementes). Livros já avaliados foram "
        "excluídos, e as interseções foram calculadas em lote sobre uma matriz esparsa binária; não se empregou "
        "TF-IDF.")
    doc.insert_equation_paragraph_after(p, eq_conteudo(), "3")
    p = P("O modelo colaborativo construiu uma matriz esparsa M")
    doc.replace(p, "Os vetores de item foram normalizados pela norma L2. A similaridade de cosseno entre os itens i e j "
                   "é indicada na Equação 3.",
                "Os vetores de item, com as notas brutas e zero na ausência de avaliação, foram normalizados pela norma "
                "L2, e a similaridade entre os itens i e j é o cosseno da Equação 4. Sarwar et al. (2001) recomendam o "
                "cosseno ajustado, que centraliza as notas pela média de cada usuário e mede concordância de "
                "preferência; o cosseno sobre notas brutas, mantido aqui por ser o modelo implantado no protótipo, "
                "tende a refletir co-ocorrência. Essa escolha é uma limitação do modelo, e não do protocolo.")
    doc.insert_equation_paragraph_after(eq_tabs[2], eq_cosseno(), "4")
    doc.delete_table(eq_tabs[2])
    p = P("Para cada candidato, as similaridades com os itens avaliados")
    doc.replace_paragraph(
        p,
        "A predição para um candidato i é a média das notas do usuário ponderada pelas similaridades com os itens j "
        "que ele avaliou, I~u~ (Equação 5) (Sarwar et al., 2001). Itens já vistos e candidatos com escore não "
        "positivo são descartados, e empates são resolvidos pelo identificador do livro. Se não houver dez "
        "candidatos, o restante é preenchido pelos livros de maior nota média no Goodreads; nas "
        f"{T.sementes} sementes, {T.preenchimento()}. O Quadro 2 sintetiza as três "
        "estratégias.")
    doc.insert_equation_paragraph_after(p, eq_predicao(), "5")
    quadro_modelos = doc.tables()
    quadro_modelos = [t for t in quadro_modelos if "Jaccard de tags (0,7)" in "".join(x.text or "" for x in t.iter(q("w:t")))][0]
    celula = [c for c in quadro_modelos.iter(q("w:tc")) if "Jaccard de tags (0,7)" in "".join(x.text or "" for x in c.iter(q("w:t")))][0]
    doc.replace(celula.find(q("w:p")), "Jaccard de tags (0,7), nota média (0,2) e “quero ler” (0,1)",
                "0,7 × Jaccard de tags + 0,2 × nota média/5 + bônus de 0,1 para “quero ler” (Equação 3)")
    celula = [c for c in quadro_modelos.iter(q("w:tc")) if "Média regularizada por volume" in "".join(x.text or "" for x in c.iter(q("w:t")))][0]
    doc.replace(celula.find(q("w:p")), "Média regularizada por volume de avaliações",
                "Média regularizada por volume de avaliações (Equação 1)")
    celula = [c for c in quadro_modelos.iter(q("w:tc")) if "Matriz esparsa e similaridade de cosseno" in "".join(x.text or "" for x in c.iter(q("w:t")))][0]
    doc.replace(celula.find(q("w:p")), "Matriz esparsa e similaridade de cosseno ponderada pelas notas",
                "Cosseno sobre notas brutas e predição ponderada (Equações 4 e 5)")

    # ------------------------------------------------------------- 3.5
    doc.replace_paragraph(
        P("O item relevante retido para cada usuário foi procurado no Top-10."),
        "O item retido de cada usuário foi procurado no Top-10; encontrado na posição r, o ganho é 1/log~2~(r + 1) e, "
        "caso contrário, zero. Com um único item relevante por usuário, o ganho ideal é 1, e o NDCG@10 é a média "
        "desse ganho entre os usuários U da coorte (Equação 6).")
    doc.insert_equation_paragraph_after(eq_tabs[3], eq_ndcg(), "6")
    doc.delete_table(eq_tabs[3])
    doc.replace_paragraph(
        P("Precision@10 foi calculada como o número de acertos"),
        "Precision@10 é o número de acertos dividido por |U| × 10; Recall@10 e Hit Rate@10 coincidem neste desenho e "
        "correspondem à proporção de usuários com acerto. A cobertura é a fração dos 10.000 livros presentes nas "
        f"recomendações; com {br_int(T.usuarios)} usuários e dez posições, seu teto é min(1; {br_int(T.usuarios)} × "
        "10/10.000) = 1, de modo que não é limitada pelo desenho (Herlocker et al., 2004; Järvelin; Kekäläinen, 2002). "
        "Para cada condição, reportam-se média ± desvio-padrão entre sementes e IC 95% por *bootstrap* (2.000 "
        "reamostragens) sobre as unidades usuário-semente; para o Hit Rate, o IC de Wilson (Wilson, 1927) sobre o "
        "total de acertos.")
    p = P("O índice de qualidade dos dados foi definido como")
    doc.replace(p, "O índice de qualidade dos dados foi definido como max(0, 1 − t_inval − t_orf − t_dup), em que as "
                   "três taxas representam domínio inválido, referências órfãs e duplicidade por par usuário–livro. A "
                   "duplicidade contabilizou todas as ocorrências dos pares repetidos, e as três taxas podiam se "
                   "sobrepor; portanto, o índice é um sinal operacional do lote, não uma decomposição estatística "
                   "independente.",
                "O índice de qualidade dos dados é a proporção de linhas do lote sem nenhuma violação (Equação 7), em "
                "que I, O e D são os conjuntos de linhas com domínio inválido, referência órfã e duplicidade por par "
                "usuário–livro (todas as ocorrências do par), e N é o total de linhas. Por usar a união, cada linha é "
                "penalizada uma única vez, ainda que acumule violações.")
    doc.replace(p, "consolidadas nos percentis 50, 95 e 99.", "consolidadas em p50, média, p95 e p99.")
    doc.insert_equation_paragraph_after(p, eq_qualidade(), "7")

    # ------------------------------------------------------------- 3.6
    p = P("Os seis cenários foram construídos para afetar")
    doc.replace_paragraph(
        p,
        "O Quadro 3 relaciona alteração, sinal, resposta e indicador de cada cenário. A condição sem resposta manteve "
        "o lote alterado; na condição com resposta, um detector avaliou o lote e, quando disparado, a resposta "
        "restaurou o *snapshot* íntegro ou alterou o caminho de atendimento. Nenhum detector usou a informação de "
        "quais perfis ou linhas foram injetados: os limiares foram calibrados em dados legítimos, a taxa de falsos "
        "positivos (FPR) foi medida em outros dados legítimos e a detecção foi avaliada também em intensidades "
        "menores (curvas de poder, no material suplementar).")
    det = doc.insert_paragraph_after(
        p,
        "Para *push* e *nuke*, o detector procura explosões de volume por livro (Equação 8): c~i~ é a contagem do livro "
        "i no lote e E~i~, a contagem esperada pela participação do livro no histórico anterior; o lote é sinalizado "
        "quando o máximo T supera o maior valor observado nas janelas cronológicas legítimas de calibração, cada uma "
        "com 1% do treino, e a resposta é a quarentena dos perfis novos do lote que avaliaram os livros sinalizados. "
        "Como referência da literatura, aplicou-se também o atributo RDMA (Mobasher et al., 2007), com limiar no "
        "quantil de 99,5% dos usuários legítimos. Na corrupção, aplicaram-se regras de domínio, integridade "
        "referencial e unicidade. No deslocamento abrupto de distribuição (sintético), o sinal é o índice de "
        "estabilidade populacional (PSI) entre as proporções das cinco classes de nota no treino (e~k~) e no lote "
        "(a~k~) (Equação 9) (Yurdakul, 2018), com limiar igual ao maior PSI em 13 atualizações cronológicas "
        "legítimas; a FPR foi estimada em outras 13, e a resposta é o *rollback*. Nos cenários operacionais, o sinal "
        "é a própria falha ou lentidão observada em cada chamada.")
    e8 = doc.insert_equation_paragraph_after(det, eq_burst(), "8")
    doc.insert_equation_paragraph_after(e8, eq_psi(), "9")
    doc.replace_paragraph(
        P("Nos ataques push e nuke, foram criados 600 usuários"),
        "Nos ataques *push* e *nuke*, a intensidade de 30% corresponde a perfis artificiais em número igual a 30% dos "
        f"{br_int(R.resumo['dados']['users'])} usuários da base. Cada perfil avaliou o alvo e os cinco itens de "
        "preenchimento: o *push* atribuiu nota 5 ao alvo e 4 aos itens de preenchimento, e o *nuke*, nota 1 ao alvo e "
        "5 aos itens de preenchimento.")
    doc.replace_paragraph(
        P("Na corrupção, uma amostra de 11.226 linhas"),
        "Na corrupção, uma amostra de 30% do treino foi copiada e anexada: um terço recebeu nota 9; outro terço "
        "recebeu um mesmo identificador de livro inexistente; e o restante manteve a chave original com nota 5. Na "
        "condição com resposta, o lote foi colocado em quarentena. No deslocamento abrupto de distribuição "
        "(sintético), 30% das avaliações existentes foram alteradas para 5.")
    doc.replace_paragraph(
        P("No cenário de latência, adicionou-se espera de 46 ms"),
        f"Nos cenários operacionais, cada semente processou as {br_int(T.usuarios)} requisições da coorte em sequência, "
        "e a falha atingiu uma janela contígua de 30% das requisições, iniciada em 20% da sequência. Na latência, cada "
        "chamada da janela recebeu espera de 46 ms (0,01 + 0,30 × 0,12 s); na indisponibilidade, cada chamada da "
        "janela falhou com probabilidade de 60%. A dependência que falha é a chamada ao modelo de recomendação; o "
        "*fallback* é uma lista de popularidade calculada previamente e mantida em memória pela API, que não passa por "
        "essa chamada e, por isso, não é afetada pela falha. A resposta é um *circuit breaker* (Nygard, 2018) com "
        "janela das últimas 10 chamadas: o circuito abre quando 5 delas falham ou excedem o SLO, definido como o p99 "
        "da latência inicial do modelo acrescido de 10 ms; aberto, desvia as requisições para o *fallback* durante 50 "
        "requisições e então passa ao estado semiaberto, no qual uma chamada de teste bem-sucedida fecha o circuito e "
        "uma falha o reabre. Assim, o sistema volta ao modelo personalizado após a normalização da dependência. A "
        "Figura 3 resume o pareamento.")
    quadro3 = [t for t in doc.tables() if "Perfis sintéticos e volume do alvo" in "".join(x.text or "" for x in t.iter(q("w:t")))][0]
    linhas_q3 = [
        ["Cenário", "Alteração injetada", "Sinal", "Resposta", "Indicador principal"],
        ["*Push*", "Perfis elevam item pouco popular", "Volume por livro (Eq. 8)", "Quarentena", "Métricas do alvo"],
        ["*Nuke*", "Perfis rebaixam item popular", "Volume por livro (Eq. 8)", "Quarentena", "Métricas do alvo"],
        ["Corrupção", "Notas 9, órfãos e duplicatas", "Regras de dados", "Quarentena", "Índice (Eq. 7)"],
        ["Deslocamento abrupto", "30% das notas para 5", "PSI (Eq. 9)", "*Rollback*", "NDCG@10"],
        ["Latência", "46 ms em 30% das chamadas", "Acima do SLO", "*Circuit breaker*", "% acima do SLO"],
        ["Indisponibilidade", "Falha de 60% em 30% das chamadas", "Falhas", "*Circuit breaker*", "Disponibilidade"],
    ]
    grid = [int(g.get(q("w:w"))) for g in quadro3.find(q("w:tblGrid")).findall(q("w:gridCol"))]
    novo_q3 = doc.new_table_after(quadro3, quadro3, linhas_q3, widths_twips=grid)
    doc.delete_table(quadro3)
    _ = novo_q3

    # ------------------------------------------------------------- 3.7
    doc.delete_paragraph(P("O repositório contém 27 testes automatizados de backend"))
    doc.replace_paragraph(
        P("A bateria foi medida em 19 de outubro de 2026"),
        "Os testes automatizados de *backend* (autenticação, autorização, recomendações, ataques, detectores e "
        "*circuit breaker*) foram executados sem falhas na versão usada. "
        f"A bateria foi executada em 9 de dezembro de 2026, com quatro sementes em paralelo, em média "
        f"{R.num('tempo_semente_min', R.resumo['tempo_por_semente_s'] / 60, 1)} min por semente. Cada execução "
        "registrou o commit do código, os resumos SHA-256 dos arquivos CSV, as versões do Python e das dependências, "
        f"o sistema operacional, a CPU ({ambiente['cpu']}, {ambiente['logical_cpus']} núcleos lógicos) e a memória "
        f"({br(ambiente['memory_gib'], 1)} GiB). Esses registros, os resultados por semente e as tabelas agregadas "
        "compõem o material suplementar, disponível com o código-fonte em "
        "https://github.com/ArthurGasparim/Recommendation-API/tree/artigo-revisado/revisao/resultados.")

    # ------------------------------------------------------------- 4.1
    p41a, p41b = T.resultados_41()
    p = P("O modelo de conteúdo apresentou o maior NDCG@10 inicial")
    doc.replace_paragraph(p, p41a)
    cap_t2 = P("Tabela 2 – Qualidade inicial dos modelos na coorte de cem usuários")
    doc.replace(cap_t2, "na coorte de cem usuários", f"({T.sementes} sementes × {br_int(T.usuarios)} usuários)")
    tab2 = [t for t in doc.tables() if "0,032474" in "".join(x.text or "" for x in t.iter(q("w:t")))][0]
    nova_t2 = doc.new_table_after(tab2, tab2, T.tabela2(), widths_twips=[2100, 1650, 1650, 2350, 1030])
    doc.delete_table(tab2)
    _ = nova_t2
    doc.replace_paragraph(P("Conteúdo e item-item apresentaram comportamentos complementares."), p41b)

    # ------------------------------------------------------------- 4.2
    a1, a2, a3 = T.alvo()
    doc.replace_paragraph(P("O alvo selecionado automaticamente foi o livro 3856."), a1)
    doc.replace_paragraph(P("No nuke, as 600 notas mínimas reduziram"), a2)
    doc.replace_paragraph(P("O NDCG não variou em push e nuke"), a3)

    # ------------------------------------------------------------- 4.3
    tab3, c1, c2 = T.corrupcao()
    p = P("Sem resposta, a corrupção aumentou o conjunto de 37.419")
    doc.replace_paragraph(p, c1)
    cap3 = doc.insert_paragraph_after(p, "Tabela 3 – Contagens absolutas por violação no cenário de corrupção (sem resposta)",
                                      template=P("Tabela 2 – Qualidade inicial dos modelos"))
    t3 = doc.new_table_after(cap3, tab1, tab3, widths_twips=[4200, 3000])
    doc.insert_paragraph_after(t3, "Fonte: Elaborado pelos autores (2026).", template=fonte_ref)
    doc.replace_paragraph(P("O conteúdo sofreu redução de NDCG@10 de 0,032474"), c2)
    doc.replace_paragraph(P("No drift, a média das notas mudou de 3,821935"), T.deslocamento())
    doc.replace(P("4.3. Corrupção e drift"), "drift", "deslocamento abrupto de distribuição")

    # ------------------------------------------------------------- 4.4
    l1, l2, l3 = T.latencia()
    p = P("No ataque de latência, o p95 da popularidade passou")
    doc.replace_paragraph(p, l1)
    cap4 = doc.insert_paragraph_after(p, "Tabela 4 – Latência por modelo no cenário de latência (todas as requisições das sementes)",
                                      template=P("Tabela 2 – Qualidade inicial dos modelos"))
    t4 = doc.new_table_after(cap4, tab1, T.tabela_operacional(),
                             widths_twips=[1550, 1500, 950, 950, 950, 1300, 1550])
    doc.insert_paragraph_after(t4, "Fonte: Elaborado pelos autores (2026).", template=fonte_ref)
    doc.replace_paragraph(P("O NDCG e a disponibilidade permaneceram inalterados nesse cenário."), l2)
    doc.replace_paragraph(P("Na indisponibilidade, os três modelos passaram de 100% para 41%"), l3)
    p = P("O custo apareceu na qualidade.")
    doc.replace_paragraph(
        p,
        "A Figura 4 compara três efeitos centrais da bateria, com média e desvio-padrão entre sementes.")
    cap_t5 = P("Tabela 3 – Síntese dos principais indicadores por condição experimental")
    tab_s = [t for t in doc.tables() if "Latência/média" in "".join(x.text or "" for x in t.iter(q("w:t")))][0]
    fonte_s = tab_s.getnext()
    doc.delete_paragraph(cap_t5)
    doc.delete_table(tab_s)
    doc.delete_paragraph(fonte_s)
    cap_f4 = P("Figura 4 – Efeito da resposta nos indicadores de corrupção, drift e indisponibilidade")
    doc.replace(cap_f4, "drift", "deslocamento abrupto")
    doc.insert_after(cap_f4, "indisponibilidade", f" (média ± desvio-padrão em {T.sementes} sementes)")
    substituir_imagem(doc, cap_f4, op.figuras / "figura4.png", "image_rev4.png")
    cap_f3 = P("Figura 3 – Fluxo da comparação experimental pareada")
    substituir_imagem(doc, cap_f3, op.figuras / "figura3.png", "image_rev3.png")
    # Figura 2 recapturada com os rótulos corrigidos na interface (revisao/figuras/figura2.py)
    cap_f2 = P("Figura 2 – Tela de catálogo da aplicação BookMarket")
    doc.replace(cap_f2, "Tela de catálogo da aplicação BookMarket",
                "Recomendações por conteúdo e colaborativas na aplicação BookMarket")
    substituir_imagem(doc, cap_f2, op.figuras / "figura2.png", "image_rev2.png", largura_cm=9.0)
    ajustar_rel_tipo_png(op.trabalho)

    # ------------------------------------------------------------- 4.5
    doc.replace_paragraph(P("Entre as 18 comparações de NDCG inicial e atacado"), T.sintese())
    doc.delete_paragraph(P("Os resultados respondem à pergunta de pesquisa de maneira condicionada."))

    # ------------------------------------------------------------- 4.6 observabilidade
    head_45 = P("4.5. Síntese da bateria")
    ult_45 = P("A separação entre os estados inicial, sem resposta e com resposta")
    doc.replace_paragraph(
        ult_45,
        "A separação entre os estados inicial, sem resposta e com resposta foi essencial: se o lote corrompido fosse "
        "sanitizado antes da medição, a degradação desapareceria do relatório; se apenas a disponibilidade fosse "
        "analisada, o custo de abandonar a personalização não seria percebido. Sinal, resposta e métrica precisam "
        "representar a mesma dimensão do dano.")
    h46 = doc.insert_paragraph_after(ult_45, "4.6. Evidência nos sinais exportados", template=head_45)
    anterior = h46
    for texto in T.observabilidade():
        anterior = doc.insert_paragraph_after(anterior, texto, template=ult_45)
    head_lim = P("4.6. Ameaças à validade e limitações")
    doc.replace(head_lim, "4.6.", "4.7.")

    # ------------------------------------------------------------- 4.7 limitações
    doc.replace_paragraph(
        P("As conclusões são limitadas a um snapshot do Goodbooks-10k"),
        "As conclusões limitam-se à versão atual do Goodbooks-10k, a "
        f"{T.sementes} sementes com {br_int(T.usuarios)} usuários, à intensidade de 30% (com curvas de poder para os "
        "detectores) e a um único item retido por usuário. Os IC por *bootstrap* tratam as unidades usuário-semente "
        "como independentes, e as 18 comparações não foram corrigidas para multiplicidade. O arquivo ratings.csv não "
        "fornece *timestamps*, mas está em ordem cronológica, o que permitiu o *leave-last-out*; como o treino inclui "
        "avaliações de outros usuários posteriores ao item retido, a divisão não equivale a uma divisão temporal "
        "global.")
    doc.replace_paragraph(
        P("Os ataques são sintéticos e conhecidos pelo detector."),
        "As perturbações são sintéticas. O detector de volume foi eficaz contra perfis que avaliam um alvo e cinco "
        "itens populares em um único lote, mas adversários que distribuam os perfis no tempo ou imitem históricos "
        "legítimos podem não produzir explosões de volume; o RDMA, que dispensa essa hipótese, não detectou os "
        "perfis. O limiar do PSI foi calibrado em 13 atualizações legítimas, e a FPR estimada em outras 13 tem baixa "
        "precisão. Quarentena e *rollback* restauram o estado inicial por construção, pois substituem o lote pelo "
        "*snapshot* íntegro; em produção, um *rollback* seletivo poderia descartar interações válidas.")
    doc.replace_paragraph(
        P("A bateria executou detecção e resposta dentro do orquestrador experimental."),
        "Na bateria, detecção e resposta foram executadas pelo orquestrador; Prometheus e Grafana registraram os "
        "eventos (Subseção 4.6), mas não acionaram a remediação. *Logging* centralizado, *tracing* distribuído e o "
        "custo computacional da instrumentação não foram avaliados.")
    doc.replace_paragraph(
        P("As latências dependem do hardware, da carga e da ordem de execução"),
        "As latências foram medidas com quatro sementes executadas em paralelo na mesma máquina, o que acrescenta "
        "variação entre execuções; por isso, comparam-se condições da mesma semente, e não valores absolutos. O SLO "
        "foi derivado da própria linha de base de cada modelo, e o item-item usa o cosseno sobre notas brutas, e não "
        "o cosseno ajustado.")

    # ------------------------------------------------------------- 5
    doc.replace_paragraph(
        P("Este trabalho desenvolveu um protótipo integrado"),
        "Este trabalho desenvolveu um protótipo de recomendação de livros com três estratégias de *ranking*, "
        "instrumentação de métricas e um laboratório de falhas. O protocolo "
        f"pareado executou 36 condições experimentais em {T.sementes} sementes, sem alterar o banco principal, e "
        "reuniu indicadores de relevância, cobertura, integridade, latência e disponibilidade.")
    R_ = R
    q0 = R_.media("popularity", "data_corruption", "sem resposta", "indice_qualidade_uniao", 3, False)
    d0 = R_.media("item_item", "dependency_outage", "sem resposta", "disponibilidade_pct", 1, False)
    d1 = R_.media("item_item", "dependency_outage", "com resposta", "disponibilidade_pct", 1, False)
    s0 = R_.pct("cf|slo0", R_.valor("item_item", "latency_degradation", "sem resposta", "fracao_acima_slo_media"), 1)
    s1 = R_.pct("cf|slo1", R_.valor("item_item", "latency_degradation", "com resposta", "fracao_acima_slo_media"), 1)
    doc.replace_paragraph(
        P("Os resultados mostraram benefícios diferentes para cada resposta."),
        "Os resultados mostraram danos e custos diferentes para cada resposta. Sem resposta, a corrupção levou o "
        f"índice de qualidade a {q0}, e o deslocamento abrupto reduziu o NDCG@10 dos modelos personalizados; "
        "quarentena e *rollback* restauraram o estado inicial, como esperado por construção. Na latência, o *circuit "
        f"breaker* reduziu a fração de requisições do item-item acima do SLO de {s0} para {s1}; na indisponibilidade, "
        f"o *fallback* elevou a disponibilidade de {d0}% para {d1}% por modelo. Ambos trocaram personalização por "
        "continuidade. Em *push* e *nuke*, as métricas do alvo mostraram o efeito que o NDCG não capturava, e a "
        "quarentena o reverteu.")
    doc.replace_paragraph(
        P("Conclui-se que a observabilidade não substitui a qualidade do algoritmo"),
        "Conclui-se que a observabilidade não substitui a qualidade do algoritmo nem impede, isoladamente, ataques e "
        "falhas. Neste estudo, os resultados demonstram a eficácia das respostas condicionadas a um sinal disponível; "
        "dois dos três detectores avaliados produziram esse sinal com limiares calibrados em dados legítimos, mas "
        "atribuir o ganho ao monitoramento em produção exige, adicionalmente, validar os detectores em tráfego real e "
        "contra adversários adaptativos.")
    doc.replace_paragraph(
        P("Como trabalhos futuros, propõe-se repetir a bateria"),
        "Como trabalhos futuros, propõe-se avaliar o cosseno ajustado e um *fallback* que preserve personalização; "
        "testar os detectores contra ataques distribuídos no tempo; acionar a remediação a partir dos alertas do "
        "Prometheus; e concluir *logging* estruturado, *tracing* distribuído e a medição do custo da instrumentação.")

    # ------------------------------------------------------------- referências
    refs = json.loads((ROOT / "revisao/scripts/referencias.json").read_text(encoding="utf-8"))
    for trecho in ("FURUYA, M. T. G.", "XAVIER, M. R. R."):
        doc.delete_paragraph(P(trecho))
    doc.replace_paragraph(P("ZAJĄC, Z. Goodbooks-10k"), refs["ZAJĄC"])
    for chave, (antes, texto) in refs["novas"].items():
        ancora = P(antes)
        doc.insert_paragraph_after(ancora, texto, template=ancora)

    # ------------------------------------------------------------- itálico
    fim = P("REFERÊNCIAS")
    corpo = []
    for par in doc.paragraphs():
        if par is fim:
            break
        corpo.append(par)
    titulo = P("MONITORAMENTO DA QUALIDADE DOS DADOS E OBSERVABILIDADE")
    corpo = [x for x in corpo if x is not titulo and not doc.text_of(x).startswith("ABSTRACT")
             and not doc.text_of(x).startswith("Keywords") and not doc.text_of(x).startswith("Data quality monitoring")]
    n_it = doc.italicize_all(termos_italico(), scope=corpo)

    doc.save()

    # ------------------------------------------------------------- respostas
    resp = json.loads((ROOT / "revisao/scripts/respostas.json").read_text(encoding="utf-8"))
    pares = []
    for cid, texto in sorted(resp.items(), key=lambda kv: int(kv[0])):
        texto = texto.format(sementes=T.sementes, usuarios=br_int(T.usuarios), italicos=n_it, preenchimento=T.preenchimento())
        novo = responder(op.trabalho, int(cid), texto)
        pares.append((int(cid), novo))
        respostas[int(cid)] = texto
    doc2 = TrackedDocument(op.trabalho, AUTOR, op.data)
    ancorar_respostas(doc2, pares)
    doc2.save()

    # ------------------------------------------------------------- empacotar
    op.saida.unlink(missing_ok=True)
    arquivos = sorted(x for x in op.trabalho.rglob("*") if x.is_file())
    ordem = [x for x in arquivos if x.name == "[Content_Types].xml"] + [x for x in arquivos if x.name != "[Content_Types].xml"]
    with zipfile.ZipFile(op.saida, "w", zipfile.ZIP_DEFLATED) as z:
        for x in ordem:
            z.write(x, x.relative_to(op.trabalho).as_posix())
    R.salvar_citados(op.resultados / "numeros_citados.json")
    (ROOT / "revisao/trabalho/respostas_geradas.json").write_text(json.dumps(respostas, ensure_ascii=False, indent=1),
                                                                   encoding="utf-8")
    print(f"{op.saida} gerado; {len(R.citados)} números citados; {n_it} termos em itálico; {len(pares)} respostas")


if __name__ == "__main__":
    main()
