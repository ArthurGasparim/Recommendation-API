"""Figura 4 do artigo revisado (comentário 34).

Lê ``revisao/resultados/condicoes_agregadas.csv`` e desenha três painéis
(inicial, sem resposta, com resposta), com média entre sementes e barra de
erro de um desvio-padrão. Formatação em pt-BR: vírgula decimal, rótulos
acima das barras de erro, fonte dimensionada para a largura final de 16 cm.

Uso: python revisao/figuras/figura4.py [--saida revisao/figuras/figura4.png]
"""

from __future__ import annotations

import argparse
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
STATES = ["inicial", "sem resposta", "com resposta"]
LABELS = ["Inicial", "Sem\nresposta", "Com\nresposta"]
COLORS = ["#4d4d4d", "#bdbdbd", "#1f1f1f"]

# (modelo, cenário, coluna, título, casas decimais, fator, sufixo)
PANELS = [
    ("popularity", "data_corruption", "indice_qualidade_uniao", "Índice de qualidade\n(corrupção)", 3, 1, ""),
    ("item_item", "distribution_drift", "ndcg_at_10", "NDCG@10 do item-item\n(deslocamento abrupto)", 4, 1, ""),
    ("item_item", "dependency_outage", "disponibilidade_pct", "Disponibilidade (%)\n(indisponibilidade)", 1, 1, ""),
]


def br(value: float, decimals: int, suffix: str = "") -> str:
    text = f"{value:,.{decimals}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return text + suffix


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dados", type=Path, default=ROOT / "revisao/resultados/condicoes_agregadas.csv")
    parser.add_argument("--saida", type=Path, default=ROOT / "revisao/figuras/figura4.png")
    options = parser.parse_args()
    data = pd.read_csv(options.dados)

    plt.rcParams.update({"font.family": "DejaVu Serif", "font.size": 10, "axes.titlesize": 9.5})
    figure, axes = plt.subplots(1, len(PANELS), figsize=(16 / 2.54, 6.4 / 2.54 * 1.25), dpi=300)
    for axis, (model, scenario, column, title, decimals, factor, suffix) in zip(axes, PANELS):
        block = data[(data["modelo"] == model) & (data["cenario"] == scenario)].set_index("estado")
        means = [float(block.at[s, f"{column}_media"]) * factor for s in STATES]
        sds = [float(block.at[s, f"{column}_dp"]) * factor for s in STATES]
        bars = axis.bar(range(3), means, yerr=sds, color=COLORS, width=0.62, capsize=3,
                        error_kw={"elinewidth": 0.8, "ecolor": "#000000"})
        top = max(m + s for m, s in zip(means, sds)) or 1.0
        axis.set_ylim(0, top * 1.28)
        for bar, mean, sd in zip(bars, means, sds):
            axis.text(bar.get_x() + bar.get_width() / 2, mean + sd + top * 0.03, br(mean, decimals, suffix),
                      ha="center", va="bottom", fontsize=8.5)
        axis.set_xticks(range(3), LABELS, fontsize=7.5)
        axis.set_title(title)
        axis.yaxis.set_major_formatter(FuncFormatter(lambda v, _p, d=decimals: br(v, max(0, d - 1))))
        axis.spines[["top", "right"]].set_visible(False)
        axis.grid(axis="y", linewidth=0.4, alpha=0.5)
        axis.set_axisbelow(True)
    figure.tight_layout(w_pad=1.6)
    options.saida.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(options.saida, bbox_inches="tight")
    print(options.saida)


if __name__ == "__main__":
    main()
