"""Verifiable AI: every span an LLM quotes must exist in the text it was given.

The model's answer is only trusted where it can be anchored: quoted spans are located in the paper or
in the source text (exactly, after whitespace/quote normalisation, or by close fuzzy alignment that
covers the whole quote). Matches respect word boundaries; a span that occurs more than once is
ambiguous and is only accepted inside a given region. Anything that cannot be anchored is dropped and
counted in the audit trail.
"""

from __future__ import annotations

import re
import unicodedata

from rapidfuzz import fuzz

_QUOTES = str.maketrans({"‘": "'", "’": "'", "‚": "'", "‛": "'", "“": '"', "”": '"',
                         "„": '"', "′": "'", "–": "-", "—": "-", "−": "-", " ": " ",
                         # Romanian: cedilla and comma-below forms are used interchangeably
                         "ş": "ș", "Ş": "Ș", "ţ": "ț", "Ţ": "Ț"})


def _norm_map(text: str) -> tuple[str, list[int]]:
    """Normalised text (lower, unified quotes/dashes/diacritics, single spaces) + map to original offsets."""
    out, idx = [], []
    prev_space = False
    for i, ch in enumerate(text):
        c = unicodedata.normalize("NFKC", ch.translate(_QUOTES)).translate(_QUOTES).lower()
        for cc in c:
            if cc.isspace():
                if prev_space:
                    continue
                cc, prev_space = " ", True
            else:
                prev_space = False
            out.append(cc)
            idx.append(i)
    return "".join(out), idx


def _bounded(needle: str, hay: str) -> list[int]:
    """Start offsets of ``needle`` in ``hay`` that do not cut through a word."""
    pre = r"(?<!\w)" if needle[:1].isalnum() else ""
    post = r"(?!\w)" if needle[-1:].isalnum() else ""
    return [m.start() for m in re.finditer(pre + re.escape(needle) + post, hay)]


def _pick(starts: list[int], length: int, region: tuple[int, int] | None, offset=lambda i: i) -> int | None:
    if region is not None:
        starts = [s for s in starts if region[0] <= offset(s) and offset(s + length - 1) < region[1]]
    return starts[0] if len(starts) == 1 else None


def locate(span: str, text: str, min_score: float = 90.0,
           region: tuple[int, int] | None = None) -> tuple[int, int, float] | None:
    """Find ``span`` in ``text``; returns (start, end, score 0-100) in original offsets, or None.

    ``region`` (original offsets) restricts where the span may be; a span that occurs more than once
    (in the region) is ambiguous and returns None.
    """
    span = (span or "").strip().strip('"“”\'').strip()
    if len(span) < 3:
        return None
    exact = _bounded(span, text)
    if exact:
        i = _pick(exact, len(span), region)
        return (i, i + len(span), 100.0) if i is not None else None
    nt, nmap = _norm_map(text)
    ns, _ = _norm_map(span)
    ns = ns.strip(" .,;:")
    if len(ns) < 3:
        return None
    hits = _bounded(ns, nt)
    if hits:
        j = _pick(hits, len(ns), region, lambda k: nmap[k])
        return (nmap[j], nmap[j + len(ns) - 1] + 1, 99.0) if j is not None else None
    if len(ns) < 12 or len(ns) > len(nt):
        return None  # too short for fuzzy matching, or longer than the text (could hide invented content)
    if region is not None:
        lo = next((k for k, o in enumerate(nmap) if o >= region[0]), len(nmap))
        hi = next((k for k, o in enumerate(nmap) if o >= region[1]), len(nmap))
        sub, base = nt[lo:hi], lo
    else:
        sub, base = nt, 0
    if len(ns) > len(sub):
        return None
    al = fuzz.partial_ratio_alignment(ns, sub, score_cutoff=min_score)
    if al is None or al.dest_end <= al.dest_start or (al.src_end - al.src_start) < 0.95 * len(ns):
        return None
    s, e = base + al.dest_start, base + al.dest_end - 1
    while s > 0 and nt[s - 1].isalnum() and nt[s].isalnum():
        s -= 1
    while e + 1 < len(nt) and nt[e + 1].isalnum() and nt[e].isalnum():
        e += 1
    return nmap[s], nmap[e] + 1, round(al.score, 1)


def word_count(text: str) -> int:
    return len(re.findall(r"\w+", text))
