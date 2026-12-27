"""Rebuild paragraphs and headings from PDF lines."""

from __future__ import annotations

import re
import statistics
from collections import Counter

from .pdf import Line, join_lines

_SENT_END = re.compile(r"[.!?:;)\]]$|\.\s*\[\d[\d,\s–-]*\]$")


def _body_size(lines: list[Line]) -> float:
    c: Counter[float] = Counter()
    for l in lines:
        c[l.size] += l.chars
    return c.most_common(1)[0][0] if c else 0.0


def _is_heading(line: Line, body: float) -> bool:
    text = line.text.strip()
    if len(text) > 160 or len(text) < 2 or not re.search(r"[A-Za-z]", text):
        return False
    if text.endswith((".", ",", ";")) and not re.match(r"^\d+(\.\d+)*\.?\s", text):
        return False
    if line.size >= body + 1.5:
        return True
    return line.bold and line.size >= body - 0.5 and len(text) < 120


def build_blocks(lines: list[Line]) -> list[dict]:
    """Group lines into blocks: {'kind': 'heading'|'text', 'text', 'page', 'size'}."""
    if not lines:
        return []
    body = _body_size(lines)
    spacings = [
        a.top - b.top for a, b in zip(lines, lines[1:])
        if a.page == b.page and 0 < a.top - b.top < 3 * max(body, 1) and abs(a.size - body) < 0.6
    ]
    spacing = statistics.median(spacings) if spacings else body * 1.2

    # right edge per (page, column-ish x0 bucket)
    right: dict[tuple[int, int], float] = {}
    for l in lines:
        key = (l.page, int(l.x0 // 40))
        right[key] = max(right.get(key, 0), l.x1)

    blocks: list[dict] = []
    cur: list[Line] = []

    def flush():
        if cur:
            blocks.append({"kind": "text", "text": join_lines([c.text for c in cur]), "page": cur[0].page, "size": cur[0].size})
            cur.clear()

    prev: Line | None = None
    for line in lines:
        if _is_heading(line, body):
            flush()
            if blocks and blocks[-1]["kind"] == "heading" and prev is not None and prev.page == line.page \
                    and abs(blocks[-1]["size"] - line.size) < 0.6 and 0 < prev.top - line.top < 2.2 * line.size:
                blocks[-1]["text"] = join_lines([blocks[-1]["text"], line.text])
            else:
                blocks.append({"kind": "heading", "text": line.text.strip(), "page": line.page, "size": line.size})
            prev = line
            continue
        if cur and prev is not None:
            new_para = False
            if prev.page == line.page:
                gap = prev.top - line.top
                starts_para = bool(re.match(r"[A-Z0-9\u0391-\u03a9\u00c0-\u024f(\[“\"]", line.text.strip()))
                ends_sent = bool(_SENT_END.search(prev.text.strip()))
                # a vertical gap (or a jump up to a new column) separates paragraphs, unless the text
                # clearly continues mid-sentence
                if (gap > 1.6 * spacing or gap < -2 * spacing) and (starts_para or ends_sent):
                    new_para = True
            col_right = right.get((prev.page, int(prev.x0 // 40)), prev.x1)
            width = max(col_right - prev.x0, 1)
            if (col_right - prev.x1) / width > 0.3 and _SENT_END.search(prev.text.strip()):
                new_para = True
            if abs(line.size - prev.size) > 1.0:
                new_para = True
            if new_para:
                flush()
        cur.append(line)
        prev = line
    flush()
    return blocks


def heading_levels(blocks: list[dict]) -> dict[float, int]:
    sizes = sorted({b["size"] for b in blocks if b["kind"] == "heading"}, reverse=True)
    return {s: i + 1 for i, s in enumerate(sizes)}
