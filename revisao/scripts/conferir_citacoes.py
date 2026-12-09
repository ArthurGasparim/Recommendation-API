"""Confere citações (autor, ano) do corpo contra a lista de referências do artigo revisado.

Uso: python revisao/scripts/conferir_citacoes.py LIMPO.docx
Lista citações sem referência e referências nunca citadas.
"""

from __future__ import annotations

import re
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from conferir_numeros import paragrafos  # noqa: E402


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return s.upper().strip()


ANO = r"(\d{4}[a-z]?|s\. ?d\.)"
# "(SOBRENOME; OUTRO, 2019)" ou "(Sobrenome et al., 2019; Outro, 2020)"
PAREN = re.compile(r"\(([^()]*?\d{4}[a-z]?)\)")
# "Sobrenome et al. (2019)", "Sobrenome e Outro (2019)", "Sobrenome, Outro e Mais (2019)"
NARRATIVA = re.compile(r"([A-ZÀ-Ý][\w’'À-ÿĄąĘęŁłŃńŚśŹźŻż-]+)(?: et al\.|(?:,? (?:e|and) [A-ZÀ-Ý][\w’'À-ÿĄąĘęŁłŃńŚśŹźŻż-]+)|(?:, [A-ZÀ-Ý][\w’'À-ÿĄąĘęŁłŃńŚśŹźŻż-]+)+ e [A-ZÀ-Ý][\w’'À-ÿĄąĘęŁłŃńŚśŹźŻż-]+)? \(" + ANO + r"\)")


def citacoes(corpo: list[str]) -> set[tuple[str, str]]:
    achadas = set()
    for p in corpo:
        for grupo in PAREN.findall(p):
            pendentes: list[str] = []  # autores de uma mesma obra no estilo ABNT (A; B; C, ano)
            for item in grupo.split(";"):
                m = re.match(r"\s*(.+?),\s*" + ANO + r"\s*$", item.strip())
                if m:
                    primeiro = (pendentes or [m.group(1)])[0]
                    primeiro = re.sub(r"\s+(et al\.|e .*|and .*)$", "", primeiro.strip())
                    achadas.add((norm(primeiro), m.group(2)))
                    pendentes = []
                else:
                    pendentes.append(item.strip())
        for sobrenome, ano in NARRATIVA.findall(p):
            achadas.add((norm(sobrenome), ano))
    return achadas


def referencias(lista: list[str]) -> set[tuple[str, str]]:
    refs = set()
    for r in lista:
        r = r.strip()
        if not r:
            continue
        m = re.match(r"([^,.]+)", r)
        anos = re.findall(r"\b(1[89]\d{2}|20\d{2})[a-z]?\b", r)
        if m and anos:
            refs.add((norm(m.group(1)), anos[-1] if "Acesso em" not in r else anos[0]))
    return refs


def main() -> None:
    ps = paragrafos(Path(sys.argv[1]))
    i_ref = next(i for i, p in enumerate(ps) if p.strip().upper().startswith("REFERÊNCIAS"))
    i_corpo = next(i for i, p in enumerate(ps) if re.match(r"^1\.?\s+INTRODU", p.strip().upper()))
    cit = citacoes(ps[i_corpo:i_ref])
    refs = referencias(ps[i_ref + 1:])
    sobrenomes_ref = {s for s, _ in refs}
    print(f"{len(cit)} citações distintas no corpo; {len(refs)} referências")
    sem_ref = sorted(c for c in cit if c not in refs)
    print("\nCitações sem referência com mesmo sobrenome e ano:")
    for s, a in sem_ref:
        dica = " (sobrenome existe na lista com outro ano)" if s in sobrenomes_ref else ""
        print(f"  {s} {a}{dica}")
    citados = {s for s, _ in cit}
    print("\nReferências cujo sobrenome nunca é citado:")
    for s, a in sorted(refs):
        if s not in citados:
            print(f"  {s} {a}")


if __name__ == "__main__":
    main()
