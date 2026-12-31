"""Convert a PMC JATS XML article into a plain DOCX manuscript (title, abstract, sections, numbered references).

Usage: python jats_to_docx.py paper.xml out.docx
"""

from __future__ import annotations

import re
import sys
import xml.etree.ElementTree as ET

from docx import Document


def text(el) -> str:
    return re.sub(r"\s+", " ", "".join(el.itertext())).strip() if el is not None else ""


def ref_string(ref) -> str:
    cit = ref.find("element-citation")
    if cit is None:
        cit = ref.find("mixed-citation")
    if cit is None:
        return text(ref)
    names = [f"{text(n.find('surname'))} {text(n.find('given-names'))}".strip() for n in cit.iter("name")]
    authors = ", ".join(names[:6]) + (", et al." if len(names) > 6 else "")
    title = text(cit.find("article-title")) or text(cit.find("chapter-title"))
    source = text(cit.find("source"))
    year = text(cit.find("year"))
    vol, fp, lp = text(cit.find("volume")), text(cit.find("fpage")), text(cit.find("lpage"))
    doi = next((text(p) for p in cit.iter("pub-id") if p.get("pub-id-type") == "doi"), "")
    parts = (f"{authors}: " if authors else "") + f"{title}. {source}. {year}"
    if vol:
        parts += f", {vol}"
        if fp:
            parts += f":{fp}" + (f"-{lp}" if lp else "")
    parts += "."
    if doi:
        parts += f" {doi}"
    return re.sub(r"\s+", " ", parts).strip()


def add_section(doc, sec, level):
    title = sec.find("title")
    if title is not None:
        doc.add_heading(text(title), level=min(level, 4))
    for child in sec:
        if child.tag == "p":
            t = text(child)
            if t:
                doc.add_paragraph(t)
        elif child.tag == "sec":
            add_section(doc, child, level + 1)
        elif child.tag == "fig":
            cap = text(child.find("caption"))
            label = text(child.find("label"))
            if cap:
                doc.add_paragraph(f"{label}: {cap}" if label else cap)


def convert(xml_path: str, out: str):
    root = ET.parse(xml_path).getroot()
    doc = Document()
    meta = root.find(".//article-meta")
    doc.add_heading(text(meta.find(".//article-title")), level=0)
    abstract = meta.find("abstract")
    if abstract is not None:
        doc.add_heading("Abstract", level=1)
        for p in abstract.iter("p"):
            doc.add_paragraph(text(p))
    body = root.find("body")
    if body.find("p") is not None:
        doc.add_heading("Main text", level=1)
    for child in body:
        if child.tag == "sec":
            add_section(doc, child, 1)
        elif child.tag == "p" and text(child):
            doc.add_paragraph(text(child))
    doc.add_heading("References", level=1)
    for ref in root.find(".//ref-list").findall("ref"):
        label = text(ref.find("label"))
        doc.add_paragraph(f"{label}. {ref_string(ref)}")
    doc.save(out)


if __name__ == "__main__":
    convert(sys.argv[1], sys.argv[2])
