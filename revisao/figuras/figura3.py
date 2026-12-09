"""Figura 3 do artigo revisado: fluxo da comparação experimental pareada.

Os números (registros de treino, coorte, sementes) vêm de
``revisao/resultados/resumo.json``; a terminologia segue o comentário 3
("cenário" = perturbação; 36 condições experimentais).

Uso: python revisao/figuras/figura3.py [--saida revisao/figuras/figura3.png]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def br_int(value: float) -> str:
    return f"{int(round(value)):,}".replace(",", ".")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--resumo", type=Path, default=ROOT / "revisao/resultados/resumo.json")
    parser.add_argument("--saida", type=Path, default=ROOT / "revisao/figuras/figura3.png")
    options = parser.parse_args()
    summary = json.loads(options.resumo.read_text(encoding="utf-8"))
    seeds = len(summary["sementes"])
    users = summary["usuarios_por_semente"]
    training = summary["registros_treino_media"]

    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9.5})
    figure, axis = plt.subplots(figsize=(16 / 2.54, 5.0 / 2.54), dpi=300)
    axis.set_xlim(0, 100)
    axis.set_ylim(1, 35)
    axis.axis("off")

    boxes = [
        ("Snapshot íntegro\n" + f"{br_int(training)}\navaliações de treino", "#f2f2f2"),
        ("Estado inicial\n" + f"coorte de {br_int(users)}\nusuários; último\nitem retido", "#e6e6e6"),
        ("Cenário\nintensidade 30%\nsem resposta", "#d9d9d9"),
        ("Sinal + resposta\nmesmo treino\ne mesma coorte", "#cccccc"),
    ]
    width, height, gap, y = 20.6, 17, 4.6, 16
    for index, (text, colour) in enumerate(boxes):
        x = 1.5 + index * (width + gap)
        axis.add_patch(FancyBboxPatch((x, y), width, height, boxstyle="round,pad=0.4,rounding_size=1.2",
                                      linewidth=1.1, edgecolor="#000000", facecolor=colour))
        title, rest = text.split("\n", 1)
        axis.text(x + width / 2, y + height * 0.78, title, ha="center", va="center", fontsize=8.2, weight="bold")
        axis.text(x + width / 2, y + height * 0.38, rest, ha="center", va="center", fontsize=7.2, linespacing=1.2)
        if index < len(boxes) - 1:
            axis.add_patch(FancyArrowPatch((x + width + 0.5, y + height / 2), (x + width + gap - 0.5, y + height / 2),
                                           arrowstyle="-|>", mutation_scale=11, linewidth=1.3, color="#333333"))
    axis.text(1, 9.5, f"3 modelos × 6 cenários × 2 condições = 36 condições experimentais | Top-10 | {seeds} sementes",
              fontsize=7.6, weight="bold")
    axis.text(1, 3.6, "Em cada semente, as medições usam a mesma coorte, o mesmo treino e o mesmo item retido;\n"
              "as alterações ocorrem em cópias e o banco principal não é modificado.", fontsize=6.9, color="#333333",
              linespacing=1.3)
    figure.tight_layout(pad=0.2)
    options.saida.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(options.saida, bbox_inches="tight")
    print(options.saida)


if __name__ == "__main__":
    main()
