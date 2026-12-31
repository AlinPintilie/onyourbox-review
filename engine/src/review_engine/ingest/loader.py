"""Load a DOCX/PDF paper into the canonical Document model."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from ..config import Profile
from ..model import Document, Paragraph, ParagraphKind
from . import citations as cit
from .bibliography import parse_entry, split_entries
from .language import detect_language

_CAPTION_RE = re.compile(r"^(?:figure|fig\.|table|tabel|figura)\s*\d+", re.I)
_KEYWORDS_RE = re.compile(r"^(?:key[ -]?words|cuvinte[ -]cheie|ключевые слова)\s*:", re.I)


def file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalise_heading(text: str) -> str:
    text = text.lstrip(" \t■▪●•")
    text = re.sub(r"^(?:\d+(?:\.\d+)*\.?|[IVXLC]+\.)\s*", "", text.strip())
    return text.strip().rstrip(":").strip().lower().replace("ţ", "ț").replace("ş", "ș")


def _looks_like_entry(text: str) -> bool:
    """A "heading" inside the reference list that is really an entry: it has a year or an author list."""
    t = text.strip()
    return bool(len(t) > 80 or re.search(r"\b(?:1[6-9]|20)\d{2}\b", t)
                or re.search(r"[A-ZÀ-Þ][\w'’\-]+,?\s(?:[A-Z]\.?\s?){1,3},", t))


def _raw_blocks(path: Path, metadata: dict) -> tuple[str, list[dict]]:
    suffix = path.suffix.lower()
    if suffix == ".docx":
        from .docx_reader import read_blocks
        return "docx", read_blocks(path)
    if suffix == ".pdf":
        from .layout import build_blocks, heading_levels
        from .pdf import read_lines
        blocks = build_blocks(read_lines(path, metadata))
        levels = heading_levels(blocks)
        first_page_headings = [b for b in blocks if b["kind"] == "heading" and b["page"] == 1]
        title_size = max((b["size"] for b in first_page_headings), default=None)
        for b in blocks:
            if b["kind"] == "heading":
                b["level"] = 0 if (b["size"] == title_size and b is first_page_headings[0]) else levels[b["size"]]
            b.setdefault("superscripts", [])
        return "pdf", blocks
    raise ValueError(f"Unsupported file type: {suffix} (expected .docx or .pdf)")


def load_document(path: str | Path, profile: Profile) -> Document:
    path = Path(path)
    metadata = {}
    fmt, blocks = _raw_blocks(path, metadata)
    ref_names = {_normalise_heading(n) for n in profile.reference_sections}

    paragraphs: list[Paragraph] = []
    superscripts: dict[str, list[tuple[int, int]]] = {}
    title: str | None = None
    section = ""
    seen_section_heading = False
    in_refs = False
    ref_blocks: list[dict] = []
    ref_numbers: dict[str, int | None] = {}

    def flush_refs():
        nonlocal ref_blocks
        if not ref_blocks:
            return
        start = len(ref_numbers) + 1
        entries = split_entries([b["text"] for b in ref_blocks], lines=fmt == "pdf")
        # the journal's "How to cite this article: ..." box is the paper itself, not one of its references
        entries = [(n, raw) for n, raw in entries if not re.match(r"(?i)how to cite( this article)?\b", raw)]
        for idx, (num, raw) in enumerate(entries, start=start):
            rid = f"r{idx:04d}"
            ref_numbers[rid] = num
            paragraphs.append(Paragraph(id=rid, section=section, kind=ParagraphKind.reference,
                                        text=raw, page=ref_blocks[0].get("page")))
        ref_blocks = []

    # "References 1. Sung H, ..." (PDF): the heading and the first entry in one block
    split: list[dict] = []
    for b in blocks:
        m = re.match(r"^\s*([^\W\d_][^\W\d_ ]*(?: [^\W\d_]+){0,3}):?\s+(?=(?:\[1\]|1[.)]?)\s+[A-ZÀ-Þ])", b["text"])
        if b["kind"] == "text" and m and _normalise_heading(m.group(1)) in ref_names:
            split += [{**b, "kind": "heading", "level": b.get("level") or 1, "text": m.group(1)},
                      {**b, "text": b["text"][m.end():], "superscripts": []}]
        else:
            split.append(b)
    blocks = split
    # Running journal headers sometimes survive layout extraction in the middle
    # of a multi-page bibliography. Require the same URL heading on distinct pages.
    header_pages: dict[str, set] = {}
    if fmt == "pdf":
        for b in blocks:
            if b["kind"] == "heading" and re.search(r"\b[\w.-]+\.(?:org|com)/", b["text"], re.I):
                header_pages.setdefault(b["text"], set()).add(b.get("page"))

    has_sections = any(b["kind"] == "heading" and b.get("level") != 0
                       and _normalise_heading(b["text"]) not in ref_names for b in blocks)
    # Some journals use a numbered list without a bibliography heading. Restrict
    # inference to the end of a PDF with multiple consecutive, dated entries.
    inferred_refs = None
    if fmt == "pdf" and not any(_normalise_heading(b["text"]) in ref_names for b in blocks):
        for j in range(len(blocks) // 2, len(blocks)):
            if not re.match(r"^(?:1\.|\[1\])\s+", blocks[j]["text"]):
                continue
            entries = split_entries([b["text"] for b in blocks[j:]])
            if len(entries) >= 4 and all(num == i and re.search(r"\b(?:19|20)\d{2}\b", raw)
                                         for i, (num, raw) in enumerate(entries[:4], 1)):
                inferred_refs = j
                break
    for i, b in enumerate(blocks):
        pid = f"p{i:04d}"
        text = b["text"]
        if in_refs and b["kind"] == "heading" and len(header_pages.get(text, ())) > 1:
            continue
        if i == inferred_refs:
            flush_refs()
            section, in_refs = "References", True
        if b["kind"] == "text" and len(text) < 60 and (
            _normalise_heading(text) in ref_names or _normalise_heading(text) in {"date despre autor", "date despre autori"}
        ):
            b = {**b, "kind": "heading", "level": b.get("level") or 1}  # "References" typed as a normal paragraph
        if in_refs and b["kind"] == "heading" and _looks_like_entry(text):
            b = {**b, "kind": "text"}  # an entry printed in bold or larger type does not end the list
        if b["kind"] == "heading" and _CAPTION_RE.match(text.strip()):
            paragraphs.append(Paragraph(id=pid, section=section, kind=ParagraphKind.caption, text=text.strip(),
                                        page=b.get("page")))
            continue
        if b["kind"] == "heading":
            heading = text.strip()
            if b.get("level") == 0 and title is None:
                title = heading
                paragraphs.append(Paragraph(id=pid, section="", kind=ParagraphKind.heading, text=heading,
                                            page=b.get("page"), level=0))
                continue
            if in_refs:
                flush_refs()
            in_refs = _normalise_heading(heading) in ref_names
            section = heading
            seen_section_heading = True
            paragraphs.append(Paragraph(id=pid, section=section, kind=ParagraphKind.heading, text=heading,
                                        page=b.get("page"), level=b.get("level")))
            continue
        if in_refs:
            ref_blocks.append(b)
            continue
        if not seen_section_heading and has_sections:
            kind = ParagraphKind.front
            # Some multilingual PDFs place the abstract heading *after* the
            # abstracts in extraction order. A long paragraph followed by its
            # keyword label is reviewable text, even before the first heading.
            if (fmt == "pdf" and i + 1 < len(blocks) and _KEYWORDS_RE.match(blocks[i + 1]["text"])
                    and len(text.split()) >= 40 and re.search(r"[.!?]\s+\S", text)):
                kind = ParagraphKind.body
        elif _CAPTION_RE.match(text.strip()) and len(text) < 600:
            kind = ParagraphKind.caption
        else:
            kind = ParagraphKind.body
        paragraphs.append(Paragraph(id=pid, section=section, kind=kind, text=text, page=b.get("page")))
        if b.get("superscripts"):
            superscripts[pid] = b["superscripts"]
    flush_refs()

    references = [
        parse_entry(i, ref_numbers.get(p.id), p.text, p.id)
        for i, p in enumerate((p for p in paragraphs if p.kind == ParagraphKind.reference), start=1)
    ]

    citations, style = cit.detect(paragraphs, len(references), superscripts)
    body_text = " ".join(p.text for p in paragraphs if p.kind == ParagraphKind.body)
    return Document(
        path=str(path), format=fmt, sha256=file_sha256(path), title=metadata.get("title") or title, doi=metadata.get("doi"),
        language=detect_language(body_text), paragraphs=paragraphs, citations=citations,
        references=references, citation_style=style,
    )
