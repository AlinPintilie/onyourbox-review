"""Compare the AI layer of a run with a reference run of the same paper (usually a larger model).

Usage: python compare_models.py <reference run.json> <candidate run.json> [<candidate run.json> ...]

Reports, per candidate:
- claim checks: share of cited statements given the same verdict class (ok / problem / no source), and how
  many of the reference's problem statements the candidate also flags (recall) and how many extra it flags
- paraphrase: agreement on the sentences both runs sent to the model
- AI findings: overlap with the reference by (kind, location)
- failed calls and time
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

OK = {"supported"}
PROBLEM = {"partially_supported", "not_supported", "contradicted", "not_found", "unverified_quote"}
AI_KINDS = re.compile(r"^(claim_|paraphrase_|translation_|reviewer_comment|editorial)")


def norm(s: str) -> str:
    return re.sub(r"\W+", " ", (s or "").lower()).strip()


def cls(v: str | None) -> str:
    if v in OK:
        return "ok"
    if v in PROBLEM:
        return "problem"
    return "other"


def claims(run: dict) -> dict[str, str]:
    return {norm(c["text"])[:160]: c.get("verdict") for c in (run.get("ai") or {}).get("claims", [])}


def ai_findings(run: dict, kind_re: str) -> set[tuple]:
    return {(f["kind"], norm((f.get("location") or {}).get("text", ""))[:60])
            for f in run["findings"] if re.match(kind_re, f["kind"])}


def pct(a: int, b: int) -> str:
    return f"{100 * a / b:.0f}% ({a}/{b})" if b else "—"


def compare(ref: dict, cand: dict) -> dict:
    rc, cc = claims(ref), claims(cand)
    both = [k for k in rc if k in cc and cls(rc[k]) != "other" and cls(cc[k]) != "other"]
    same = sum(cls(rc[k]) == cls(cc[k]) for k in both)
    ref_prob = [k for k in both if cls(rc[k]) == "problem"]
    hit = sum(cls(cc[k]) == "problem" for k in ref_prob)
    extra = sum(cls(cc[k]) == "problem" and cls(rc[k]) == "ok" for k in both)
    out = {"claims_same": pct(same, len(both)), "problems_found": pct(hit, len(ref_prob)), "extra_problems": extra}
    for name, kr in (("claim findings", r"^claim_"), ("paraphrase/translation", r"^(paraphrase|translation)_"),
                     ("editorial", r"^editorial$")):
        a, b = ai_findings(ref, kr), ai_findings(cand, kr)
        out[name] = f"{len(b)} vs {len(a)}, shared {len(a & b)}"
    ai = cand.get("ai") or {}
    out["reviewer comments"] = sum(f["kind"] == "reviewer_comment" for f in cand["findings"])
    out["failed calls"] = f'{ai.get("failed", "?")}/{ai.get("calls", "?")}'
    out["AI seconds"] = ai.get("seconds")
    return out


def main(ref_path: str, *cand_paths: str) -> None:
    ref = json.loads(Path(ref_path).read_text())
    print(f"reference: {ref['ai']['model']}  ({ref_path})")
    for p in cand_paths:
        cand = json.loads(Path(p).read_text())
        print(f"\n== {cand.get('ai', {}).get('model')}  ({p})")
        for k, v in compare(ref, cand).items():
            print(f"  {k:24} {v}")


if __name__ == "__main__":
    main(*sys.argv[1:])
