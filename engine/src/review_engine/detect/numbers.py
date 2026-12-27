"""Numeric facts: extraction and internal consistency (abstract vs body)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..model import Document, ParagraphKind
from ..review.findings import Finding, Location, Severity

NUM_RE = re.compile(
    r"(?<![\w.\-/])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(\s?(?:%|percent\b|per cent\b|‰|-fold\b|fold\b))?"
)
_ABSTRACT = re.compile(r"^(abstract|summary|rezumat|résumé|zusammenfassung|resumen)$", re.I)
_SKIP_CONTEXT = re.compile(r"(?:\[[^\]]*$)|(?:figure|fig\.|table)\s*$", re.I)


@dataclass
class NumberMention:
    paragraph_id: str
    start: int
    end: int
    value: float
    unit: str
    text: str


def _value(s: str) -> float:
    return float(s.replace(",", ""))


def extract(doc: Document, paragraph_ids: set[str] | None = None) -> list[NumberMention]:
    out = []
    for p in doc.paragraphs:
        if p.kind != ParagraphKind.body or (paragraph_ids is not None and p.id not in paragraph_ids):
            continue
        for m in NUM_RE.finditer(p.text):
            before = p.text[max(0, m.start() - 12):m.start()]
            if _SKIP_CONTEXT.search(before):  # citation numbers, figure/table numbers
                continue
            out.append(NumberMention(p.id, m.start(), m.end(), _value(m.group(1)),
                                     (m.group(2) or "").strip(), m.group()))
    return out


def _is_significant(n: NumberMention) -> bool:
    if n.unit:
        return True
    if 1900 <= n.value <= 2100 and float(n.value).is_integer():
        return False  # years
    return "." in n.text or n.value >= 10


def check_abstract_numbers(doc: Document) -> list[Finding]:
    abstract_ids = {p.id for p in doc.paragraphs if p.kind == ParagraphKind.body and _ABSTRACT.match(p.section.strip())}
    if not abstract_ids:
        return []
    body_ids = {p.id for p in doc.paragraphs if p.kind == ParagraphKind.body and p.id not in abstract_ids}
    body_values = {(round(n.value, 4)) for n in extract(doc, body_ids)}
    findings = []
    for n in extract(doc, abstract_ids):
        if not _is_significant(n) or round(n.value, 4) in body_values:
            continue
        p = doc.paragraph(n.paragraph_id)
        s = max(p.text.rfind(".", 0, n.start) + 1, 0)
        e = p.text.find(".", n.end)
        sentence = p.text[s:e + 1 if e != -1 else len(p.text)].strip()
        findings.append(Finding(
            kind="abstract_number_not_in_body", severity=Severity.minor,
            title=f"Number “{n.text.strip()}” in the abstract does not appear in the main text",
            message=f"The abstract reports “{n.text.strip()}”, but this value does not occur in the main text. "
                    f"Abstract figures should be supported by the body. Sentence: “{sentence}”",
            location=Location(paragraph_id=p.id, start=n.start, end=n.end, text=n.text, page=p.page),
        ))
    return findings
