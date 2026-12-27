"""In-text citation detection: numeric ([1], [2-4], superscripts, (1,2)) and author-year."""

from __future__ import annotations

import re

from ..model import Citation, Paragraph, ParagraphKind

SUP_MARK = "\u2060"  # word joiner (invisible): put by the PDF reader before a superscript turned into "[n]"
_NUM_ITEM = r"\d{1,4}(?:\s*[-–—]\s*\d{1,4})?"
_NUM_LIST = rf"{_NUM_ITEM}(?:\s*[,;]\s*{_NUM_ITEM})*"
BRACKET_RE = re.compile(rf"\[\s*({_NUM_LIST})\s*\]")
PAREN_NUM_RE = re.compile(rf"\(\s*({_NUM_LIST})\s*\)")
SUPERSCRIPT_RE = re.compile(rf"^\s*{_NUM_ITEM}(?:\s*[,;\s]\s*{_NUM_ITEM})*\s*$")

_YEAR = r"(?:1[6-9]|20)\d{2}[a-z]?"
_SURNAME = r"(?:(?:van|von|de|der|den|da|del|di|le|la)\s+)*[A-ZÀ-ÞĀ-ſ][\w'’\-]+"
# capitalised words that precede a year without being an author ("in January 2020", "Table 2019")
_NOT_AUTHORS = {
    "january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
    "december", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec", "spring", "summer",
    "autumn", "fall", "winter", "in", "since", "from", "during", "until", "between", "after", "before", "by", "the",
    "this", "table", "figure", "fig", "accessed", "retrieved", "published", "updated", "version", "year", "years",
    "circa", "ca", "approx", "see", "also", "until", "through", "early", "late", "mid", "end", "start", "q1", "q2", "q3", "q4",
}


# a superscript that is maths, not a citation: R², I², χ², m², CO₂-like formulas, or anything followed by "="
_MATH_BEFORE = re.compile(r"(?:^|[^\w])(?:R|r|I|χ|X|x|η|ηp|ω|m|cm|mm|km|μm|µm|nm|kg|CO|H|O)$")
_MATH_AFTER = re.compile(r"^\s*[=<>≤≥±×·]|^[A-Za-z]")  # "R² =", term symbols "(²T2g)"


def math_superscript(before: str, after: str) -> bool:
    return bool(_MATH_BEFORE.search(before) or _MATH_AFTER.match(after) or before.endswith("("))


def _author_key(name: str) -> str | None:
    """Surname used as citation key: possessive dropped ("Smith's" -> "Smith"), non-author words rejected."""
    name = re.sub(r"['’]s$", "", name)
    return None if name.lower() in _NOT_AUTHORS else name
NARRATIVE_RE = re.compile(
    rf"({_SURNAME})(?:\s+et\s+al\.?|\s+(?:and|&)\s+{_SURNAME})?(?:['’]s)?(?:,)?\s+\(({_YEAR}(?:\s*,\s*{_YEAR})*)(?:(?:,\s*(?:pp?|pages?)\.?|:)\s*[\d,\s–-]+)?\)"
)
PAREN_RE = re.compile(rf"\(([^()]{{0,400}}?\b{_YEAR}\b[^()]{{0,1500}}?)\)")
_PART_PREFIX = re.compile(r"^(?:e\.g\.,?|i\.e\.,?|see(?: also)?|cf\.|for review,?|reviewed in)\s+", re.I)


def expand_numbers(spec: str, limit: int = 2000) -> list[int]:
    out: list[int] = []
    spec = re.sub(r"\s*([-–—])\s*", r"\1", spec.strip())
    for part in re.split(r"\s*[,;]\s*|\s+", spec):
        m = re.match(r"^(\d+)\s*[-–—]\s*(\d+)$", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a <= b and b - a <= 300:
                out.extend(range(a, b + 1))
            else:
                out.extend([a, b])
        elif part.isdigit():
            out.append(int(part))
    return [n for n in out if 0 < n <= limit]


_PAGES = re.compile(r",?\s*\b(?:pp?|pages?|para|chap|ch)\.?\s*\d+(?:\s*[-–,]\s*\d+)*|(?<=\d):\s*\d+(?:\s*[-–]\s*\d+)?", re.I)
_NAMES_ONLY = re.compile(
    r"^(?:(?:van|von|de|der|den|da|del|di|le|la)\s+)*[A-ZÀ-Þ][\w'’\-.]*(?:[\s,]+(?:[A-ZÀ-Þ][\w'’\-.]*|and|&|et|al\.?|van|von|de|der|den|da|del|di|le|la|of|for|the))*[\s,]*$")


def _author_year_parts(inner: str) -> list[tuple[str, str]]:
    keys = []
    for part in re.split(r"\s*;\s*", inner):
        part = _PART_PREFIX.sub("", part.strip())
        part = _PAGES.sub("", part)  # "(Mason et al., 2022, p. 1908)": 1908 is a page, not a year
        years = re.findall(_YEAR, part)
        m = re.match(rf"^({_SURNAME})", part)
        if not years or not m:
            continue
        # only names may precede the year ("Smith and Jones, 2020", "World Health Organization, 2014");
        # "Certificate number CB1123-2022" is not a citation
        if not _NAMES_ONLY.match(part[: re.search(_YEAR, part).start()]):
            continue
        key = _author_key(m.group(1))
        if key is None:
            continue
        for y in years:
            keys.append((key, y))
    return keys


def _data_not_citation(spec: str, n_references: int) -> bool:
    """"[0,42–195,1]" (a confidence interval with decimal commas), "[0–10]" or "[1990–2019]" are data."""
    if re.search(r"\d,\d+\s*[-–—]\s*\d+,\d", spec) or re.search(r"(?<!\d)0(?!\d)", spec):
        return True
    nums = [int(n) for n in re.findall(r"\d+", spec)]
    return bool(n_references and nums and max(nums) > 2 * n_references + 10)


def detect(paragraphs: list[Paragraph], n_references: int, superscripts: dict[str, list[tuple[int, int]]] | None = None
           ) -> tuple[list[Citation], str]:
    """Return (citations, style). ``superscripts`` maps paragraph id -> superscript run spans (DOCX)."""
    superscripts = superscripts or {}
    numeric: list[Citation] = []
    author_year: list[Citation] = []
    paren_numeric: list[Citation] = []
    sup_cits: list[Citation] = []
    for p in paragraphs:
        if p.kind not in (ParagraphKind.body, ParagraphKind.caption):
            continue
        for m in BRACKET_RE.finditer(p.text):
            if _data_not_citation(m.group(1), n_references):
                continue
            (sup_cits if m.start() and p.text[m.start() - 1] == SUP_MARK else numeric).append(Citation(paragraph_id=p.id, start=m.start(), end=m.end(), raw=m.group(),
                                    style="numeric", numbers=expand_numbers(m.group(1))))
        for s, e in superscripts.get(p.id, []):
            raw = p.text[s:e]
            if SUPERSCRIPT_RE.match(raw) and not math_superscript(p.text[:s], p.text[e:]):
                sup_cits.append(Citation(paragraph_id=p.id, start=s, end=e, raw=raw, style="numeric",
                                        numbers=expand_numbers(raw)))
        for m in PAREN_NUM_RE.finditer(p.text):
            nums = expand_numbers(m.group(1))
            if nums and n_references and max(nums) <= n_references:
                paren_numeric.append(Citation(paragraph_id=p.id, start=m.start(), end=m.end(), raw=m.group(),
                                              style="numeric", numbers=nums))
        taken: list[tuple[int, int]] = []
        for m in NARRATIVE_RE.finditer(p.text):
            years = re.findall(_YEAR, m.group(2))
            key = _author_key(m.group(1))
            if key is None:
                continue
            author_year.append(Citation(paragraph_id=p.id, start=m.start(), end=m.end(), raw=m.group(),
                                        style="author_year", keys=[(key, y) for y in years]))
            taken.append((m.start(), m.end()))
        for m in PAREN_RE.finditer(p.text):
            if any(s <= m.start() < e for s, e in taken):
                continue
            keys = _author_year_parts(m.group(1))
            if keys:
                author_year.append(Citation(paragraph_id=p.id, start=m.start(), end=m.end(), raw=m.group(),
                                            style="author_year", keys=keys))
    # superscripts in a paper cited with "[n]" are footnote marks, not citations
    if not (len(numeric) >= 3 and len(numeric) > len(sup_cits)):
        numeric += sup_cits
    # "(1)" style (Frontiers, some medical journals): when it is the main style, a few stray "[2]" do not win
    if len(paren_numeric) >= 3 and len(paren_numeric) > 2 * len(numeric):
        numeric = paren_numeric
    if len(numeric) >= len(author_year) and numeric:
        cits, style = numeric, "numeric"
    elif author_year:
        cits, style = author_year, "author_year"
    else:
        return [], "unknown"
    order = {pp.id: i for i, pp in enumerate(paragraphs)}
    cits.sort(key=lambda c: (order[c.paragraph_id], c.start))
    return cits, style
