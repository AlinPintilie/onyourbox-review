"""Sentence splitting that is aware of citations, abbreviations, initials and decimals."""

from __future__ import annotations

import re

ABBREV = {
    "e.g", "i.e", "al", "etc", "fig", "figs", "vs", "dr", "no", "nos", "approx", "ca", "cf", "vol", "pp", "p",
    "eq", "ref", "refs", "tab", "suppl", "spp", "sp", "mr", "mrs", "ms", "prof", "jr", "sr", "inc", "ltd",
    "jan", "feb", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec", "resp", "nr", "pag", "eds",
}  # only words that are practically never sentence-final ("art", "min", "no" are, so they are not here)
_ONLY_CITE = re.compile(r"^[\s\[\]\d,\u2013\-.;:()\u00b9\u00b2\u00b3\u2070-\u2079]*$")
# end of sentence: . ! ? (optionally followed by a closing quote/bracket and a citation), then space + start
_END = re.compile(r"[.!?][\"'”’)]*(?:\s?\[[\d,\s–\-]+\]|[¹²³⁰-⁹,–\-]+)?(?=\s+[\"'“(\[]?[A-Z0-9À-ɏ])")
_WORD_BEFORE = re.compile(r"([A-Za-z][A-Za-z.]*)$")


def split(text: str, offset: int = 0) -> list[tuple[int, int]]:
    """Return (start, end) spans of sentences in ``text`` (shifted by ``offset``)."""
    spans, start = [], 0
    for m in _END.finditer(text):
        dot = m.start()
        before = text[max(0, dot - 12):dot]
        w = _WORD_BEFORE.search(before)
        if text[dot] == "." and w:
            word = w.group(1).lower().rstrip(".")
            if word in ABBREV or (len(word) == 1 and word.isalpha()):
                continue  # abbreviation or an initial ("J. Smith")
        if text[dot] == "." and dot > 0 and text[dot - 1].isdigit() and dot + 1 < len(text) and text[dot + 1].isdigit():
            continue  # decimal number
        end = m.end()
        s = _trim(text, start, end)
        if s:
            spans.append((s[0] + offset, s[1] + offset))
        start = end
    s = _trim(text, start, len(text))
    if s:
        spans.append((s[0] + offset, s[1] + offset))
    # a "sentence" made only of a citation/punctuation ("[33].") belongs to the previous sentence
    merged: list[tuple[int, int]] = []
    for a, b in spans:
        if merged and _ONLY_CITE.match(text[a - offset:b - offset]):
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    return merged


def _trim(text: str, a: int, b: int) -> tuple[int, int] | None:
    while a < b and text[a].isspace():
        a += 1
    while b > a and text[b - 1].isspace():
        b -= 1
    return (a, b) if b > a else None
