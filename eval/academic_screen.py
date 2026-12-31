"""Offline screening of a local PDF cohort with separate retraction controls.

Each accepted PDF in eval/data/extended/papers has a same-name JSON manifest
with id, lang, domain, title, landing and url. Never use an existing personal
library. Notices and retracted texts are excluded from the reference index.
"""
from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from review_engine.config import RunConfig
from review_engine.library.store import SourceLibrary
from review_engine.report.html import write_report
from review_engine.review.pipeline import run

DATA = Path(__file__).resolve().parent / "data/extended"
OUT = Path(__file__).resolve().parent / "runs/extended"
CONTROLS = {
    "PMC2859575": ("PMC1149493", "PMC3912550"),
    "PMC3705681": ("Brazil2006", "PMC6366288"),
    "PMC6302895": ("AJCS2014", "PMC6601360"),
    "economy2022": ("monitoring", "ANACEC-8-2023-page-14"),
}


def screen(paper: Path, cfg: RunConfig, dest: Path, count: int, control=False):
    result = run(paper, None, cfg, all_library=control)
    assert not result.network_log and result.scores["source_count"] == count, paper.name
    assert all(s["sha"] != result.document.sha256 for s in result.sources)
    hits = []
    for src in result.sources:
        if not src["matched_words"]:
            continue
        spans = []
        for m in result.matches:
            if m["source_sha"] != src["sha"] or m["excluded"]:
                continue
            p = result.document.paragraph(m["paragraph_id"])
            spans.append(dict(page=p.page, source_page=m["page"], section=p.section, paragraph=p.id,
                              words=m["words"], ratio=m["ratio"], start=m["p_start"], end=m["p_end"]))
        hits.append(dict(source=Path(src["file"]).stem, words=src["matched_words"],
                         percent=src["percent"], reference=src["reference_index"], spans=spans))
    summary = dict(id=paper.stem, lang=result.document.language, doi=result.manifest["paper_doi"],
                   **result.scores, hits=hits)
    if control:
        original, notice = CONTROLS[paper.stem]
        summary.update(expected=original, notice=notice,
                       rank=next((i for i, h in enumerate(hits, 1) if h["source"] == original), None))
        directory = dest / paper.stem
        directory.mkdir(exist_ok=True)
        (directory / "run.json").write_text(result.model_dump_json())
        write_report(result, directory / "report.html", cfg.library_dir)
    print(paper.stem, summary["lang"], summary["body_words"], summary["matched_words"],
          [(s["source"], s["words"]) for s in hits[:2]], flush=True)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--controls-only", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    papers = sorted((DATA / "papers").glob("*.json"))
    manifest = [json.loads(p.read_text()) for p in papers]
    assert papers and all(row["id"] == p.stem for row, p in zip(manifest, papers))
    print(Counter(row["domain"] for row in manifest), flush=True)
    with TemporaryDirectory() as work:
        os.environ["ONYOURBOX_REVIEW_HOME"] = work
        cfg = RunConfig(privacy_level=0, library_dir=DATA / "screen-index")
        lib = SourceLibrary(cfg.library_dir)
        try:
            records = [lib.add_file(p.with_suffix(".pdf")) for p in papers]
            originals = [lib.add_file(DATA / "cases" / f"{key}.pdf") for key, _ in CONTROLS.values()]
            assert len({r.sha for r in records + originals}) == len(lib.all()) == len(records) + len(originals)
            for item, rec in zip(manifest, records):
                item.update(sha256=rec.sha, source_language=rec.lang)
        finally:
            lib.close()
        (args.out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False))
        controls = [screen(DATA / "cases" / (key + (".docx" if key.startswith("PMC") else ".pdf")),
                           cfg, args.out, len(papers) + len(originals), True)
                    for key in CONTROLS]
        (args.out / "controls.json").write_text(json.dumps(controls, ensure_ascii=False, indent=2))
        if not args.controls_only:
            cfg = cfg.model_copy(update={"library_ids": [r.sha for r in records]})
            with (args.out / "screen.jsonl").open("w") as stream:
                for p in sorted(papers, key=lambda x: (not x.name.startswith("SUM"), x.name)):
                    row = screen(p.with_suffix(".pdf"), cfg, args.out, len(papers) - 1)
                    print(json.dumps(row, ensure_ascii=False), file=stream, flush=True)


if __name__ == "__main__":
    main()
