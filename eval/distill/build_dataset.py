"""Build the training set for a small model from the teacher's captured answers (DESIGN §17g, step 1).

Usage: python build_dataset.py [capture dir] [out dir] [--valid PMC..,PMC..]
  defaults: eval/data/distill/capture  eval/data/distill/dataset

Reads the *.jsonl files written by ONYOURBOX_REVIEW_CAPTURE (one per paper) and keeps only answers the engine
itself would trust:
- the answer is coerced to the schema exactly as the engine does (``conform``); an invalid verdict drops it;
- every span the teacher quotes must be found in the text it was given (``locate``, as in the engine):
  claim_support evidence in the passages, editorial / uncited / critique spans in the paragraph or section.
  A list answer keeps its anchored items and drops the rest; a "supported"/"contradicted" verdict without an
  anchored evidence quote is dropped (the engine would not report it either);
- editorial "fixes" that change nothing are removed.
Keys are written in the schema's order (evidence before verdict, as the model is asked to answer), so the
student learns the same order constrained decoding gives it.

Output (chat format for mlx-lm): train.jsonl, valid.jsonl, each line {"messages": [system, user, assistant],
"meta": {...}}; stats.json with counts and label distributions before and after filtering, per task.
Train and validation are split by paper, never by call.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine" / "src"))
from review_engine.ai.stage import conform  # noqa: E402
from review_engine.ai.verify import locate  # noqa: E402

HOLDOUT = {"PMC11646158"}  # the evaluation paper
PASSAGE = re.compile(r"\n(?=\[P\d+\] )")  # each retrieved passage starts a line with its id, e.g. "[P2] [41] Park 2007"


def region(user: str, marker: str) -> str:
    """The part of the user message after ``marker`` (the text the spans must come from)."""
    i = user.find(marker)
    return user[i + len(marker):] if i >= 0 else user


def ordered(value, schema: dict):
    """Re-serialise an answer with object keys in schema order."""
    if schema.get("type") == "object" and isinstance(value, dict):
        props = schema.get("properties", {})
        out = {k: ordered(value[k], props[k]) for k in props if k in value}
        out.update({k: v for k, v in value.items() if k not in props})
        return out
    if schema.get("type") == "array" and isinstance(value, list):
        return [ordered(v, schema.get("items", {})) for v in value]
    return value


def anchored(span: str, text: str, min_score: float = 90.0) -> bool:
    return bool(span and span.strip()) and locate(span, text, min_score=min_score) is not None


def clean(rec: dict) -> tuple[dict | None, str]:
    """(answer to train on, or None) and a reason code for the statistics."""
    task, schema, user = rec["task"], rec["schema"], rec["user"]
    ans = conform(rec["response"], schema)
    if not isinstance(ans, dict):
        return None, "not_object"
    props = schema.get("properties", {})
    for k, sub in props.items():  # an enum the teacher got wrong makes the example useless
        if sub.get("enum") and k in schema.get("required", []) and ans.get(k) is None:
            return None, f"bad_{k}"

    if task == "claim_support":
        # each passage separately, as the engine does (_find_quote): overlapping windows repeat a sentence, which
        # would make a quote "ambiguous" in the joined text
        passages = [x for x in PASSAGE.split(region(user, "Passages from the cited source(s):")) if x.strip()]
        q = (ans.get("evidence_quote") or "").strip()
        why = "ok"
        if q and not any(anchored(q, ps, 92) for ps in passages):
            # a quote spliced from pieces ("… ...") teaches the wrong format: keep the longest piece that is verbatim
            parts = [x.strip(" .…") for x in re.split(r"\s*(?:\.\.\.|…)\s*", q) if len(x.strip(" .…")) > 20]
            found = [x for x in parts if any(anchored(x, ps, 92) for ps in passages)]
            if not found:
                return None, "evidence_not_found"
            ans["evidence_quote"] = max(found, key=len)
            why = "evidence_trimmed"
        if ans.get("verdict") in ("supported", "contradicted", "partially_supported") and not q:
            return None, "verdict_without_evidence"
        return ans, why

    if task == "editorial":
        para = region(user, "Paragraph:\n")
        issues = []
        for it in ans.get("issues") or []:
            span, rep = (it.get("span") or "").strip(), (it.get("replacement") or "").strip()
            if not anchored(span, para, 97) or rep == span:
                continue
            issues.append(it)
        dropped = len(ans.get("issues") or []) - len(issues)
        ans["issues"] = issues
        return ans, "ok" if not dropped else "ok_items_dropped"

    if task == "uncited_claims":
        para = region(user, "Paragraph:\n")
        claims = [c for c in ans.get("claims") or [] if anchored(c.get("sentence"), para, 95)
                  and not re.search(r"\[\d", c.get("sentence") or "")]
        dropped = len(ans.get("claims") or []) - len(claims)
        ans["claims"] = claims
        return ans, "ok" if not dropped else "ok_items_dropped"

    if task == "section_critique":
        text = region(user, "Section:")
        comments = [c for c in ans.get("comments") or [] if anchored(c.get("quote"), text, 95)]
        dropped = len(ans.get("comments") or []) - len(comments)
        ans["comments"] = comments
        return ans, "ok" if not dropped else "ok_items_dropped"

    # similarity_triage, paraphrase, reviewer_report, citation_link: enums already checked
    return ans, "ok"


def label(task: str, ans: dict | None) -> str:
    """A short label for the distribution tables."""
    if ans is None:
        return "-"
    if "verdict" in ans:
        return str(ans["verdict"])
    for k in ("issues", "claims", "comments"):
        if k in ans:
            n = len(ans[k])
            return f"{k}={min(n, 3)}{'+' if n > 3 else ''}"
    return "other"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("capture", nargs="?", default=str(ROOT / "eval/data/distill/capture"))
    ap.add_argument("out", nargs="?", default=str(ROOT / "eval/data/distill/dataset"))
    ap.add_argument("--valid", default="", help="comma-separated paper ids for validation (default: ~12%% at random, seed 7)")
    args = ap.parse_args()

    files = sorted(Path(args.capture).glob("*.jsonl"))
    papers = sorted({(json.loads(f.open(encoding="utf-8").readline() or "{}").get("tag") or f.stem) for f in files
                     if f.stat().st_size} - HOLDOUT)
    if args.valid:
        valid = set(args.valid.split(","))
    else:
        rnd = random.Random(7)
        valid = set(rnd.sample(papers, max(1, round(len(papers) * 0.12)))) if len(papers) > 1 else set()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    seen: set[str] = set()
    before: dict[str, Counter] = defaultdict(Counter)
    after: dict[str, Counter] = defaultdict(Counter)
    reasons: dict[str, Counter] = defaultdict(Counter)
    n = Counter()
    with open(out / "train.jsonl", "w", encoding="utf-8") as tr, open(out / "valid.jsonl", "w", encoding="utf-8") as va:
        for f in files:
            paper = f.stem
            if paper in HOLDOUT:
                continue
            # licence of every source this paper's review used, by its label ("[4] Gan 2017"); an example carries the
            # licences of the sources quoted in its prompt, so non-CC BY material can be filtered before release
            run = Path(args.capture).parent / "runs" / paper / "run.json"
            lic = {}
            if run.exists():
                lic = {s["label"]: s.get("license") or "unknown" for s in json.loads(run.read_text()).get("sources", [])}
            for line in f.read_text(encoding="utf-8").split("\n"):  # not splitlines(): passages may hold \x0c,
                if not line.strip():
                    continue
                rec = json.loads(line)
                if rec["key"] in seen:  # the same call captured twice (a resumed paper)
                    continue
                seen.add(rec["key"])
                task = rec["task"]
                paper = rec.get("tag") or f.stem  # the split group (duplicate copies of a paper share one)
                before[task][label(task, conform(rec["response"], rec["schema"]))] += 1
                ans, why = clean(rec)
                reasons[task][why] += 1
                if ans is None:
                    continue
                after[task][label(task, ans)] += 1
                split = "valid" if paper in valid else "train"
                n[(split, task)] += 1
                row = {"messages": [{"role": "system", "content": rec["system"]},
                                    {"role": "user", "content": rec["user"]},
                                    {"role": "assistant", "content": json.dumps(ordered(ans, rec["schema"]), ensure_ascii=False)}],
                       "meta": {"paper": paper, "task": task, "version": rec["version"], "key": rec["key"],
                                "teacher": rec["model"], "teacher_fp": rec["fp"], "schema": rec["schema"],
                                "source_licenses": rec.get("licenses") or sorted({v for k, v in lic.items() if k in rec["user"]})}}
                (va if split == "valid" else tr).write(json.dumps(row, ensure_ascii=False) + "\n")

    stats = {"papers": len(papers), "valid_papers": sorted(valid),
             "examples": {s: sum(v for (sp, _), v in n.items() if sp == s) for s in ("train", "valid")},
             "by_task": {t: {"train": n[("train", t)], "valid": n[("valid", t)], "filter": dict(reasons[t]),
                             "labels_before": dict(before[t]), "labels_after": dict(after[t])} for t in sorted(before)}}
    (out / "stats.json").write_text(json.dumps(stats, indent=1, ensure_ascii=False))
    print(f"{stats['papers']} papers ({len(valid)} validation): {stats['examples']['train']} train, "
          f"{stats['examples']['valid']} valid examples")
    for t, d in stats["by_task"].items():
        kept = d["train"] + d["valid"]
        total = sum(d["filter"].values())
        print(f"  {t:18s} kept {kept:4d}/{total:<4d}  before {dict(sorted(d['labels_before'].items()))}")
        print(f"  {'':18s}                after  {dict(sorted(d['labels_after'].items()))}  drop {dict(d['filter'])}")


if __name__ == "__main__":
    main()
