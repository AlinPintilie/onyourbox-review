"""Turn the examples Claude wrote from the articles into the engine's exact prompts (DESIGN §17g, step 1).

Usage: python render_examples.py [raw dir] [articles dir] [out capture dir]
  defaults: eval/data/distill/claude/raw  eval/data/distill/articles  eval/data/distill/claude/capture

Input: raw/<article id>.jsonl, written while reading the article. First line {"task": "meta", "label": "Kundi 2026"};
then one example per line:
  {"task": "claim_support", "claim": "... [7].", "context": "", "passages": ["c12", "c13"], "answer": {...}}
  {"task": "editorial", "lang": "en"|"ro", "paragraph": "...", "answer": {"issues": [...]}}
  {"task": "paraphrase", "lang": "en"|"ro", "paper": "...", "source": ["c40"], "answer": {"verdict": ..., "explanation": ...}}
  {"task": "uncited_claims", "lang": "en"|"ro", "section": "...", "paragraph": "...", "answer": {"claims": [...]}}
Passages are the article's own ~90-word chunks (ids from articles/<id>.json), so prompts look exactly like the ones
the engine builds. The prompts are rendered with the engine's templates; the output has the same format as
ONYOURBOX_REVIEW_CAPTURE files, so build_dataset.py filters, orders and splits them like any teacher's answers.

Also adds "wrong citation" examples automatically: a claim written for one article shown with passages of an
unrelated open-access paper (eval/data/distill/library) → evidence "", same_topic false, verdict not_found.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine" / "src"))
from review_engine.ai import prompts  # noqa: E402
from review_engine.ai.index import make_chunks  # noqa: E402
from review_engine.library.store import SourceLibrary  # noqa: E402

SCHEMAS = json.loads((Path(__file__).parent / "schemas.json").read_text())
PROFILES = ["Original research article", "Medical narrative review", "Generic scientific paper",
            "Observational study: cohort, case-control, cross-sectional (STROBE)",
            "Systematic review / meta-analysis (PRISMA 2020)", "Randomised controlled trial (CONSORT)"]
MAX_ISSUES = 6  # tier medium
DIGIT = re.compile(r"\d")
CITE = re.compile(r"\[(\d+)")


def render(task: str, lang: str, profile: str, **kw) -> tuple[str, str, str]:
    pr = prompts.load(task, "en")
    system, user = pr.render(lang=lang, profile=profile, **kw)
    return system, user, pr.version


def record(task: str, system: str, user: str, answer: dict, article: str, licenses: list[str]) -> dict:
    key = hashlib.sha256(json.dumps([task, system, user], ensure_ascii=False).encode()).hexdigest()[:16]
    return {"tag": article, "task": task, "version": SCHEMAS[task]["version"], "key": key, "model": "claude",
            "fp": "claude", "system": system, "user": user, "schema": SCHEMAS[task]["schema"], "max_tokens": 900,
            "cached": False, "structured": True, "response": answer, "licenses": licenses}


def foreign_chunks() -> list[dict]:
    """Passages of unrelated open-access sources (other fields), for wrong-citation examples."""
    root = ROOT / "eval/data/distill/library"
    if not (root / "library.sqlite3").exists():
        return []
    lib = SourceLibrary(root)
    out = []
    for sha, title, meta in lib.db.execute("SELECT sha, title, meta FROM sources").fetchall():
        lic = (json.loads(meta or "{}").get("license") or "unknown")
        st = lib.text(sha)
        for c in make_chunks(sha, st.text, st.page_of)[5:25]:
            out.append({"title": (title or "").strip(), "page": c.page, "text": c.text, "license": lic, "sha": sha})
    return out


def main(raw_dir: str = str(ROOT / "eval/data/distill/claude/raw"),
         art_dir: str = str(ROOT / "eval/data/distill/articles"),
         out_dir: str = str(ROOT / "eval/data/distill/claude/capture")) -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    foreign = foreign_chunks()
    # the same paper saved twice under different file names: one split group (no leak between train and validation)
    canon, by_text = {}, {}
    for f in sorted(Path(art_dir).glob("A*.json")):
        d = json.loads(f.read_text())
        t = "".join(" ".join(c["text"] for c in d["chunks"][2:12]).lower().split())[:3000]
        canon[d["id"]] = by_text.setdefault(hashlib.md5(t.encode()).hexdigest(), d["id"])
    rnd = random.Random(7)
    total, problems = 0, 0
    for raw in sorted(Path(raw_dir).glob("*.jsonl")):
        aid = raw.stem
        art = json.loads((Path(art_dir) / f"{aid}.json").read_text())
        chunks = {c["id"]: c for c in art["chunks"]}
        lic = ["publisher-pdf"]  # Test/ARTICOLE: the user's own copies, licence not recorded
        label_name = art["title"][:40]
        recs = []
        group = canon.get(aid, aid)
        for n, line in enumerate(raw.read_text(encoding="utf-8").split("\n"), 1):
            if not line.strip():
                continue
            try:
                ex = json.loads(line)
            except json.JSONDecodeError as e:
                print(f"{aid}:{n}: bad JSON ({e})")
                problems += 1
                continue
            task, lang = ex.get("task"), ex.get("lang", "en")
            profile = rnd.choice(PROFILES)
            try:
                if task == "meta":
                    label_name = ex.get("label") or label_name
                    continue
                if task == "claim_support":
                    m = CITE.search(ex["claim"])
                    label = f"[{m.group(1) if m else 1}] {label_name}"
                    ps = [{"id": f"P{i + 1}", "label": label, "title": art["title"], "page": chunks[c]["page"],
                           "text": chunks[c]["text"]} for i, c in enumerate(ex["passages"])]
                    s, u, _ = render(task, lang, profile, claim=ex["claim"], context=ex.get("context", ""), passages=ps)
                    recs.append(record(task, s, u, ex["answer"], group, lic))
                    # the same claim against an unrelated source: a wrong citation
                    if foreign and ex["answer"].get("verdict") == "supported" and rnd.random() < 0.5:
                        fs = rnd.sample(foreign, k=min(3, len(foreign)))
                        fl = f"[{m.group(1) if m else 1}] {fs[0]['title'][:30]}"
                        ps = [{"id": f"P{i + 1}", "label": fl, "title": fs[0]["title"], "page": f["page"],
                               "text": f["text"]} for i, f in enumerate(fs)]
                        s, u, _ = render(task, lang, profile, claim=ex["claim"], context=ex.get("context", ""), passages=ps)
                        ans = {"evidence_quote": "", "same_topic": False, "verdict": "not_found",
                               "numbers": "consistent" if DIGIT.search(CITE.sub("", ex["claim"])) else "not_applicable",
                               "number_issue": "",
                               "explanation": "The cited source is about a different subject and does not address this statement."}
                        recs.append(record(task, s, u, ans, group, sorted({f["license"] for f in fs})))
                elif task == "editorial":
                    s, u, _ = render(task, lang, profile, paragraph=ex["paragraph"], max_issues=MAX_ISSUES)
                    recs.append(record(task, s, u, ex["answer"], group, lic))
                elif task == "paraphrase":
                    src = " … ".join(chunks[c]["text"] for c in ex["source"])
                    s, u, _ = render(task, lang, profile, paper=ex["paper"], source=src, source_label=f"[1] {label_name}")
                    recs.append(record(task, s, u, ex["answer"], group, lic))
                elif task == "uncited_claims":
                    s, u, _ = render(task, lang, profile, section=ex.get("section") or "-", paragraph=ex["paragraph"])
                    recs.append(record(task, s, u, ex["answer"], group, lic))
                else:
                    print(f"{aid}:{n}: unknown task {task!r}")
                    problems += 1
            except (KeyError, TypeError) as e:
                print(f"{aid}:{n}: {task}: missing {e}")
                problems += 1
        (out / f"{aid}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs), encoding="utf-8")
        total += len(recs)
    print(f"{total} examples rendered, {problems} lines with problems -> {out}")


if __name__ == "__main__":
    main(*sys.argv[1:])
