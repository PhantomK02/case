"""Convierte un markdown del vault en .docx, opcionalmente sobre una plantilla corporativa.

Uso:
    python scripts/md_to_docx.py <entrada.md> <salida.docx> [--template plantilla.docx|.dotx] [--keep-template-body]

Soporta: títulos (#…####), párrafos, **negrita**, *cursiva*, `código`, enlaces (se queda el texto y la
URL), listas con viñetas y numeradas (anidadas), tablas, bloques de código, citas y callouts, imágenes
locales (![](ruta)) y saltos de página (<!-- pagebreak -->). Los bloques mermaid se omiten con un aviso:
expórtalos antes a imagen e incrústalos con ![](ruta.png).
Usa los estilos de la plantilla (Heading 1-4, List Bullet, List Number, Table Grid, Quote); si no
existen, aplica un formato equivalente a mano.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

from docx import Document
from docx.enum.text import WD_BREAK
from docx.shared import Cm, Pt

try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

INLINE_RE = re.compile(
    r"(\*\*(?P<b>.+?)\*\*|__(?P<b2>.+?)__|(?<![\w*])\*(?P<i>[^*\n]+?)\*(?![\w*])|(?<![\w_])_(?P<i2>[^_\n]+?)_(?![\w_])"
    r"|`(?P<code>[^`]+)`|!?\[(?P<lt>[^\]]*)\]\((?P<lu>[^)\s]+)\)|\[\[(?P<wl>[^\]|]+)(?:\|(?P<wa>[^\]]+))?\]\])"
)


def open_document(template: Path | None, keep_body: bool) -> Document:
    if template is None:
        return Document()
    path = template
    if template.suffix.lower() in (".dotx", ".dotm"):
        tmp = Path(tempfile.mkdtemp()) / "plantilla.docx"
        with zipfile.ZipFile(template) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "[Content_Types].xml":
                    data = data.replace(b"template.main+xml", b"document.main+xml").replace(
                        b"template.macroEnabledTemplate.main+xml", b"document.macroEnabled.main+xml")
                zout.writestr(item, data)
        path = tmp
    doc = Document(str(path))
    if not keep_body:
        body = doc.element.body
        for child in list(body):
            if not child.tag.endswith("}sectPr"):
                body.remove(child)
    return doc


def has_style(doc: Document, name: str) -> bool:
    try:
        doc.styles[name]
        return True
    except KeyError:
        return False


def add_inline(par, text: str, bold: bool = False, italic: bool = False) -> None:
    def run(s: str):
        r = par.add_run(s)
        r.bold = bold or None
        r.italic = italic or None
        return r

    pos = 0
    for m in INLINE_RE.finditer(text):
        if m.start() > pos:
            run(text[pos:m.start()])
        g = m.groupdict()
        if g["b"] or g["b2"]:
            add_inline(par, g["b"] or g["b2"], True, italic)
        elif g["i"] or g["i2"]:
            add_inline(par, g["i"] or g["i2"], bold, True)
        elif g["code"]:
            r = run(g["code"])
            r.font.name = "Consolas"
            r.font.size = Pt(9.5)
        elif g["lu"] is not None:
            label, url = g["lt"], g["lu"]
            external = bool(re.match(r"https?://", url))
            r = run(label or url)
            r.underline = external
            if external and label and label != url:
                run(f" ({url})")
        else:
            run(g["wa"] or g["wl"])
        pos = m.end()
    if pos < len(text):
        run(text[pos:])


def add_paragraph(doc, text: str, style: str | None = None, fallback_prefix: str = "", indent: int = 0):
    if style and has_style(doc, style):
        par = doc.add_paragraph(style=style)
    else:
        par = doc.add_paragraph()
        if fallback_prefix:
            par.add_run(fallback_prefix)
        if indent:
            par.paragraph_format.left_indent = Cm(0.75 * indent)
    add_inline(par, text)
    return par


def add_table(doc, rows: list[list[str]]) -> None:
    ncols = max(len(r) for r in rows)
    table = doc.add_table(rows=len(rows), cols=ncols)
    if has_style(doc, "Table Grid"):
        table.style = doc.styles["Table Grid"]
    for i, row in enumerate(rows):
        for j in range(ncols):
            cell = table.cell(i, j)
            cell.text = ""
            add_inline(cell.paragraphs[0], row[j] if j < len(row) else "")
            if i == 0:
                for run in cell.paragraphs[0].runs:
                    run.bold = True
    doc.add_paragraph()


def is_continuation(line: str) -> bool:
    """Línea que sigue el párrafo anterior (no es un bloque nuevo)."""
    s = line.strip()
    if not s:
        return False
    if re.match(r"^\s*([-*+]|\d+[.)])\s+", line) or re.match(r"^(#{1,6}\s|\||>|```|~~~|!\[|<!--)", s):
        return False
    return not re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", s)


def convert(src: Path, dst: Path, template: Path | None, keep_body: bool) -> list[str]:
    warnings: list[str] = []
    text = src.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    text = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)
    doc = open_document(template, keep_body)
    lines = text.split("\n")
    i, para_buf = 0, []

    def flush():
        if para_buf:
            add_paragraph(doc, " ".join(s.strip() for s in para_buf))
            para_buf.clear()

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        fence = re.match(r"^\s*(```|~~~)\s*([\w-]*)", line)
        if fence:
            flush()
            lang, block = fence.group(2), []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(fence.group(1)):
                block.append(lines[i])
                i += 1
            i += 1
            if lang == "mermaid":
                warnings.append("bloque mermaid omitido (expórtalo a imagen)")
                add_paragraph(doc, "[Diagrama omitido: exportar a imagen]").runs[0].italic = True
                continue
            for code_line in block or [""]:
                par = doc.add_paragraph()
                par.paragraph_format.space_after = Pt(0)
                run = par.add_run(code_line)
                run.font.name = "Consolas"
                run.font.size = Pt(9)
            doc.add_paragraph()
            continue
        if not stripped:
            flush()
            i += 1
            continue
        if stripped == "<!-- pagebreak -->":
            flush()
            doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
            i += 1
            continue
        if stripped.startswith("<!--"):
            while i < len(lines) and "-->" not in lines[i]:
                i += 1
            i += 1
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)", stripped)
        if heading:
            flush()
            level = min(len(heading.group(1)), 4)
            if has_style(doc, f"Heading {level}"):
                par = doc.add_paragraph(style=f"Heading {level}")
                add_inline(par, heading.group(2))
            else:
                par = add_paragraph(doc, heading.group(2))
                for run in par.runs:
                    run.bold = True
                    run.font.size = Pt({1: 18, 2: 15, 3: 13, 4: 12}[level])
            i += 1
            continue
        if stripped.startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-+", lines[i + 1]):
            flush()
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-+:?", c) for c in cells if c):
                    rows.append(cells)
                i += 1
            add_table(doc, rows)
            continue
        image = re.match(r"^!\[([^\]]*)\]\(([^)\s]+)\)\s*$", stripped)
        if image:
            flush()
            img = (src.parent / image.group(2)).resolve()
            if img.exists():
                doc.add_picture(str(img), width=Cm(15))
                if image.group(1):
                    add_paragraph(doc, image.group(1), "Caption")
            else:
                warnings.append(f"imagen no encontrada: {image.group(2)}")
            i += 1
            continue
        if stripped.startswith(">"):
            flush()
            quote = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                q = lines[i].strip()[1:].strip()
                q = re.sub(r"^\[!\w+\][+-]?\s*", "", q)
                if q:
                    quote.append(q)
                i += 1
            par = add_paragraph(doc, " ".join(quote), "Quote", indent=1)
            if not has_style(doc, "Quote"):
                for run in par.runs:
                    run.italic = True
            continue
        item = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(?:\[([ xX])\]\s+)?(.*)", line)
        if item:
            flush()
            level = min(len(item.group(1).expandtabs(4)) // 2, 2)
            numbered = item.group(2)[0].isdigit()
            base = "List Number" if numbered else "List Bullet"
            style = base if level == 0 else f"{base} {level + 1}"
            check = {" ": "☐ ", "x": "☑ ", "X": "☑ "}.get(item.group(3) or "", "")
            prefix = (item.group(2) + " ") if numbered else "• "
            content = [item.group(4)]
            i += 1
            while i < len(lines) and is_continuation(lines[i]):  # texto del mismo punto en varias líneas
                content.append(lines[i].strip())
                i += 1
            add_paragraph(doc, check + " ".join(content), style, fallback_prefix=prefix, indent=level + 1)
            continue
        if re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", stripped):
            flush()
            i += 1
            continue
        para_buf.append(line)
        i += 1
    flush()
    dst.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(dst))
    return warnings


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--template", type=Path)
    ap.add_argument("--keep-template-body", action="store_true",
                    help="conserva el contenido de la plantilla (portada…) y añade detrás")
    args = ap.parse_args()
    warnings = convert(args.source, args.output, args.template, args.keep_template_body)
    print(f"Generado: {args.output}")
    for w in warnings:
        print(f"aviso: {w}")


if __name__ == "__main__":
    main()
