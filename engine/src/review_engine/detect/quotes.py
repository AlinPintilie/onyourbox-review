"""Quoted text: exclusion from the similarity score and verbatim verification against the cited source."""

from __future__ import annotations

from dataclasses import dataclass

from rapidfuzz import fuzz

from ..library.store import SourceLibrary
from ..model import Document, ParagraphKind
from ..review.findings import Evidence, Finding, Location, Severity
from .normalize import loose

_OPEN, _CLOSE = "“„«", "”»"


def quoted_spans(text: str, min_len: int = 15, max_len: int = 1500) -> list[tuple[int, int]]:
    """Outermost quotation spans (start/end include the marks). Handles nested typographic quotes
    and straight double quotes."""
    spans: list[tuple[int, int]] = []
    depth, start, straight = 0, -1, -1
    for i, ch in enumerate(text):
        if ch == "“" and depth == 1 and text[start] == "„":
            ch = "”"  # Romanian low-high quotation marks
        if ch in _OPEN:
            if depth == 0:
                start = i
            depth += 1
        elif ch in _CLOSE and depth > 0:
            depth -= 1
            if depth == 0 and min_len <= i - start - 1 <= max_len:
                spans.append((start, i + 1))
        elif ch == '"' and depth == 0:
            if straight < 0:
                straight = i
            else:
                if min_len <= i - straight - 1 <= max_len:
                    spans.append((straight, i + 1))
                straight = -1
    return spans


_NEAR = 80  # chars between quote and its citation


@dataclass
class Quote:
    paragraph_id: str
    start: int
    end: int
    text: str
    refs: list[int]  # reference indices cited right before/after the quote
    continuation: bool = False


def find_quotes(doc: Document, resolved: list[list[int]]) -> list[Quote]:
    by_par: dict[str, list[tuple[int, int, list[int]]]] = {}
    for c, targets in zip(doc.citations, resolved):
        by_par.setdefault(c.paragraph_id, []).append((c.start, c.end, targets))
    out = []
    for p in doc.paragraphs:
        if p.kind != ParagraphKind.body:
            continue
        for qs, qe in quoted_spans(p.text):
            inner = p.text[qs + 1:qe - 1]
            if len(inner.split()) < 4:
                continue
            refs: list[int] = []
            for cs, ce, targets in by_par.get(p.id, []):
                if 0 <= cs - qe <= _NEAR or 0 <= qs - ce <= _NEAR:
                    refs.extend(targets)
            out.append(Quote(p.id, qs, qe, inner, sorted(set(refs))))
    # A paragraph break can occur inside a quotation, especially in extracted PDFs.
    # Preserve local offsets on both sides and share the adjacent citation.
    for left, right in zip(doc.paragraphs, doc.paragraphs[1:]):
        if left.kind != ParagraphKind.body or right.kind != ParagraphKind.body or left.section != right.section:
            continue
        cut = len(left.text)
        for start, end in quoted_spans(left.text + " " + right.text):
            if start >= cut or end <= cut + 1:
                continue
            stop = end - cut - 1
            first, second = left.text[start + 1:], right.text[:stop - 1]
            if len(first.split()) + len(second.split()) < 4:
                continue
            before = {r for _, ce, refs in by_par.get(left.id, []) if 0 <= start - ce <= _NEAR for r in refs}
            after = {r for cs, _, refs in by_par.get(right.id, []) if 0 <= cs - stop <= _NEAR for r in refs}
            refs = sorted(before | after)
            # Keep even very short ends for exclusion, but verify the entire quotation
            # once so a short fragment cannot be matched independently by accident.
            whole = (first + " " + second).strip()
            out.append(Quote(left.id, start, cut, whole, refs))
            out.append(Quote(right.id, 0, stop, second, refs, continuation=True))
    return out


def verify(doc: Document, quotes: list[Quote], ref_sources: dict[int, str], library: SourceLibrary) -> list[Finding]:
    findings = []
    for q in quotes:
        if q.continuation:
            continue
        p = doc.paragraph(q.paragraph_id)
        loc = Location(paragraph_id=p.id, start=q.start, end=q.end, text=p.text[q.start:q.end], page=p.page)
        if not q.refs:
            findings.append(Finding(
                kind="quote_uncited",
                # short quotes are often titles, questionnaire items or participants' words, not borrowed text
                severity=Severity.major if len(q.text.split()) >= 12 else Severity.minor,
                title="Quotation without citation",
                message="No citation was found next to this quotation. If it is quoted from another work, cite it; "
                        "titles, scale items or participants' words need no citation.", location=loc,
            ))
            continue
        shas = [ref_sources[r] for r in q.refs if r in ref_sources]
        if not shas:
            continue  # cited source not available: cannot verify (reported in source coverage)
        needle = loose(q.text)
        best = None
        for sha in shas:
            hay = loose(library.text(sha).text)
            al = fuzz.partial_ratio_alignment(needle, hay, score_cutoff=0)
            if al and (best is None or al.score > best[0]):
                best = (al.score, sha, hay[al.dest_start:al.dest_end])
        if best is None:
            continue
        score, sha, found = best
        if score >= 97:
            continue
        rec = library.get(sha)
        label = rec.title or rec.original_name if rec else sha[:8]
        if score >= 75:
            findings.append(Finding(
                kind="quote_mismatch", severity=Severity.major, title="Quotation differs from the cited source",
                message=f"The quoted text does not match the cited source verbatim (similarity {score:.0f}%).",
                suggestion="Correct the quotation to match the source exactly, or paraphrase without quotation marks.",
                location=loc, evidence=[Evidence(source_id=sha, label=label, text=found)],
                data={"similarity": round(score, 1)},
            ))
        else:
            findings.append(Finding(
                kind="quote_not_found", severity=Severity.major, title="Quotation not found in the cited source",
                message="The quoted text could not be found in the cited source.",
                location=loc, evidence=[Evidence(source_id=sha, label=label, text="")],
                data={"similarity": round(score, 1)},
            ))
    return findings
