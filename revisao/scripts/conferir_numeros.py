"""Confere os números do artigo revisado contra o registro gerado por aplicar_revisao.py.

1. Todo número registrado em numeros_citados.json deve aparecer no texto limpo
   (alterações aceitas) do documento.
2. Todo número presente no texto limpo, do início da Seção 4 até as Referências,
   precisa estar no registro ou na lista de constantes do protocolo; o restante
   é listado para conferência manual.

Uso: python revisao/scripts/conferir_numeros.py LIMPO.docx revisao/resultados/numeros_citados.json
"""

from __future__ import annotations

import json
import re
import sys
import zipfile
from pathlib import Path

from lxml import etree

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
NUM = re.compile(r"[−-]?\d{1,3}(?:\.\d{3})+(?:,\d+)?%?|[−-]?\d+(?:,\d+)?%?")

# Parâmetros declarados do protocolo e numeração de seções, tabelas, figuras e equações.
CONSTANTES = {
    "0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "13", "14", "15", "20", "25", "30", "36",
    "18", "49", "50", "95", "99", "100", "1.000", "2.000", "10.000", "20%", "30%", "1%", "5%", "95%", "0,05", "0,98",
    "0,30", "40", "2017", "2019", "2020",
}


def paragrafos(docx: Path) -> list[str]:
    with zipfile.ZipFile(docx) as z:
        raiz = etree.fromstring(z.read("word/document.xml"))
    textos = []
    for p in raiz.iter(W + "p"):
        partes = [n.text or "" for n in p.iter(W + "t", M + "t")]
        textos.append("".join(partes))
    return textos


def main() -> None:
    docx, registro = Path(sys.argv[1]), Path(sys.argv[2])
    citados = json.loads(registro.read_text(encoding="utf-8"))
    ps = paragrafos(docx)
    texto = "\n".join(ps)

    ausentes = [c for c in citados if c["texto"] not in texto]
    print(f"{len(citados)} números registrados; {len(ausentes)} ausentes do texto limpo")
    for c in ausentes:
        print(f"  AUSENTE {c['chave']}: {c['texto']}")

    inicio = next(i for i, p in enumerate(ps) if re.match(r"^4\.?\s+RESULTADOS", p.strip().upper()))
    fim = next(i for i, p in enumerate(ps) if p.strip().upper().startswith("REFERÊNCIAS"))
    # Todo número contido num texto registrado (média ± DP, IC, intervalo de Wilson) conta como registrado.
    conhecidos = {n for c in citados for n in NUM.findall(c["texto"])} | CONSTANTES
    conhecidos |= {t.rstrip("%") for t in list(conhecidos)} | {t.lstrip("−") for t in list(conhecidos)}
    conhecidos |= {str(ano) for ano in range(1990, 2031)}  # anos de citações e fontes
    soltos: dict[str, list[str]] = {}
    for p in ps[inicio:fim]:
        for n in NUM.findall(p):
            base = n.rstrip("%")
            if not ({n, base, base.lstrip("−-")} & conhecidos):
                soltos.setdefault(n, []).append(p[:90])
    print(f"\n{len(soltos)} números da Seção 4 em diante sem registro (conferir à mão):")
    for n, onde in sorted(soltos.items()):
        print(f"  {n!r:>12}  em: {onde[0]!r}")
    sys.exit(1 if ausentes else 0)


if __name__ == "__main__":
    main()
