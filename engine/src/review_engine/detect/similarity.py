"""Deterministic text similarity: winnowing candidates + seed-and-extend alignment.

1. Candidate sources: paper k-gram hashes vs winnowed fingerprints stored in the library.
2. For each candidate, every shared k-gram is a seed; seeds are extended word by word, re-synchronising
   over small insertions/deletions/substitutions (up to ``max_gap`` words), which yields exact spans
   on both sides and a similarity ratio.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from ..config import SimilarityConfig
from ..library.store import SourceLibrary
from ..model import Document, ParagraphKind
from .normalize import Token, tokenize
from .winnow import kgram_hashes


@dataclass
class Match:
    paragraph_id: str
    p_start: int  # char offsets in the paragraph
    p_end: int
    p_word_start: int  # token offsets in the paragraph
    p_word_end: int
    source_sha: str
    s_start: int  # char offsets in the source's full text
    s_end: int
    page: int
    words: int
    ratio: float
    cls: str  # identical | near_identical
    corpus: str = "sources"  # sources | prior
    excluded: str | None = None
    source_text: str = ""
    meta: dict = field(default_factory=dict)


def _extend(P: list[str], S: list[str], i: int, j: int, max_gap: int) -> tuple[int, int, int]:
    """Extend an alignment from seed (i, j). Returns (paper_end, source_end, matched_words)."""
    pi, sj, matched = i, j, 0
    end_p, end_s = i, j
    options = sorted(
        ((a, b) for a in range(max_gap + 1) for b in range(max_gap + 1) if (a, b) != (0, 0)),
        key=lambda ab: (ab[0] + ab[1], abs(ab[0] - ab[1])),
    )
    while pi < len(P) and sj < len(S):
        if P[pi] == S[sj]:
            matched += 1
            pi += 1
            sj += 1
            end_p, end_s = pi, sj
            continue
        for a, b in options:
            if P[pi + a:pi + a + 2] == S[sj + b:sj + b + 2] and pi + a + 2 <= len(P) and sj + b + 2 <= len(S):
                pi += a
                sj += b
                break
        else:
            break
    return end_p, end_s, matched


class SimilarityEngine:
    def __init__(self, library: SourceLibrary, cfg: SimilarityConfig, lang: str):
        self.lib, self.cfg, self.lang = library, cfg, lang
        self._src_tokens: dict[str, list[Token]] = {}
        self._src_index: dict[str, dict[int, list[int]]] = {}

    def _source(self, sha: str) -> tuple[list[Token], dict[int, list[int]]]:
        if sha not in self._src_tokens:
            rec = self.lib.get(sha)
            toks = tokenize(self.lib.text(sha).text, rec.lang if rec else self.lang)
            index: dict[int, list[int]] = defaultdict(list)
            for pos, h in enumerate(kgram_hashes([t.norm for t in toks], self.cfg.k)):
                index[h].append(pos)
            self._src_tokens[sha], self._src_index[sha] = toks, index
        return self._src_tokens[sha], self._src_index[sha]

    def paper_tokens(self, doc: Document, skip: set[str] | None = None) -> dict[str, list[Token]]:
        skip = skip or set()
        return {
            p.id: tokenize(p.text, self.lang)
            for p in doc.paragraphs
            if p.kind in (ParagraphKind.body, ParagraphKind.caption) and p.id not in skip
        }

    def find(self, doc: Document, shas: set[str], corpus: str = "sources", skip: set[str] | None = None) -> list[Match]:
        k = self.cfg.k
        ptoks = self.paper_tokens(doc, skip)
        phashes = {pid: kgram_hashes([t.norm for t in toks], k) for pid, toks in ptoks.items()}
        all_hashes = {h for hs in phashes.values() for h in hs}
        candidates = self.lib.candidates(all_hashes, among=shas)
        matches: list[Match] = []
        for sha in sorted(candidates):
            stoks, sindex = self._source(sha)
            S = [t.norm for t in stoks]
            stext = self.lib.text(sha)
            for pid, toks in ptoks.items():
                P = [t.norm for t in toks]
                covered = [False] * len(P)
                for i, h in enumerate(phashes[pid]):
                    if covered[i] or h not in sindex:
                        continue
                    best = None
                    for j in sindex[h][:50]:
                        pe, se, m = _extend(P, S, i, j, self.cfg.max_gap)
                        if best is None or m > best[2]:
                            best = (pe, se, m, j)
                    pe, se, m, j = best
                    plen, slen = pe - i, se - j
                    if plen < self.cfg.min_words:
                        continue
                    if sum(1 for x in P[i:pe] if x.isdigit()) >= 0.7 * plen:
                        continue  # runs of numbers (affiliation markers, table cells) are not text reuse
                    ratio = m / max(plen, slen)
                    if ratio < self.cfg.near_identical:
                        continue
                    for x in range(i, pe):
                        covered[x] = True
                    s_start, s_end = stoks[j].start, stoks[se - 1].end
                    matches.append(Match(
                        paragraph_id=pid, p_start=toks[i].start, p_end=toks[pe - 1].end,
                        p_word_start=i, p_word_end=pe, source_sha=sha, s_start=s_start, s_end=s_end,
                        page=stext.page_of(s_start), words=plen, ratio=round(ratio, 3),
                        cls="identical" if ratio >= self.cfg.identical else "near_identical",
                        corpus=corpus, source_text=stext.text[s_start:s_end],
                    ))
        matches.sort(key=lambda m: (m.paragraph_id, m.p_start, -m.words))
        return matches


def coverage(doc: Document, ptoks: dict[str, list[Token]], matches: list[Match]) -> tuple[int, int, dict[str, int]]:
    """(covered_words, total_words, covered_words_per_source) counting each paper word once."""
    total = sum(len(t) for t in ptoks.values())
    masks = {pid: [False] * len(t) for pid, t in ptoks.items()}
    per_source: dict[str, set[tuple[str, int]]] = defaultdict(set)
    for m in matches:
        if m.excluded:
            continue
        for x in range(m.p_word_start, m.p_word_end):
            masks[m.paragraph_id][x] = True
            per_source[m.source_sha].add((m.paragraph_id, x))
    covered = sum(sum(mask) for mask in masks.values())
    return covered, total, {s: len(v) for s, v in per_source.items()}
