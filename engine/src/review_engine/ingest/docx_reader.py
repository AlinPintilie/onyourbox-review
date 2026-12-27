"""DOCX ingestion with python-docx (MIT)."""

from __future__ import annotations

import re
from pathlib import Path

from docx import Document as load_docx
from docx.table import Table
from docx.text.paragraph import Paragraph as DocxParagraph
from docx.text.run import Run


def _iter_block_items(doc, parent=None):
    for child in (parent if parent is not None else doc.element.body).iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            yield DocxParagraph(child, doc)
        elif tag == "tbl":
            yield Table(child, doc)
        elif tag == "sdt":  # block-level content control: its paragraphs are part of the body
            for content in child.iterchildren():
                if content.tag.rsplit("}", 1)[-1] == "sdtContent":
                    yield from _iter_block_items(doc, content)


# every run of the paragraph in reading order, including those inside hyperlinks, content controls, smart tags,
# simple fields and tracked insertions; deleted / moved-away text and nested text boxes are skipped
_RUNS_XPATH = ("./w:r | ./*[not(self::w:del) and not(self::w:moveFrom) and not(self::w:pPr)]"
               "//w:r[not(ancestor::w:del) and not(ancestor::w:moveFrom) and not(ancestor::w:txbxContent)"
               " and not(ancestor::*[local-name()='Fallback'])]")


def paragraph_runs(par: DocxParagraph) -> list[Run]:
    return [Run(r, par) for r in par._p.xpath(_RUNS_XPATH)]


def _heading_level(par: DocxParagraph) -> int | None:
    name = (par.style.name if par.style is not None else "") or ""
    if name.lower() == "title":
        return 0
    m = re.match(r"heading\s*(\d)", name, re.I)
    if m:
        return int(m.group(1))
    all_runs = paragraph_runs(par)
    text = "".join(r.text for r in all_runs).strip()
    runs = [r for r in all_runs if r.text.strip()]
    if runs and 1 < len(text) < 120 and not text.endswith((".", ",", ";", ":")) and all(r.bold for r in runs):
        return 2
    return None


def _paragraph_text(par: DocxParagraph) -> tuple[str, list[tuple[int, int]]]:
    """Text of a paragraph and the spans of superscript runs."""
    text = ""
    sup: list[tuple[int, int]] = []
    runs = paragraph_runs(par)
    for run in runs:
        t = run.text
        if not t:
            continue
        if run.font.superscript:
            if sup and sup[-1][1] == len(text):
                sup[-1] = (sup[-1][0], len(text) + len(t))
            else:
                sup.append((len(text), len(text) + len(t)))
        text += t
    if not runs:
        text = par.text
    return text, sup


def read_blocks(path: str | Path) -> list[dict]:
    """Blocks: {'kind': 'heading'|'text'|'table', 'text', 'level', 'superscripts', 'style'}."""
    doc = load_docx(str(path))
    blocks: list[dict] = []
    for item in _iter_block_items(doc):
        if isinstance(item, Table):
            for row in item.rows:
                cells = []
                seen = set()
                for cell in row.cells:
                    if id(cell._tc) in seen:
                        continue
                    seen.add(id(cell._tc))
                    cells.append(cell.text.strip())
                line = " | ".join(c for c in cells if c)
                if line:
                    blocks.append({"kind": "table", "text": line, "level": None, "superscripts": []})
            continue
        text, sup = _paragraph_text(item)
        if not text.strip():
            continue
        level = _heading_level(item)
        style = (item.style.name if item.style is not None else "") or ""
        blocks.append({
            "kind": "heading" if level is not None else "text",
            "text": text,
            "level": level,
            "superscripts": sup,
            "style": style,
        })
    return blocks
