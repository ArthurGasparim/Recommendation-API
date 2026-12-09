"""Edição de document.xml com controle de alterações (w:ins / w:del / w:rPrChange).

Uso:
    doc = TrackedDocument("revisao/trabalho/unpacked", author="Arthur Guarizi Gasparim")
    p = doc.paragraph("Utilizou-se a base pública")
    doc.replace(p, "texto antigo", "texto *novo* em itálico")
    doc.insert_after(p, "trecho âncora", " acréscimo")
    new_p = doc.insert_paragraph_after(p, "Novo parágrafo.")
    doc.delete_paragraph(p)
    doc.italicize_all(["fallback", "rollback"])
    doc.save()

Marcação do texto novo: *itálico*, **negrito**, ^sobrescrito^, ~subscrito~.
Os marcadores de comentário existentes são preservados no lugar.
"""

from __future__ import annotations

import copy
import re
from datetime import datetime, timezone
from pathlib import Path

from lxml import etree

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
M = "http://schemas.openxmlformats.org/officeDocument/2006/math"
XML_NS = "http://www.w3.org/XML/1998/namespace"
NS = {"w": W, "m": M}


def q(tag: str) -> str:
    prefix, local = tag.split(":")
    return f"{{{NS[prefix]}}}{local}"


RPR_ORDER = [
    "rStyle", "rFonts", "b", "bCs", "i", "iCs", "caps", "smallCaps", "strike", "dstrike", "outline",
    "shadow", "emboss", "imprint", "noProof", "snapToGrid", "vanish", "webHidden", "color", "spacing",
    "w", "kern", "position", "sz", "szCs", "highlight", "u", "effect", "bdr", "shd", "fitText",
    "vertAlign", "rtl", "cs", "em", "lang", "eastAsianLayout", "specVanish", "oMath",
]


def parse_markup(text: str) -> list[tuple[str, dict]]:
    """Divide o texto em segmentos com formatação simples."""

    pattern = re.compile(r"(\*\*.+?\*\*|\*.+?\*|\^.+?\^|~.+?~)")
    segments = []
    for part in pattern.split(text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**"):
            segments.append((part[2:-2], {"b": True}))
        elif part.startswith("*") and part.endswith("*") and len(part) > 1:
            segments.append((part[1:-1], {"i": True}))
        elif part.startswith("^") and part.endswith("^"):
            segments.append((part[1:-1], {"vertAlign": "superscript"}))
        elif part.startswith("~") and part.endswith("~"):
            segments.append((part[1:-1], {"vertAlign": "subscript"}))
        else:
            segments.append((part, {}))
    return segments


def set_rpr_flag(rpr: etree._Element, name: str, value=True) -> None:
    for existing in rpr.findall(q(f"w:{name}")):
        rpr.remove(existing)
    element = etree.Element(q(f"w:{name}"))
    if name == "vertAlign":
        element.set(q("w:val"), value)
    elif value is False:
        element.set(q("w:val"), "0")
    position = RPR_ORDER.index(name)
    insert_at = 0
    for index, child in enumerate(rpr):
        local = etree.QName(child).localname
        if local in RPR_ORDER and RPR_ORDER.index(local) < position:
            insert_at = index + 1
    rpr.insert(insert_at, element)
    if name in {"i", "b"}:
        set_rpr_flag_cs(rpr, name + "Cs", value)


def set_rpr_flag_cs(rpr, name, value):
    for existing in rpr.findall(q(f"w:{name}")):
        rpr.remove(existing)
    element = etree.Element(q(f"w:{name}"))
    if value is False:
        element.set(q("w:val"), "0")
    position = RPR_ORDER.index(name)
    insert_at = 0
    for index, child in enumerate(rpr):
        local = etree.QName(child).localname
        if local in RPR_ORDER and RPR_ORDER.index(local) < position:
            insert_at = index + 1
    rpr.insert(insert_at, element)


class TrackedDocument:
    def __init__(self, unpacked: str | Path, author: str, date: str | None = None):
        self.root_dir = Path(unpacked)
        self.path = self.root_dir / "word" / "document.xml"
        parser = etree.XMLParser(remove_blank_text=False, huge_tree=True)
        self.tree = etree.parse(str(self.path), parser)
        self.body = self.tree.getroot().find(q("w:body"))
        self.author = author
        self.date = date or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ids = [int(v) for v in self.tree.getroot().xpath("//@w:id", namespaces=NS) if str(v).lstrip("-").isdigit()]
        self._next_id = max(ids + [0]) + 1000
        self._normalize_runs()

    def _normalize_runs(self) -> None:
        """Um único w:t por run (remove lastRenderedPageBreak, que é só cache de paginação)."""
        for marker in list(self.body.iter(q("w:lastRenderedPageBreak"))):
            marker.getparent().remove(marker)
        for run in list(self.body.iter(q("w:r"))):
            content = [c for c in run if etree.QName(c).localname != "rPr"]
            if len(content) <= 1 or not any(etree.QName(c).localname == "t" for c in content):
                continue
            rpr = run.find(q("w:rPr"))
            previous = run
            for child in content[1:]:
                new_run = etree.Element(q("w:r"))
                if rpr is not None:
                    new_run.append(copy.deepcopy(rpr))
                new_run.append(child)
                previous.addnext(new_run)
                previous = new_run

    # --- utilidades ------------------------------------------------------
    def _id(self) -> str:
        self._next_id += 1
        return str(self._next_id)

    def _mark(self, tag: str) -> etree._Element:
        element = etree.Element(q(tag))
        element.set(q("w:id"), self._id())
        element.set(q("w:author"), self.author)
        element.set(q("w:date"), self.date)
        return element

    @staticmethod
    def text_of(p: etree._Element) -> str:
        """Texto visível atual (ignora texto já excluído)."""
        parts = []
        for t in p.iter(q("w:t")):
            if any(etree.QName(a).localname == "del" for a in t.iterancestors()):
                continue
            parts.append(t.text or "")
        return "".join(parts)

    def paragraphs(self):
        return list(self.body.iter(q("w:p")))

    def paragraph(self, snippet: str, nth: int = 0) -> etree._Element:
        found = [p for p in self.paragraphs() if snippet in self.text_of(p)]
        if len(found) <= nth:
            raise KeyError(f"parágrafo não encontrado: {snippet!r}")
        if nth == 0 and len(found) > 1:
            raise KeyError(f"parágrafo ambíguo ({len(found)}): {snippet!r}")
        return found[nth]

    def tables(self):
        return list(self.body.iter(q("w:tbl")))

    def _live_runs(self, p: etree._Element) -> list[etree._Element]:
        runs = []
        for r in p.iter(q("w:r")):
            if r.find(q("w:t")) is None:
                continue
            if any(etree.QName(a).localname in {"del", "ins"} and a is not p for a in r.iterancestors() if a is not p and a in list(p.iter())):
                if any(etree.QName(a).localname == "del" for a in r.iterancestors()):
                    continue
            if any(etree.QName(a).localname == "del" for a in r.iterancestors()):
                continue
            runs.append(r)
        return runs

    def _split_run(self, run: etree._Element, offset: int) -> etree._Element:
        """Divide o run em offset; devolve o segundo run (inserido após o original)."""
        t = run.find(q("w:t"))
        text = t.text or ""
        if offset <= 0 or offset >= len(text):
            raise ValueError("offset fora do run")
        second = copy.deepcopy(run)
        t.text = text[:offset]
        t.set(f"{{{XML_NS}}}space", "preserve")
        t2 = second.find(q("w:t"))
        t2.text = text[offset:]
        t2.set(f"{{{XML_NS}}}space", "preserve")
        run.addnext(second)
        return second

    def _isolate(self, p: etree._Element, old: str, occurrence: int = 0) -> list[etree._Element]:
        """Garante que ``old`` corresponda a runs inteiros e os devolve."""
        runs = self._live_runs(p)
        full = "".join(r.find(q("w:t")).text or "" for r in runs)
        starts = [m.start() for m in re.finditer(re.escape(old), full)]
        if not starts:
            raise KeyError(f"trecho não encontrado: {old!r} em {full[:80]!r}")
        if occurrence == 0 and len(starts) > 1:
            raise KeyError(f"trecho ambíguo ({len(starts)}x): {old!r}")
        start = starts[occurrence]
        end = start + len(old)
        position = 0
        for run in runs:
            text = run.find(q("w:t")).text or ""
            run_start, run_end = position, position + len(text)
            if run_start < start < run_end:
                self._split_run(run, start - run_start)
                return self._isolate(p, old, occurrence)
            if run_start < end < run_end:
                self._split_run(run, end - run_start)
                return self._isolate(p, old, occurrence)
            position = run_end
        selected, position = [], 0
        for run in runs:
            text = run.find(q("w:t")).text or ""
            if position >= start and position + len(text) <= end and text:
                selected.append(run)
            position += len(text)
        return selected

    def _make_runs(self, markup: str, template_rpr: etree._Element | None) -> list[etree._Element]:
        runs = []
        for text, fmt in parse_markup(markup):
            run = etree.Element(q("w:r"))
            rpr = copy.deepcopy(template_rpr) if template_rpr is not None else etree.Element(q("w:rPr"))
            for drop in ("highlight", "rPrChange"):
                for element in rpr.findall(q(f"w:{drop}")):
                    rpr.remove(element)
            for key, value in fmt.items():
                set_rpr_flag(rpr, key, value)
            if len(rpr):
                run.append(rpr)
            t = etree.SubElement(run, q("w:t"))
            t.text = text
            t.set(f"{{{XML_NS}}}space", "preserve")
            runs.append(run)
        return runs

    def _wrap_del(self, run: etree._Element) -> etree._Element:
        wrapper = self._mark("w:del")
        run.addprevious(wrapper)
        wrapper.append(run)
        for t in run.findall(q("w:t")):
            t.tag = q("w:delText")
        return wrapper

    # --- operações -------------------------------------------------------
    def replace(self, p, old: str, new: str, occurrence: int = 0) -> None:
        runs = self._isolate(p, old, occurrence)
        template = runs[0].find(q("w:rPr"))
        last = None
        for run in runs:
            last = self._wrap_del(run)
        if new:
            ins = self._mark("w:ins")
            for run in self._make_runs(new, template):
                ins.append(run)
            last.addnext(ins)

    def insert_after(self, p, anchor: str, new: str, occurrence: int = 0) -> None:
        runs = self._isolate(p, anchor, occurrence)
        template = runs[-1].find(q("w:rPr"))
        ins = self._mark("w:ins")
        for run in self._make_runs(new, template):
            ins.append(run)
        target = runs[-1]
        while target.getparent() is not p and target.getparent().tag != q("w:p"):
            target = target.getparent()
        target.addnext(ins)

    def insert_before(self, p, anchor: str, new: str, occurrence: int = 0) -> None:
        runs = self._isolate(p, anchor, occurrence)
        template = runs[0].find(q("w:rPr"))
        ins = self._mark("w:ins")
        for run in self._make_runs(new, template):
            ins.append(run)
        runs[0].addprevious(ins)

    def replace_paragraph(self, p, new: str) -> None:
        runs = self._live_runs(p)
        # formatação do trecho mais longo (evita herdar o negrito de um rótulo inicial)
        longest = max(runs, key=lambda r: len(r.find(q("w:t")).text or "")) if runs else None
        template = longest.find(q("w:rPr")) if longest is not None else None
        last = None
        for run in runs:
            last = self._wrap_del(run)
        ins = self._mark("w:ins")
        for run in self._make_runs(new, template):
            ins.append(run)
        if last is not None:
            last.addnext(ins)
        else:
            p.append(ins)

    def _template_rpr(self, p):
        runs = self._live_runs(p)
        return runs[0].find(q("w:rPr")) if runs else None

    def insert_paragraph_after(self, anchor, markup: str, template=None, style: str | None = None):
        template = template if template is not None else anchor
        new_p = etree.Element(q("w:p"))
        ppr = template.find(q("w:pPr"))
        ppr = copy.deepcopy(ppr) if ppr is not None else etree.Element(q("w:pPr"))
        for element in ppr.findall(q("w:sectPr")):
            ppr.remove(element)
        if style:
            for element in ppr.findall(q("w:pStyle")):
                ppr.remove(element)
            pstyle = etree.Element(q("w:pStyle"))
            pstyle.set(q("w:val"), style)
            ppr.insert(0, pstyle)
        mark_rpr = ppr.find(q("w:rPr"))
        if mark_rpr is None:
            mark_rpr = etree.SubElement(ppr, q("w:rPr"))
        for element in mark_rpr.findall(q("w:ins")) + mark_rpr.findall(q("w:del")):
            mark_rpr.remove(element)
        mark_rpr.insert(0, self._mark("w:ins"))
        new_p.append(ppr)
        ins = self._mark("w:ins")
        for run in self._make_runs(markup, self._template_rpr(template)):
            ins.append(run)
        new_p.append(ins)
        anchor.addnext(new_p)
        return new_p

    def delete_paragraph(self, p) -> None:
        for run in self._live_runs(p):
            self._wrap_del(run)
        for drawing_run in [r for r in p.iter(q("w:r")) if r.find(q("w:drawing")) is not None]:
            if not any(etree.QName(a).localname == "del" for a in drawing_run.iterancestors()):
                wrapper = self._mark("w:del")
                drawing_run.addprevious(wrapper)
                wrapper.append(drawing_run)
        ppr = p.find(q("w:pPr"))
        if ppr is None:
            ppr = etree.Element(q("w:pPr"))
            p.insert(0, ppr)
        mark_rpr = ppr.find(q("w:rPr"))
        if mark_rpr is None:
            mark_rpr = etree.SubElement(ppr, q("w:rPr"))
        mark_rpr.insert(0, self._mark("w:del"))

    def italicize(self, p, term: str, occurrence: int = 0) -> None:
        for run in self._isolate(p, term, occurrence):
            rpr = run.find(q("w:rPr"))
            if rpr is None:
                rpr = etree.Element(q("w:rPr"))
                run.insert(0, rpr)
            if rpr.find(q("w:i")) is not None and rpr.find(q("w:i")).get(q("w:val")) not in ("0", "false"):
                continue
            old = copy.deepcopy(rpr)
            for element in old.findall(q("w:rPrChange")):
                old.remove(element)
            set_rpr_flag(rpr, "i", True)
            change = self._mark("w:rPrChange")
            change.append(old)
            rpr.append(change)

    def italicize_all(self, terms: list[str], scope=None) -> int:
        """Põe em itálico todas as ocorrências (palavra inteira) dos termos."""
        count = 0
        paragraphs = scope if scope is not None else self.paragraphs()
        for p in paragraphs:
            for term in sorted(terms, key=len, reverse=True):
                while True:
                    text = "".join(r.find(q("w:t")).text or "" for r in self._live_runs(p) if not self._is_italic(r))
                    full_runs = self._live_runs(p)
                    full = "".join(r.find(q("w:t")).text or "" for r in full_runs)
                    match = None
                    for m in re.finditer(r"(?<![\w-])" + re.escape(term) + r"(?![\w-])", full, flags=re.IGNORECASE):
                        if not self._range_italic(full_runs, m.start(), m.end()):
                            match = m
                            break
                    if match is None:
                        break
                    occurrence = [x.start() for x in re.finditer(re.escape(match.group(0)), full)].index(match.start())
                    runs = self._isolate_at(p, match.start(), match.end())
                    for run in runs:
                        self._italic_run(run)
                    count += 1
        return count

    def _is_italic(self, run) -> bool:
        rpr = run.find(q("w:rPr"))
        if rpr is None:
            return False
        i = rpr.find(q("w:i"))
        return i is not None and i.get(q("w:val")) not in ("0", "false")

    def _range_italic(self, runs, start, end) -> bool:
        position = 0
        for run in runs:
            text = run.find(q("w:t")).text or ""
            if position < end and position + len(text) > start and not self._is_italic(run):
                return False
            position += len(text)
        return True

    def _isolate_at(self, p, start, end):
        runs = self._live_runs(p)
        position = 0
        for run in runs:
            text = run.find(q("w:t")).text or ""
            run_start, run_end = position, position + len(text)
            if run_start < start < run_end:
                self._split_run(run, start - run_start)
                return self._isolate_at(p, start, end)
            if run_start < end < run_end:
                self._split_run(run, end - run_start)
                return self._isolate_at(p, start, end)
            position = run_end
        selected, position = [], 0
        for run in runs:
            text = run.find(q("w:t")).text or ""
            if position >= start and position + len(text) <= end and text:
                selected.append(run)
            position += len(text)
        return selected

    def _italic_run(self, run) -> None:
        rpr = run.find(q("w:rPr"))
        if rpr is None:
            rpr = etree.Element(q("w:rPr"))
            run.insert(0, rpr)
        inside_ins = any(etree.QName(a).localname == "ins" for a in run.iterancestors())
        if inside_ins:
            set_rpr_flag(rpr, "i", True)
            return
        old = copy.deepcopy(rpr)
        for element in old.findall(q("w:rPrChange")):
            old.remove(element)
        set_rpr_flag(rpr, "i", True)
        for element in rpr.findall(q("w:rPrChange")):
            rpr.remove(element)
        change = self._mark("w:rPrChange")
        change.append(old)
        rpr.append(change)

    # --- tabelas ---------------------------------------------------------
    def delete_table(self, tbl) -> None:
        for tr in tbl.findall(q("w:tr")):
            trpr = tr.find(q("w:trPr"))
            if trpr is None:
                trpr = etree.Element(q("w:trPr"))
                tr.insert(1 if tr.find(q("w:tblPrEx")) is not None else 0, trpr)
            trpr.append(self._mark("w:del"))
            for p in tr.iter(q("w:p")):
                for run in self._live_runs(p):
                    self._wrap_del(run)
                for drawing_run in [r for r in p.iter(q("w:r")) if r.find(q("w:drawing")) is not None]:
                    if not any(etree.QName(a).localname == "del" for a in drawing_run.iterancestors()):
                        wrapper = self._mark("w:del")
                        drawing_run.addprevious(wrapper)
                        wrapper.append(drawing_run)

    def new_table_after(self, anchor, template_tbl, rows: list[list[str]], widths_twips: list[int] | None = None,
                        header_rows: int = 1, track: bool = True):
        """Cria tabela no estilo de ``template_tbl`` (1ª linha = cabeçalho, 2ª = corpo)."""
        template_rows = template_tbl.findall(q("w:tr"))
        header_tpl, body_tpl = template_rows[0], template_rows[min(1, len(template_rows) - 1)]
        tbl = etree.Element(q("w:tbl"))
        tblpr = copy.deepcopy(template_tbl.find(q("w:tblPr")))
        tbl.append(tblpr)
        columns = len(rows[0])
        if widths_twips is None:
            total = sum(int(g.get(q("w:w"))) for g in template_tbl.find(q("w:tblGrid")).findall(q("w:gridCol")))
            widths_twips = [total // columns] * columns
        grid = etree.SubElement(tbl, q("w:tblGrid"))
        for width in widths_twips:
            col = etree.SubElement(grid, q("w:gridCol"))
            col.set(q("w:w"), str(width))
        for index, values in enumerate(rows):
            source = header_tpl if index < header_rows else body_tpl
            tr = etree.SubElement(tbl, q("w:tr"))
            src_trpr = source.find(q("w:trPr"))
            trpr = copy.deepcopy(src_trpr) if src_trpr is not None else etree.Element(q("w:trPr"))
            for element in trpr.findall(q("w:ins")) + trpr.findall(q("w:del")):
                trpr.remove(element)
            if track:
                trpr.append(self._mark("w:ins"))
            tr.append(trpr)
            src_cells = source.findall(q("w:tc"))
            for column, value in enumerate(values):
                src_tc = src_cells[min(column, len(src_cells) - 1)]
                tc = etree.SubElement(tr, q("w:tc"))
                tcpr = copy.deepcopy(src_tc.find(q("w:tcPr")))
                if tcpr is None:
                    tcpr = etree.Element(q("w:tcPr"))
                for element in tcpr.findall(q("w:tcW")) + tcpr.findall(q("w:gridSpan")):
                    tcpr.remove(element)
                tcw = etree.Element(q("w:tcW"))
                tcw.set(q("w:w"), str(widths_twips[column]))
                tcw.set(q("w:type"), "dxa")
                tcpr.insert(0, tcw)
                tc.append(tcpr)
                src_p = src_tc.find(q("w:p"))
                for line in str(value).split("\n"):
                    p = etree.SubElement(tc, q("w:p"))
                    ppr = copy.deepcopy(src_p.find(q("w:pPr"))) if src_p.find(q("w:pPr")) is not None else etree.Element(q("w:pPr"))
                    mark_rpr = ppr.find(q("w:rPr"))
                    if track:
                        if mark_rpr is None:
                            mark_rpr = etree.SubElement(ppr, q("w:rPr"))
                        mark_rpr.insert(0, self._mark("w:ins"))
                    p.append(ppr)
                    src_runs = [r for r in src_p.iter(q("w:r")) if r.find(q("w:t")) is not None]
                    template_rpr = src_runs[0].find(q("w:rPr")) if src_runs else None
                    container = self._mark("w:ins") if track else p
                    for run in self._make_runs(line, template_rpr):
                        container.append(run)
                    if track:
                        p.append(container)
        anchor.addnext(tbl)
        return tbl

    # --- equações --------------------------------------------------------
    def insert_equation_paragraph_after(self, anchor, omml: str, number: str, template=None, track: bool = True):
        """Parágrafo com equação OMML centralizada e número à direita (tabulação)."""
        template = template if template is not None else anchor
        p = etree.Element(q("w:p"))
        ppr = etree.SubElement(p, q("w:pPr"))
        tabs = etree.SubElement(ppr, q("w:tabs"))
        for value, position in (("center", "4536"), ("right", "9072")):
            tab = etree.SubElement(tabs, q("w:tab"))
            tab.set(q("w:val"), value)
            tab.set(q("w:pos"), position)
        spacing = etree.SubElement(ppr, q("w:spacing"))
        spacing.set(q("w:before"), "120")
        spacing.set(q("w:after"), "120")
        spacing.set(q("w:line"), "240")
        spacing.set(q("w:lineRule"), "auto")
        indent = etree.SubElement(ppr, q("w:ind"))
        indent.set(q("w:firstLine"), "0")
        mark_rpr = etree.SubElement(ppr, q("w:rPr"))
        if track:
            mark_rpr.insert(0, self._mark("w:ins"))
        container = self._mark("w:ins") if track else p
        tab_run = etree.SubElement(container, q("w:r"))
        etree.SubElement(tab_run, q("w:tab"))
        math = etree.fromstring(f'<m:oMath xmlns:m="{M}" xmlns:w="{W}">{omml}</m:oMath>')
        if track:
            p.append(container)
        p.append(math)
        tail = self._mark("w:ins") if track else p
        r2 = etree.SubElement(tail, q("w:r"))
        etree.SubElement(r2, q("w:tab"))
        t = etree.SubElement(r2, q("w:t"))
        t.text = f"({number})"
        if track:
            p.append(tail)
        anchor.addnext(p)
        return p

    def save(self) -> None:
        self.tree.write(str(self.path), xml_declaration=True, encoding="UTF-8", standalone=True)


# --- construtores de OMML ------------------------------------------------

def mr(text: str, italic: bool | None = None) -> str:
    """Run matemático. Letras isoladas ficam em itálico por padrão no Word."""
    if italic is None:
        italic = not (len(text) > 1 and text.isalpha())
    props = '<m:rPr><m:sty m:val="p"/></m:rPr>' if italic is False else ""
    escaped = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f'<m:r>{props}<w:rPr><w:rFonts w:ascii="Cambria Math" w:hAnsi="Cambria Math"/></w:rPr><m:t xml:space="preserve">{escaped}</m:t></m:r>'


def mfrac(num: str, den: str) -> str:
    return f"<m:f><m:num>{num}</m:num><m:den>{den}</m:den></m:f>"


def msub(base: str, sub: str) -> str:
    return f"<m:sSub><m:e>{base}</m:e><m:sub>{sub}</m:sub></m:sSub>"


def msup(base: str, sup: str) -> str:
    return f"<m:sSup><m:e>{base}</m:e><m:sup>{sup}</m:sup></m:sSup>"


def msubsup(base: str, sub: str, sup: str) -> str:
    return f"<m:sSubSup><m:e>{base}</m:e><m:sub>{sub}</m:sub><m:sup>{sup}</m:sup></m:sSubSup>"


def mnary(op: str, sub: str, sup: str, body: str) -> str:
    sup_xml = f"<m:sup>{sup}</m:sup>" if sup else "<m:sup/>"
    hide = '<m:supHide m:val="1"/>' if not sup else ""
    return (f'<m:nary><m:naryPr><m:chr m:val="{op}"/><m:limLoc m:val="undOvr"/>{hide}</m:naryPr>'
            f"<m:sub>{sub}</m:sub>{sup_xml}<m:e>{body}</m:e></m:nary>")


def mdelim(body: str, left: str = "(", right: str = ")") -> str:
    if (left, right) == ("(", ")"):
        return f"<m:d><m:e>{body}</m:e></m:d>"
    return f'<m:d><m:dPr><m:begChr m:val="{left}"/><m:endChr m:val="{right}"/></m:dPr><m:e>{body}</m:e></m:d>'


def mfunc(name: str, arg: str) -> str:
    return f"<m:func><m:fName>{mr(name, italic=False)}</m:fName><m:e>{arg}</m:e></m:func>"


def macc(base: str, char: str) -> str:
    """Acento sobre a base (por exemplo, "̃" til, "̅" barra)."""
    return f'<m:acc><m:accPr><m:chr m:val="{char}"/></m:accPr><m:e>{base}</m:e></m:acc>'


def mbar(base: str) -> str:
    return f'<m:bar><m:barPr><m:pos m:val="top"/></m:barPr><m:e>{base}</m:e></m:bar>'


def mrad(body: str) -> str:
    return f'<m:rad><m:radPr><m:degHide m:val="1"/></m:radPr><m:deg/><m:e>{body}</m:e></m:rad>'


def mlim_low(func: str, low: str) -> str:
    """max com subscrito abaixo (função com limite)."""
    return (f"<m:func><m:fName><m:limLow><m:e>{mr(func, italic=False)}</m:e><m:lim>{low}</m:lim></m:limLow></m:fName>"
            "<m:e>{}</m:e></m:func>")
