"""k-gram hashing and winnowing (Schleimer, Wilkerson & Aiken, SIGMOD 2003 — the MOSS algorithm).

Hashes are stable across processes (blake2b), so stored fingerprints remain valid between runs.
"""

from __future__ import annotations

import hashlib


def kgram_hashes(words: list[str], k: int) -> list[int]:
    out = []
    for i in range(len(words) - k + 1):
        digest = hashlib.blake2b("\x1f".join(words[i:i + k]).encode(), digest_size=8).digest()
        out.append(int.from_bytes(digest, "big", signed=True))  # signed: fits SQLite INTEGER
    return out


def winnow(hashes: list[int], window: int) -> list[tuple[int, int]]:
    """Select fingerprints (hash, position): the rightmost minimum of every window of ``window`` hashes."""
    if not hashes:
        return []
    if len(hashes) <= window:
        i = min(range(len(hashes)), key=lambda j: (hashes[j], -j))
        return [(hashes[i], i)]
    out: list[tuple[int, int]] = []
    last = -1
    for start in range(len(hashes) - window + 1):
        best = start
        for j in range(start, start + window):
            if hashes[j] <= hashes[best]:
                best = j
        if best != last:
            out.append((hashes[best], best))
            last = best
    return out
