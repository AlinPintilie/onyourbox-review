"""Harder embedding comparison: find the true source passage among every chunk of every source of the run.

Usage: python compare_embeddings_hard.py <reference run.json> <library dir> <base url> <model>[|prefix] [...]

Queries: paper passages of the reference run's confirmed paraphrase / translation findings.
Pool: ~90-word chunks of all source PDFs of the run (thousands). A retrieved chunk counts as the true
source when it shares at least half of the evidence passage's words.
False alarms: 200 ordinary body sentences of the paper (not in a finding). We set the threshold that keeps
90% of true pairs and count how many ordinary sentences score above it against any chunk (lower = better).
"""

from __future__ import annotations

import json
import random
import re
import sqlite3
import sys
import time
from pathlib import Path

import httpx
import numpy as np

WORD = re.compile(r"\w+", re.U)


def words(t: str) -> list[str]:
    return WORD.findall(t.lower())


def chunks(text: str, size: int = 90, step: int = 45) -> list[str]:
    w = text.split()
    return [" ".join(w[i:i + size]) for i in range(0, max(1, len(w) - size // 2), step)]


def embed(url: str, model: str, texts: list[str], prefix: str) -> np.ndarray:
    out = []
    with httpx.Client(timeout=600) as c:
        for i in range(0, len(texts), 32):
            r = c.post(f"{url.rstrip('/')}/embeddings", json={"model": model, "input": [prefix + t for t in texts[i:i + 32]]})
            r.raise_for_status()
            out += [d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"])]
    v = np.array(out, dtype=np.float32)
    return v / np.linalg.norm(v, axis=1, keepdims=True)


def main(ref_path: str, lib: str, url: str, *specs: str) -> None:
    run = json.loads(Path(ref_path).read_text())
    db = sqlite3.connect(Path(lib) / "library.sqlite3")
    pool = []
    for s in run["sources"]:
        text = " ".join(t for (t,) in db.execute("SELECT text FROM pages WHERE sha=? ORDER BY page", (s["sha"],)))
        pool += chunks(text)
    pos = [(f["location"]["text"], f["evidence"][0]["text"]) for f in run["findings"]
           if f["kind"].startswith(("paraphrase", "translation")) and f.get("evidence")]
    gold = []
    for _, ev in pos:
        ew = set(words(ev))
        gold.append({i for i, c in enumerate(pool) if len(ew & set(words(c))) >= 0.5 * len(ew)})
    keep = [i for i, g in enumerate(gold) if g]
    pos, gold = [pos[i] for i in keep], [gold[i] for i in keep]
    used = {p[0] for p in pos}
    sents = [s for p in run["document"]["paragraphs"] if p.get("kind") == "body"
             for s in re.split(r"(?<=[.!?])\s+", p["text"]) if len(s.split()) >= 12 and s not in used]
    random.Random(7).shuffle(sents)
    sents = sents[:200]
    print(f"{len(pos)} true pairs, {len(pool)} source chunks, {len(sents)} ordinary sentences\n")
    print(f"{'model':38} {'R@1':>5} {'R@5':>5} {'R@20':>5} {'pos cos med':>11} {'false alarms @90% recall':>25} {'min':>5}")
    for spec in specs:
        model, _, prefix = spec.partition("|")
        t0 = time.time()
        P = embed(url, model, pool, prefix)
        Q = embed(url, model, [p[0] for p in pos], prefix)
        S = embed(url, model, sents, prefix)
        sims = Q @ P.T
        order = np.argsort(-sims, axis=1)
        rank = [next(r for r, j in enumerate(order[i]) if j in gold[i]) + 1 for i in range(len(pos))]
        best_gold = np.array([max(sims[i, j] for j in gold[i]) for i in range(len(pos))])
        thr = np.percentile(best_gold, 10)
        fa = int(((S @ P.T).max(axis=1) >= thr).sum())
        r = np.array(rank)
        print(f"{spec[:38]:38} {np.mean(r == 1):5.2f} {np.mean(r <= 5):5.2f} {np.mean(r <= 20):5.2f} "
              f"{np.median(best_gold):11.3f} {fa:>18}/{len(sents)} (thr {thr:.2f}) {(time.time() - t0) / 60:5.1f}")


if __name__ == "__main__":
    main(*sys.argv[1:])
