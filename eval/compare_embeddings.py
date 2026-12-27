"""Compare embedding models on the paraphrase / translation pairs a reference run confirmed.

Usage: python compare_embeddings.py <reference run.json> <base url> <embedding model id> [...]

Positives: (paper passage, source passage) of every paraphrase/translation finding of the reference run.
Distractors: every other source passage the run quoted (paraphrase evidence and claim-check evidence).
Reports retrieval of the true source passage (recall@1, @3), the positive cosines (the engine's thresholds
were calibrated on bge-m3), and separation of positives from the hardest negatives (AUC).
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import httpx
import numpy as np


def embed(url: str, model: str, texts: list[str]) -> np.ndarray:
    out = []
    for i in range(0, len(texts), 16):
        r = httpx.post(f"{url.rstrip('/')}/embeddings", json={"model": model, "input": texts[i:i + 16]}, timeout=300)
        r.raise_for_status()
        out += [d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"])]
    v = np.array(out, dtype=np.float32)
    return v / np.linalg.norm(v, axis=1, keepdims=True)


def main(ref_path: str, url: str, *models: str) -> None:
    run = json.loads(Path(ref_path).read_text())
    pos = [(f["location"]["text"], f["evidence"][0]["text"], f["kind"]) for f in run["findings"]
           if f["kind"].startswith(("paraphrase", "translation")) and f.get("evidence")]
    pool = list(dict.fromkeys([p[1] for p in pos] + [c["evidence"] for c in run["ai"]["claims"] if c.get("evidence")]))
    print(f"{len(pos)} confirmed pairs ({sum(k.startswith('translation') for *_, k in pos)} translation), "
          f"{len(pool)} candidate source passages\n")
    print(f"{'model':40} {'R@1':>5} {'R@3':>5} {'pos cos (min/med)':>18} {'best neg (med)':>15} {'AUC':>5} {'transl. rank':>12} {'s':>5}")
    for m in models:
        t0 = time.time()
        q = embed(url, m, [p[0] for p in pos])
        d = embed(url, m, pool)
        sims = q @ d.T
        gold = np.array([pool.index(p[1]) for p in pos])
        ranks = np.array([(sims[i] > sims[i, g]).sum() + 1 for i, g in enumerate(gold)])
        pcos = sims[np.arange(len(pos)), gold]
        neg = sims.copy()
        neg[np.arange(len(pos)), gold] = -1
        bneg = neg.max(axis=1)
        auc = float(np.mean([[p > n for n in neg[neg > -1]] for p in pcos]))
        tr = [int(ranks[i]) for i, p in enumerate(pos) if p[2].startswith("translation")]
        print(f"{m:40} {np.mean(ranks == 1):5.2f} {np.mean(ranks <= 3):5.2f} "
              f"{pcos.min():8.3f}/{np.median(pcos):.3f} {np.median(bneg):15.3f} {auc:5.3f} {str(tr):>12} {time.time() - t0:5.1f}")


if __name__ == "__main__":
    main(*sys.argv[1:])
