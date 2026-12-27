"""Annotated copy of the reviewed paper in its own format.

DOCX -> Word comments anchored on the exact span (runs are split at the finding offsets).
PDF  -> highlight annotations with the comment as pop-up text.
The original file is never modified.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path

from ..model import Document
from ..review.findings import SEVERITY_ORDER, Finding, Severity

AUTHOR, INITIALS = "OnYourBox Paper Review", "OYB"


_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def comment_text(f: Finding) -> str:
    """Comment body; control characters (common in PDF-extracted source text) are removed for XML."""
    return _CTRL.sub("", _comment_text(f))


def _comment_text(f: Finding) -> str:
    who = "AI" if f.origin == "ai" else "check"
    lines = [f"[{f.severity.value.upper()}] {f.title}", f.message.strip()]
    if f.suggestion:
        lines.append(f"Suggestion: {f.suggestion}")
    if f.kind == "editorial" and (check := f.data.get("verification")):
        lines.append(f"{check['status'].capitalize()} — {check['reason']}")
        for item in check.get("alternatives", [check]):
            if item.get("label"):
                page = f", p. {item['page']}" if item.get("page") else ""
                lines.append(f"{item['label']}{page}")
                if item.get("quote"):
                    lines.append(f"“{_clip(item['quote'], 300)}”")
                if item.get("url"):
                    lines.append(item["url"])
    if f.ai and f.ai.get("explanation") and f.origin != "ai":
        lines.append(f"AI assessment: {f.ai['explanation']}")
    if f.evidence and f.evidence[0].text and f.kind not in ("editorial",):
        ev = f.evidence[0]
        page = f", p. {ev.page}" if ev.page else ""
        lines.append(f"Source ({ev.label}{page}): “{_clip(ev.text, 300)}”")
    tag = f"{who}, {f.layer}" + (f", confidence {f.confidence:.0%}" if f.origin == "ai" and f.kind != "editorial" else "")
    lines.append(f"— OnYourBox Paper Review ({tag}) #{f.id}")
    return "\n".join(x for x in lines if x)


def _clip(s: str, n: int) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _selected(findings: list[Finding], min_severity: Severity) -> list[Finding]:
    return [f for f in findings if SEVERITY_ORDER[f.severity] <= SEVERITY_ORDER[min_severity]]


def _anchor(doc: Document, f: Finding) -> tuple[str, int, int] | None:
    """(paragraph id, start, end) to attach the comment to."""
    if f.location:
        return f.location.paragraph_id, f.location.start, f.location.end
    if f.reference_index is not None:
        ref = next((r for r in doc.references if r.index == f.reference_index), None)
        if ref and ref.paragraph_id:
            p = doc.paragraph(ref.paragraph_id)
            return p.id, 0, min(len(p.text), 80)
    return None


# ---- DOCX ----------------------------------------------------------------------------------------
def _docx_blocks(d):
    """Docx paragraphs in the same order/numbering as docx_reader.read_blocks (None for table rows)."""
    from docx.table import Table

    from ..ingest.docx_reader import _iter_block_items, _paragraph_text

    out = []
    for item in _iter_block_items(d):
        if isinstance(item, Table):
            for row in item.rows:
                if any(c.text.strip() for c in row.cells):
                    out.append(None)
            continue
        text, _ = _paragraph_text(item)
        if text.strip():
            out.append(item)
    return out


def _docx_text(par) -> str:
    from ..ingest.docx_reader import _paragraph_text

    return _paragraph_text(par)[0]


def _split_run(run, offset: int):
    """Split ``run`` at ``offset`` characters; returns the new right-hand run."""
    from docx.text.run import Run

    text = run.text
    new_r = copy.deepcopy(run._r)
    run._r.addnext(new_r)
    right = Run(new_r, run._parent)
    run.text = text[:offset]
    right.text = text[offset:]
    return right


def _runs_for_span(par, start: int, end: int):
    """Split runs so that [start, end) is covered by whole runs; returns (first, last)."""
    from ..ingest.docx_reader import paragraph_runs

    pos = 0
    first = last = None
    for run in paragraph_runs(par):
        t = run.text
        a, b = pos, pos + len(t)
        pos = b
        if not t or b <= start or a >= end:
            continue
        if a < start < b:
            run = _split_run(run, start - a)
            a = start
            t = run.text
        if a < end < a + len(t):
            _split_run(run, end - a)
        first = first or run
        last = run
    return first, last


def _ref_docx_paragraph(blocks, doc: Document, pid: str):
    """Reference entries are split from the list; find the docx paragraph holding the entry's text."""
    text = doc.paragraph(pid).text
    key = re.sub(r"\s+", " ", text[:60]).strip()
    for par in blocks:
        if par is not None and key[:40] in re.sub(r"\s+", " ", _docx_text(par)):
            return par, re.sub(r"\s+", " ", _docx_text(par)).find(key[:40])
    return None, 0


def write_docx(doc: Document, findings: list[Finding], dest: Path, min_severity: Severity = Severity.suggestion) -> dict:
    from docx import Document as load_docx

    d = load_docx(doc.path)
    blocks = _docx_blocks(d)
    n_ok = n_fail = 0
    # comments are applied right-to-left within a paragraph so earlier offsets stay valid
    items = []
    for f in _selected(findings, min_severity):
        a = _anchor(doc, f)
        if a:
            items.append((a, f))
        else:
            n_fail += 1
    items.sort(key=lambda x: (x[0][0], -x[0][1]))
    for (pid, s, e), f in items:
        par, shift = None, 0
        if pid.startswith("p"):
            i = int(pid[1:])
            par = blocks[i] if i < len(blocks) else None
            if par is not None:  # the reader may drop a prefix (e.g. list/caption labels): realign offsets
                key = doc.paragraph(pid).text[:40]
                shift = _docx_text(par).find(key) if key else 0
                if shift > 0:
                    s, e = s + shift, e + shift
        elif pid.startswith("r"):
            par, shift = _ref_docx_paragraph(blocks, doc, pid)
            s, e = shift, shift + (e - s)
        if par is None or not _docx_text(par):
            n_fail += 1
            continue
        first, last = _runs_for_span(par, s, max(e, s + 1))
        if first is None:
            n_fail += 1
            continue
        d.add_comment([first, last] if last is not first else first, text=comment_text(f), author=AUTHOR, initials=INITIALS)
        n_ok += 1
    dest.parent.mkdir(parents=True, exist_ok=True)
    d.save(str(dest))
    return {"file": str(dest), "comments": n_ok, "not_anchored": n_fail}


# ---- PDF -----------------------------------------------------------------------------------------
_COLORS = {Severity.critical: (0.86, 0.15, 0.15), Severity.major: (0.95, 0.45, 0.1), Severity.minor: (1.0, 0.85, 0.1),
           Severity.suggestion: (0.45, 0.75, 1.0), Severity.info: (0.75, 0.75, 0.75)}


def _pdf_rects(textpage, text: str):
    """Rectangles covering ``text`` on the page (search by prefix, extend by length)."""
    probe = " ".join(text.split())
    for n in (80, 40, 20):
        q = probe[:n]
        if len(q) < 8:
            continue
        searcher = textpage.search(q, match_case=False)
        hit = searcher.get_next()
        searcher.close()
        if hit:
            idx, _ = hit
            count = min(len(probe), textpage.count_chars() - idx)
            n_rects = textpage.count_rects(idx, count)
            return [textpage.get_rect(i) for i in range(n_rects)]
    return []


def write_pdf(doc: Document, findings: list[Finding], dest: Path, min_severity: Severity = Severity.suggestion) -> dict:
    import pypdfium2 as pdfium
    from pypdf import PdfReader, PdfWriter
    from pypdf.annotations import Highlight
    from pypdf.generic import ArrayObject, FloatObject, NameObject, TextStringObject

    pdf = pdfium.PdfDocument(doc.path)
    reader = PdfReader(doc.path)
    writer = PdfWriter()
    writer.append(reader)
    n_ok = n_fail = 0
    pages_tp = {}
    for f in _selected(findings, min_severity):
        a = _anchor(doc, f)
        if not a:
            n_fail += 1
            continue
        pid, s, e = a
        p = doc.paragraph(pid)
        span = p.text[s:e] or p.text[:80]
        if p.page:  # the paragraph's page, then the next (paragraph continues), then the previous
            candidates = [i for i in (p.page - 1, p.page, p.page - 2) if 0 <= i < len(pdf)]
        else:
            candidates = list(range(len(pdf)))
        rects, page_i = [], None
        for pi in candidates:
            if pi not in pages_tp:
                pages_tp[pi] = pdf[pi].get_textpage()
            rects = _pdf_rects(pages_tp[pi], span)
            if rects:
                page_i = pi
                break
        if not rects:
            n_fail += 1
            continue
        quads = []
        for (l, b, r, t) in rects:
            quads += [l, t, r, t, l, b, r, b]
        x0 = min(r[0] for r in rects); y0 = min(r[1] for r in rects)
        x1 = max(r[2] for r in rects); y1 = max(r[3] for r in rects)
        color = "".join(f"{int(c * 255):02x}" for c in _COLORS[f.severity])
        hl = Highlight(rect=(x0, y0, x1, y1), quad_points=ArrayObject([FloatObject(q) for q in quads]),
                       highlight_color=color)
        hl[NameObject("/Contents")] = TextStringObject(comment_text(f))
        hl[NameObject("/T")] = TextStringObject(AUTHOR)
        writer.add_annotation(page_number=page_i, annotation=hl)
        n_ok += 1
    for tp in pages_tp.values():
        tp.close()
    pdf.close()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "wb") as fh:
        writer.write(fh)
    return {"file": str(dest), "comments": n_ok, "not_anchored": n_fail}


def write_annotated(doc: Document, findings: list[Finding], out_dir: Path,
                    min_severity: Severity = Severity.suggestion) -> dict:
    stem = Path(doc.path).stem
    if doc.format == "docx":
        return write_docx(doc, findings, out_dir / f"{stem}.reviewed.docx", min_severity)
    return write_pdf(doc, findings, out_dir / f"{stem}.reviewed.pdf", min_severity)

