"""Searchable chunks of a source: sentence windows, BM25 (lexical) + embeddings (semantic, cross-lingual)."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

import numpy as np

from ..detect.normalize import tokenize
from ..ingest.language import detect_language
from . import sentences

REFS_HEADING = re.compile(r"(?im)^\s*(references|reference list|bibliography|literature cited|works cited|"
                          r"bibliografie|referin[țt]e)\s*:?\s*$")
STOP = {"the", "of", "and", "in", "to", "a", "is", "for", "with", "that", "on", "as", "are", "by", "be", "this",
        "was", "were", "an", "or", "from", "at", "it", "which", "has", "have", "not", "their", "these", "been"}


@dataclass
class Chunk:
    sha: str
    i: int
    start: int
    end: int
    page: int
    text: str


def body_end(text: str) -> int:
    """Offset where the source's own reference list starts (its references are not evidence)."""
    cut = len(text)
    for m in REFS_HEADING.finditer(text):
        if m.start() > 0.4 * len(text):
            cut = m.start()
    return cut


def make_chunks(sha: str, text: str, page_of, max_words: int = 90, min_words: int = 12) -> list[Chunk]:
    body = text[:body_end(text)].replace("\n", " ")
    sents = [s for s in sentences.split(body) if len(body[s[0]:s[1]].split()) >= 3]
    chunks, i = [], 0
    while i < len(sents):
        j, words = i, 0
        while j < len(sents) and (words == 0 or words + len(body[sents[j][0]:sents[j][1]].split()) <= max_words):
            words += len(body[sents[j][0]:sents[j][1]].split())
            j += 1
        a, b = sents[i][0], sents[j - 1][1]
        if words >= min_words:
            chunks.append(Chunk(sha, len(chunks), a, b, page_of(a), body[a:b]))
        if j >= len(sents):
            break
        i = max(i + 1, j - 1)  # windows overlap by one sentence
    return chunks


class BM25:
    def __init__(self, docs: list[list[str]], k1: float = 1.4, b: float = 0.75):
        self.k1, self.b = k1, b
        self.tf = [Counter(d) for d in docs]
        self.len = np.array([len(d) for d in docs], dtype=np.float32)
        self.avg = float(self.len.mean()) if len(docs) else 1.0
        df = Counter(t for d in docs for t in set(d))
        n = len(docs)
        self.idf = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}

    def scores(self, q: list[str]) -> np.ndarray:
        s = np.zeros(len(self.tf), dtype=np.float32)
        for t in set(q):
            idf = self.idf.get(t)
            if not idf:
                continue
            f = np.array([tf.get(t, 0) for tf in self.tf], dtype=np.float32)
            s += idf * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * self.len / self.avg))
        return s


def _terms(text: str, lang: str) -> list[str]:
    return [t.norm for t in tokenize(text, lang) if t.norm not in STOP and len(t.norm) > 1]


@dataclass
class Hit:
    chunk: Chunk
    score: float
    cosine: float
    bm25: float


def _rank(v: np.ndarray) -> np.ndarray:
    """Rank (0 = best) where equal scores share a rank, so ties carry no positional signal."""
    uniq = np.unique(-v)  # ascending of negated = descending scores
    return np.searchsorted(uniq, -v).astype(np.float64)


class SourceIndex:
    """Index over one or more sources; embeddings are computed lazily and cached by the client."""

    def __init__(self, lib, shas: list[str], client=None):
        self.client = client
        self.chunks: list[Chunk] = []
        self.lang: dict[str, str] = {}
        for sha in shas:
            st = lib.text(sha)
            self.lang[sha] = detect_language(st.text[:20000]) or "en"
            self.chunks += make_chunks(sha, st.text, st.page_of)
        self._by_sha: dict[str, np.ndarray] = {}
        for k, c in enumerate(self.chunks):
            self._by_sha.setdefault(c.sha, []).append(k)  # type: ignore[arg-type]
        self._by_sha = {s: np.array(v) for s, v in self._by_sha.items()}
        self._bm25: dict[str, BM25] = {}
        self._emb: np.ndarray | None = None

    def embeddings(self) -> np.ndarray:
        if self._emb is None:
            self._emb = self.client.embed([c.text for c in self.chunks])
        return self._emb

    def _bm(self, sha: str, lang: str) -> BM25:
        if sha not in self._bm25:
            self._bm25[sha] = BM25([_terms(self.chunks[k].text, lang) for k in self._by_sha[sha]])
        return self._bm25[sha]

    def best(self, qvec: np.ndarray, shas: list[str]) -> Hit | None:
        """Closest chunk by cosine over *all* chunks of ``shas`` (not just the retrieved ones)."""
        idx = [self._by_sha[s] for s in shas if s in self._by_sha]
        if not idx or qvec is None:
            return None
        idx = np.concatenate(idx)
        cos = self.embeddings()[idx] @ qvec
        o = int(np.argmax(cos))
        return Hit(self.chunks[idx[o]], float(cos[o]), float(cos[o]), 0.0)

    def search(self, query: str, shas: list[str], k: int = 4, qvec: np.ndarray | None = None,
               lang: str = "en") -> list[Hit]:
        """Hybrid search restricted to ``shas``: reciprocal-rank fusion of BM25 and cosine."""
        idx = np.concatenate([self._by_sha[s] for s in shas if s in self._by_sha]) if shas else np.array([], int)
        if len(idx) == 0:
            return []
        bm = np.concatenate([self._bm(s, lang).scores(_terms(query, lang)) for s in shas if s in self._by_sha])
        if self.client is not None and self.client.cfg.embed_model:
            if qvec is None:
                qvec = self.client.embed([query])[0]
            cos = self.embeddings()[idx] @ qvec
        else:
            cos = np.zeros(len(idx), dtype=np.float32)
        if not np.any(bm > 0):  # no lexical signal (e.g. other language): semantic ranking only
            fused = cos.astype(np.float64)
        elif not np.any(cos):  # no embeddings: lexical ranking only
            fused = bm.astype(np.float64)
        else:
            fused = 1 / (60 + _rank(bm)) + 1 / (60 + _rank(cos))
        order = np.argsort(-fused, kind="stable")[:k]
        return [Hit(self.chunks[idx[o]], float(fused[o]), float(cos[o]), float(bm[o])) for o in order]
