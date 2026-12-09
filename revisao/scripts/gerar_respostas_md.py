"""Gera revisao/RESPOSTAS_AOS_COMENTARIOS.md a partir dos comentários do original e das respostas geradas.

Uso: python revisao/scripts/gerar_respostas_md.py
"""

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path

from lxml import etree

ROOT = Path(__file__).resolve().parents[2]
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
LOCAL = re.compile(
    r"(?:Subseç(?:ão|ões)|Seç(?:ão|ões)|Tabelas?|Equaç(?:ão|ões)|Quadros?|Figuras?)\s+\d+(?:\.\d+)*(?:\s*(?:e|a)\s*\d+(?:\.\d+)*)?"
    r"|\b(?:em|na|no)\s+(\d\.\d(?:\.\d)?)\b|\b(resumo|abstract|título|introdução|considerações finais|referências)\b",
    re.IGNORECASE,
)


def comentarios(docx: Path) -> dict[int, str]:
    with zipfile.ZipFile(docx) as z:
        raiz = etree.fromstring(z.read("word/comments.xml"))
    saida = {}
    for c in raiz.iter(W + "comment"):
        texto = " ".join("".join(t.text or "" for t in p.iter(W + "t")) for p in c.iter(W + "p")).strip()
        saida[int(c.get(W + "id"))] = texto
    return saida


def secoes_ancoradas(docx: Path) -> dict[int, str]:
    """Seção do original em que cada comentário está ancorado (último título antes do marcador)."""
    with zipfile.ZipFile(docx) as z:
        raiz = etree.fromstring(z.read("word/document.xml"))
    atual, saida = "Título e cabeçalho", {}
    titulo = re.compile(r"^(\d+(?:\.\d+)*)\.?\s+[A-ZÀ-Ý]")
    for p in raiz.iter(W + "p"):
        texto = "".join(t.text or "" for t in p.iter(W + "t")).strip()
        if titulo.match(texto) and len(texto) < 120:
            atual = "Seção " + titulo.match(texto).group(1)
        else:
            for nome in ("RESUMO", "ABSTRACT", "REFERÊNCIAS", "CONSIDERAÇÕES FINAIS"):
                if texto.upper().startswith(nome):
                    atual = nome.capitalize()
        for marca in p.iter(W + "commentRangeStart"):
            saida.setdefault(int(marca.get(W + "id")), atual)
    return saida


def onde(resposta: str) -> str:
    achados = []
    for m in LOCAL.finditer(resposta):
        trecho = m.group(0)
        if m.group(1):
            trecho = "Subseção " + m.group(1)
        trecho = trecho.strip()
        trecho = trecho[0].upper() + trecho[1:]
        if trecho.lower() not in (a.lower() for a in achados):
            achados.append(trecho)
    return "; ".join(achados) if achados else "no trecho comentado"


def celula(texto: str) -> str:
    return texto.replace("|", "\\|").replace("\n", " ")


def main() -> None:
    original = ROOT / "revisao/Artigo_revisado_Arthur.ORIGINAL.docx"
    originais = comentarios(original)
    ancora = secoes_ancoradas(original)
    respostas = {int(k): v for k, v in json.loads(
        (ROOT / "revisao/trabalho/respostas_geradas.json").read_text(encoding="utf-8")).items()}
    linhas = [
        "# Respostas aos comentários do Prof. Mário",
        "",
        "Cada resposta abaixo também está no `Artigo_corrigido.docx`, encadeada ao comentário correspondente. "
        "A numeração de seções do original difere da versão revisada a partir da Seção 4.6 (a antiga 4.6 é agora a 4.7). "
        "A coluna \"Onde\" é extraída das referências a seções, tabelas, quadros, equações e figuras citadas na resposta.",
        "",
        "| Id | Seção no original | Comentário (resumo) | O que foi feito | Onde |",
        "|---:|---|---|---|---|",
    ]
    for cid in sorted(originais):
        comentario = originais[cid]
        resumo = comentario if len(comentario) <= 160 else comentario[:157].rsplit(" ", 1)[0] + "…"
        resposta = respostas.get(cid, "SEM RESPOSTA")
        linhas.append(f"| {cid} | {ancora.get(cid, '—')} | {celula(resumo)} | {celula(resposta)} | "
                      f"{celula(onde(resposta))} |")
    faltando = sorted(set(originais) - set(respostas))
    linhas += ["", f"Comentários: {len(originais)}; respondidos: {len(originais) - len(faltando)}."]
    destino = ROOT / "revisao/RESPOSTAS_AOS_COMENTARIOS.md"
    destino.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    print(f"{destino} gerado; sem resposta: {faltando or 'nenhum'}")


if __name__ == "__main__":
    main()
