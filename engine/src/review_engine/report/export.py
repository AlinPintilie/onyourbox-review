"""Shareable export of a finished review: one .zip with the report, the annotated copy and the source PDFs.

Only sources the archive may legally carry are included: open-access articles the app downloaded whose
licence allows sharing copies (Creative Commons, public domain). The user's own PDFs, web pages and anything
else are listed by DOI or web address instead, so sharing a review never redistributes a publisher's copyrighted PDF.
The report inside links the included sources by relative path (sources/<sha>.pdf), so the links work on any
computer once the archive is unpacked.
"""

from __future__ import annotations

import tempfile
import zipfile
from pathlib import Path

from ..config import default_home
from ..review.pipeline import RunResult
from .html import write_report

README = """Review of: {title}
Created by OnYourBox Paper Review on {created}.

  report.html   the full report: open it in any web browser (no installation needed)
  {annotated}
                the paper with the findings as comments{sources_line}

The report points to passages worth checking. It is not a verdict of plagiarism or misconduct:
every finding needs a human reading of the paper and the source.
This archive contains the full text of the paper{and_sources}; share it only with people allowed to read it.
{source_list}{linked_list}"""


def shareable(s: dict) -> bool:
    """May this source's PDF go into a shared archive? Open-access copies under an open licence only."""
    lic = (s.get("license") or "").strip().lower()
    return s.get("origin") == "fetched" and (lic.startswith("cc") or lic in ("public domain", "pd"))


def _listed(result: RunResult, files: Path) -> list[dict]:
    """Sources a shared archive mentions: PDFs in the library and web pages (listed by address, never included:
    a downloaded web page stays with its site)."""
    return list({s["sha"]: s for s in result.sources
                 if s.get("origin") != "prior" and ((files / f"{s['sha']}.pdf").is_file() or s.get("url"))}.values())


def share_counts(run_dir: Path, library_dir: Path | None = None) -> dict:
    """{"open": PDFs a shared archive would include, "linked": other sources, listed by DOI or name}."""
    result = RunResult.model_validate_json((Path(run_dir) / "run.json").read_text(encoding="utf-8"))
    files = Path(library_dir or default_home() / "library") / "files"
    have = _listed(result, files)
    n = sum(1 for s in have if shareable(s) and (files / f"{s['sha']}.pdf").is_file())
    return {"open": n, "linked": len(have) - n}


def export_run(run_dir: Path, library_dir: Path | None = None, include_sources: bool = True) -> dict:
    """Write ``<run_dir>/<paper>-review.zip``; returns {file, bytes, sources, linked}."""
    run_dir = Path(run_dir)
    result = RunResult.model_validate_json((run_dir / "run.json").read_text(encoding="utf-8"))
    files = Path(library_dir or default_home() / "library") / "files"
    stem = Path(result.document.path).stem
    comments = run_dir / "author-view" if (run_dir / "author-view" / "summary.json").exists() else run_dir
    annotated = next((p for p in sorted(comments.glob("*.reviewed.*")) if p.suffix in (".docx", ".pdf")), None)
    have = _listed(result, files)
    pdfs = [s for s in have if shareable(s) and (files / f"{s['sha']}.pdf").is_file()] if include_sources else []
    linked = [s for s in have if s not in pdfs] if include_sources else []

    dest = run_dir / f"{stem[:60]}-review{'' if pdfs else '-no-sources'}.zip"
    created = result.manifest.get("created")
    import datetime as dt

    when = dt.datetime.fromtimestamp(created).strftime("%Y-%m-%d %H:%M") if created else ""
    listing = "".join(f"  sources/{s['sha']}.pdf  {s.get('label') or ''} — {s.get('title') or s.get('file') or ''}"
                      f" ({s.get('license')})\n" for s in pdfs)
    other = "".join(f"  {s.get('label') or ''} — "
                    f"{'https://doi.org/' + s['doi'] if s.get('doi') else s.get('url') or s.get('title') or s.get('file') or ''}\n"
                    for s in linked)
    readme = README.format(
        title=result.document.title or stem, created=when,
        annotated=annotated.name if annotated else "(no annotated copy)",
        sources_line="\n  sources/      the source PDFs the report links to" if pdfs else "",
        and_sources=" and of its sources" if pdfs else "",
        source_list=f"\nOpen-access source files (shared under their open licence):\n{listing}" if pdfs else "",
        linked_list=f"\nOther sources (not included; copyright stays with their publishers):\n{other}" if linked else "",
    )
    with tempfile.TemporaryDirectory() as tmp:
        report = write_report(result, Path(tmp) / "report.html", files.parent, pdf_base="sources",
                              source_links={s["sha"] for s in pdfs})
        part = dest.with_suffix(".zip.part")
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("README.txt", readme)
            z.write(report, "report.html")
            if annotated:
                z.write(annotated, annotated.name)
            for s in pdfs:
                z.write(files / f"{s['sha']}.pdf", f"sources/{s['sha']}.pdf", compress_type=zipfile.ZIP_STORED)
        part.replace(dest)
    return {"file": str(dest), "bytes": dest.stat().st_size, "sources": len(pdfs), "linked": len(linked)}
