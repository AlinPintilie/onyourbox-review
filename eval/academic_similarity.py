"""Real-article evaluation. No external network unless --live is supplied.

Start from the repository root with engine/.venv/bin/python eval/academic_similarity.py --live.
Only the public identifiers and fixed queries below are sent. Local test data stays in eval/data.
"""
from __future__ import annotations

import argparse
import json
import os
import xml.etree.ElementTree as ET
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from docx import Document
from jats_to_docx import convert, text

from review_engine.config import RunConfig
from review_engine.fetch.http import Net
from review_engine.fetch.scholarly import PMC_OA_BUCKET
from review_engine.library.store import SourceLibrary
from review_engine.review.pipeline import run
from review_engine.service import ReviewOptions, review

DATA = Path(__file__).parent / "data/live"
OUT = Path(__file__).parent / "runs/academic"
QUERIES = {
    'TITLE_ABS:"marine heatwaves" AND PUB_YEAR:2022': ['PMC9772210', 'PMC9314444', 'PMC9245663'],
    'TITLE_ABS:"urban heat island" AND PUB_YEAR:2024': ['PMC11932381', 'PMC10824433', 'PMC11479025'],
    'TITLE_ABS:"gut microbiota" AND PUB_YEAR:2023': ['PMC10706635', 'PMC10779038', 'PMC10754835'],
}
ARTICLES = [key for group in QUERIES.values() for key in group]


def download() -> None:
    net = Net(1, DATA / "public.sqlite")
    try:
        for key in ARTICLES:
            for ext in ["pdf", "xml"]:
                path = DATA / f"{key}.{ext}"
                if path.exists():
                    continue
                status, raw = net.get(f"{PMC_OA_BUCKET}/{key}.1/{key}.1.{ext}",
                                      purpose="public evaluation material", cache=False)
                if status != 200:
                    raise RuntimeError(f"{path.name} unavailable ({status})")
                path.write_bytes(raw)
    finally:
        net.close()


def check_live() -> list:
    rows = []
    queries = list(QUERIES.items()) + [
        ("https://doi.org/10.1371/journal.pone.0296743", ["PMC10824433"]),
        ('DOI:"10.1016/j.isci.2025.113920"', ["PMC12767184"]),
    ]
    for n, (terms, expected) in enumerate(queries):
        # A controlled collage, separate from the published papers. No bibliography or paper text
        # is sent in the manual search. Natural search rankings can change between runs.
        doc = Document()
        doc.add_heading("Controlled source recovery test", 0)
        doc.add_heading("Passages", 1)
        for key in expected:
            if key in ARTICLES:
                root = ET.parse(DATA / f"{key}.xml")
                doc.add_paragraph(text(root.find(".//article-meta/abstract")) or text(root.find("body/p")))
            else:
                doc.add_paragraph("This document is used to verify the identity of the downloaded article.")
        out = OUT / f"discovery-{n}"
        out.mkdir(parents=True, exist_ok=True)
        path = out / "probe.docx"
        doc.save(path)
        # Keep links to the source files usable while making every search a fresh request.
        library = Path(mkdtemp(dir=out, prefix="library-"))
        opts = ReviewOptions(paper=str(path), library=str(library), privacy=2, search_terms=terms, ai=False)
        summary = review(opts, out)
        result = json.loads((out / "run.json").read_text())
        hits = {s["file"].split(".")[0]: s["matched_words"] for s in result["sources"]}
        keys = [r["url"].split("/")[-1] for r in result["network_log"] if r["purpose"] == "download open-access PDF"]
        assert any(r["purpose"] == "manual Europe PMC keyword search" and r["status"] == 200 and not r["cached"]
                   and "?" not in r["url"] for r in result["network_log"])
        row = dict(query=terms, expected=expected, matched_words=hits, files=keys, discovery=summary["discovery"])
        if len(expected) == 1:  # Stable DOI probes, unlike keyword rankings.
            key = expected[0]
            assert list(hits) == [key] and len(keys) == 1 and keys[0].startswith(f"{key}."), row
            assert (hits[key] > 0) == (key in ARTICLES), row
        print(row, flush=True)
        rows.append(row)
    return rows


def compare(tmp: Path) -> list:
    cfg = RunConfig(privacy_level=0, library_dir=tmp / "offline")
    lib = SourceLibrary(cfg.library_dir)
    try:
        for key in ARTICLES:
            lib.add_file(DATA / f"{key}.pdf")
    finally:
        lib.close()
    rows = []
    for key in ARTICLES:
        root = ET.parse(DATA / f"{key}.xml")
        doi = root.findtext(".//article-meta/article-id[@pub-id-type='doi']")
        count = len(root.findall(".//ref-list/ref"))
        pdf = run(DATA / f"{key}.pdf", None, cfg, all_library=True)
        # Positive control: conversion deliberately omits DOI and authors to measure overlap
        # against the corresponding PDF. Do not interpret that overlap as misconduct.
        path = tmp / f"{key}.docx"
        convert(str(DATA / f"{key}.xml"), str(path))
        docx = run(path, None, cfg, all_library=True)
        matched = next((s["matched_words"] for s in docx.sources if s["file"] == f"{key}.pdf"), 0)
        row = dict(article=key, doi=doi, doi_detected=pdf.manifest["paper_doi"], refs=count,
                   parsed_refs=len(pdf.references), other_pdf_words=pdf.scores["matched_words"],
                   recovered=matched, total=docx.scores["body_words"],
                   coverage=round(100 * matched / max(1, docx.scores["body_words"]), 2))
        assert not pdf.network_log and not docx.network_log
        assert pdf.scores["source_count"] == len(ARTICLES) - 1
        assert doi and row["doi_detected"] == doi and count == row["parsed_refs"], row
        assert row["coverage"] >= 80, row
        rows.append(row)
        print(row, flush=True)
    return rows


def translations(tmp: Path, cases: Path) -> dict:
    """Run local translations and independent controls against the same nine PDFs."""
    from review_engine.config import LLMConfig
    from review_engine.local.runtime import serving

    examples = json.loads(cases.read_text())
    doc = Document()
    doc.add_heading("Test de traducere", 0)
    doc.add_heading("Observații", 1)
    for passage in examples.values():
        doc.add_paragraph(passage)
    paper = tmp / "translation.docx"
    doc.save(paper)
    with serving(LLMConfig(source="builtin", model="qwen3.5-4b", embed_model="bge-m3")) as model:
        cfg = RunConfig(privacy_level=0, library_dir=tmp / "offline", llm=model)
        result = run(paper, None, cfg, all_library=True, ai_tasks={"paraphrase"})
    assert not result.network_log and result.ai and not result.ai["errors"], result.ai
    assert result.scores["source_count"] == len(ARTICLES)
    flags = {}
    for i, key in enumerate(examples, 2):
        paragraph = result.document.paragraphs[i]
        assert paragraph.text == examples[key]
        flags[key] = [(f.kind, f.evidence[0].label) for f in result.findings
                      if f.origin == "ai" and f.location.paragraph_id == paragraph.id]
        print(key, flags[key], flush=True)
    return flags


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Download public material and test Europe PMC with fresh caches")
    parser.add_argument("--translations", type=Path, help="Local JSON mapping PMC IDs and control labels to Romanian sentences")
    args = parser.parse_args()
    DATA.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as work:
        os.environ["ONYOURBOX_REVIEW_HOME"] = work
        if args.live:
            download()
            live = check_live()
            (OUT / "live.json").write_text(json.dumps(live, indent=2))
        rows = compare(Path(work))
        (OUT / "comparison.json").write_text(json.dumps(rows, indent=2))
        if args.translations:
            flags = translations(Path(work), args.translations)
            (OUT / "translation.json").write_text(json.dumps(flags, indent=2))
