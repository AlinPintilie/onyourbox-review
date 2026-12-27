"""Score a run against injected ground truth.

Usage: python score.py <truth.json> <injected run.json> <clean run.json>

- recall: injected problems found (by kind + location anchor or reference number)
- negatives: injected correct passages that must NOT be flagged
- new findings: findings in the injected run that match no truth item and did not exist in the clean run
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path


def norm(s: str) -> str:
    return re.sub(r"\W+", " ", (s or "").lower()).strip()


def matches(f: dict, t: dict, ref_numbers: dict[int, int], kinds: list[str] | None = None) -> bool:
    if f["kind"] not in (kinds or t["kinds"]):
        return False
    if t.get("ref_number") is not None:
        idx = ref_numbers.get(t["ref_number"])
        return f.get("reference_index") == idx or any(e["source_id"] == f"ref:{idx}" for e in f.get("evidence", []))
    anchor = norm(t.get("anchor") or "")
    loc = norm((f.get("location") or {}).get("text", ""))
    if t.get("context"):  # short anchor (one word): the finding must sit at the injected place
        ctx = norm(t["context"])
        i = ctx.find(anchor)
        around = ctx[max(0, i - 8): i + len(anchor) + 8]
        return bool(loc) and anchor in loc and (loc in ctx or around in loc)
    return bool(anchor) and bool(loc) and (anchor[:30] in loc or loc[:30] in anchor)


def key(f: dict) -> tuple:
    return (f["kind"], norm((f.get("location") or {}).get("text", ""))[:80], f["title"])


def main(truth_path, run_path, clean_path):
    truth = json.loads(Path(truth_path).read_text())
    run = json.loads(Path(run_path).read_text())
    clean = json.loads(Path(clean_path).read_text())
    ref_numbers = {r["number"]: r["index"] for r in run["references"] if r["number"]}
    used = set()
    rows = []
    has_ai = bool(run.get("ai"))
    scored = [t for t in truth if t["layer"] == "L1" or has_ai]
    for t in scored:
        hits = [f for f in run["findings"] if matches(f, t, ref_numbers)]
        used.update(f["id"] for f in hits)
        used.update(f["id"] for f in run["findings"] if t.get("also_ok") and matches(f, t, ref_numbers, t["also_ok"]))
        ok = (not hits) if t.get("negative") else bool(hits)
        rows.append((f'{t["layer"]} {t["id"]}', "PASS" if ok else "FAIL", t["description"],
                     ", ".join(sorted({f'{f["kind"]}/{f["severity"]}' for f in hits})) or "—"))
    width = max(len(r[0]) for r in rows)
    for r in rows:
        print(f"{r[1]:4}  {r[0]:<{width}}  {r[2]}  [{r[3]}]")
    passed = sum(1 for r in rows if r[1] == "PASS")
    for layer in ("L1", "L3", "L4"):
        lr = [r for r in rows if r[0].startswith(layer)]
        if lr:
            print(f"{layer}: {sum(r[1] == 'PASS' for r in lr)}/{len(lr)} passed")
    deferred = [t["id"] for t in truth if t not in scored]
    if deferred:
        print(f"Not scored (run without AI): {', '.join(deferred)}")
    clean_keys = {key(f) for f in clean["findings"]}
    new = [f for f in run["findings"] if f["id"] not in used and key(f) not in clean_keys]
    # reviewer comments and editorial notes on edited text are expected to change: reported, not counted
    strict = [f for f in new if f["kind"] not in ("reviewer_comment", "editorial")]
    print(f"Unexpected new findings: {len(strict)}  (+{len(new) - len(strict)} new editorial/reviewer notes on edited text)")
    for f in sorted(new, key=lambda f: f["kind"] in ("reviewer_comment", "editorial")):
        mark = "   " if f in strict else " ~ "
        print(f"{mark}- {f['severity']:8} {f['kind']}: {f['title'][:70]}  «{(f.get('location') or {}).get('text', '')[:70]}»")
    print(f"Similarity: clean {clean['scores']['similarity_percent']}% -> injected {run['scores']['similarity_percent']}%")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
