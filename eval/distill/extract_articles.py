"""Extract the articles Claude reads to write training examples (DESIGN §17g, step 1).

Usage: python extract_articles.py <pdf folder> [out dir]   (default out: eval/data/distill/articles)

Every PDF is read with the engine's own PDF reader, in parallel, at most 5 minutes per file; duplicates (same
file hash or same title) are skipped. For each article one JSON file: id, file, title, language, body
paragraphs (with section), and the ~90-word passages the engine would retrieve from it as a source (same page
text and chunking as the source library and ``ai/index.py``), each with an id ``c<n>`` and a page.
Only PDFs are read: the user's own manuscript and its reference list (DOCX) are never part of the corpus.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine" / "src"))


def one(pdf: str, out: str) -> None:
    """Child process: read one PDF and write its JSON (without an id)."""
    from review_engine.ai.index import make_chunks
    from review_engine.config import Profile
    from review_engine.ingest.loader import load_document
    from review_engine.ingest.pdf import read_pages
    from review_engine.library.store import SourceText
    from review_engine.model import ParagraphKind

    path = Path(pdf)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    pages = read_pages(path)
    starts, pos = [], 0
    for p in pages:  # as SourceLibrary.text()
        starts.append(pos)
        pos += len(p) + 2
    st = SourceText(sha, "\n\n".join(pages), starts, True)
    chunks = make_chunks(sha, st.text, st.page_of)
    doc = load_document(path, Profile(id="generic", title="scientific paper"))
    paras = [{"section": p.section or "", "text": p.text} for p in doc.paragraphs
             if p.kind == ParagraphKind.body and len(p.text.split()) >= 30]
    Path(out).write_text(json.dumps({
        "file": path.name, "sha": sha, "title": re.sub(r"\s+", " ", doc.title or "").strip(), "lang": doc.language,
        "paragraphs": paras, "chunks": [{"id": f"c{i}", "page": c.page, "text": c.text} for i, c in enumerate(chunks)],
    }, ensure_ascii=False, indent=1))


def main(folder: str, out: str = str(ROOT / "eval/data/distill/articles")) -> None:
    out_dir = Path(out)
    tmp = out_dir / "_tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    pdfs = sorted(Path(folder).glob("*.pdf"))

    def run(i_pdf):
        i, pdf = i_pdf
        dest = tmp / f"{i:04d}.json"
        if dest.exists():
            return
        try:
            subprocess.run([sys.executable, __file__, "--one", str(pdf), str(dest)], timeout=300,
                           capture_output=True, check=True)
        except subprocess.TimeoutExpired:
            print(f"timeout {pdf.name}", flush=True)
        except subprocess.CalledProcessError as e:
            print(f"failed {pdf.name}: {e.stderr.decode()[-200:]}", flush=True)

    with ThreadPoolExecutor(6) as ex:
        list(ex.map(run, enumerate(pdfs)))

    seen_sha, seen_title, n = set(), set(), 0
    for f in sorted(tmp.glob("*.json")):
        d = json.loads(f.read_text())
        key = re.sub(r"\W+", "", d["title"].lower())[:80]
        words = sum(len(p["text"].split()) for p in d["paragraphs"])
        if d["sha"] in seen_sha or (key and key in seen_title):
            print(f"skip duplicate {d['file']}")
            continue
        seen_sha.add(d["sha"])
        seen_title.add(key)
        if words < 1200 or len(d["chunks"]) < 10:
            print(f"skip {d['file']}: too little body text ({words} words, {len(d['chunks'])} passages)")
            continue
        n += 1
        aid = f"A{n:03d}"
        (out_dir / f"{aid}.json").write_text(json.dumps({"id": aid, **d}, ensure_ascii=False, indent=1))
        print(f"{aid} {d['file'][:48]:48s} {len(d['paragraphs']):3d} paragraphs {len(d['chunks']):3d} passages  {d['title'][:60]}")
    print(f"{n} articles -> {out_dir}")


if __name__ == "__main__":
    if sys.argv[1] == "--one":
        one(sys.argv[2], sys.argv[3])
    else:
        main(*sys.argv[1:])
