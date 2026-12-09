"""Empacota um diretório desempacotado em .docx (sem entradas de pasta)."""
import sys, zipfile
from pathlib import Path
src, out = Path(sys.argv[1]), Path(sys.argv[2])
files = sorted(p for p in src.rglob("*") if p.is_file())
order = [p for p in files if p.name == "[Content_Types].xml"] + [p for p in files if p.name != "[Content_Types].xml"]
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for p in order:
        z.write(p, p.relative_to(src).as_posix())
