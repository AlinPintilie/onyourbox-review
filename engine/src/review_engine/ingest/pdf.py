"""PDF ingestion with pypdfium2 (Apache-2.0/BSD).

Two entry points:
- ``read_pages``: plain cleaned text per page — used for source PDFs.
- ``read_lines``: lines with font size/weight and geometry — used to rebuild the structure of a paper.
"""

from __future__ import annotations

import ctypes
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from .citations import SUP_MARK, math_superscript

# pdfium marks hyphens it introduced at line breaks with U+FFFE / U+0002; U+00AD is a soft hyphen.
_BREAK_HYPHENS = "￾\u0002­"
_LIGATURES = {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl"}


# spacing accents some PDFs emit after the letter ("Sa´nchez", "Garce´s") -> combining marks
_SPACING_ACCENTS = {"´": "\u0301", "`": "\u0300", "¨": "\u0308", "˜": "\u0303", "ˆ": "\u0302", "¸": "\u0327"}


def clean_text(text: str) -> str:
    text = re.sub(r"(?<=[A-Za-z])([´`¨˜ˆ¸])(?=[A-Za-z])", lambda m: _SPACING_ACCENTS[m.group(1)], text)
    text = unicodedata.normalize("NFC", text)
    for k, v in _LIGATURES.items():
        text = text.replace(k, v)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # break hyphen between lowercase letters: a word split by hyphenation -> join
    text = re.sub(rf"(?<=[a-z])[{_BREAK_HYPHENS}]\n?(?=[a-z])", "", text)
    text = re.sub(rf"[{_BREAK_HYPHENS}]\n?", "-", text)
    text = text.replace(" ", " ").replace("\x00", "")
    return text


def join_lines(lines: list[str]) -> str:
    """Join wrapped lines into running text, keeping compound hyphens (blood-\\nbrain -> blood-brain)."""
    out = ""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if not out:
            out = line
        elif out.endswith("-") and line[:1].isalpha():
            out += line
        else:
            out += " " + line
    return re.sub(r"[ \t]+", " ", out)


def _article_metadata(pdf, first_page: str) -> dict[str, str]:
    from .bibliography import DOI_RE, clean_doi, header_doi
    from ..detect.normalize import loose

    result = {}
    title = " ".join(pdf.get_metadata_value("Title").split())
    # PDF generators often set the title to a filename or template name.
    if 15 <= len(title) <= 500 and loose(title) and loose(title) in loose(first_page):
        result["title"] = title
    raw = pdf.get_metadata_value("doi") or pdf.get_metadata_value("DOI")
    if DOI_RE.fullmatch(raw.strip()):
        result["doi"] = clean_doi(raw)
    elif doi := header_doi(first_page):
        result["doi"] = doi
    return result


def read_pages(path: str | Path, metadata: dict | None = None) -> list[str]:
    """Cleaned text of every page, with running headers/footers removed."""
    pdf = pdfium.PdfDocument(str(path))
    try:
        pages = []
        for i in range(len(pdf)):
            tp = pdf[i].get_textpage()
            pages.append(clean_text(tp.get_text_range()))
        if pages and metadata is not None:
            metadata.update(_article_metadata(pdf, pages[0]))
        return _strip_repeated_lines(pages)
    finally:
        pdf.close()


def _line_key(line: str) -> str:
    return re.sub(r"\d+", "#", line.strip().lower())


def _repeated_keys(pages_lines: list[list[str]]) -> set[str]:
    if len(pages_lines) < 3:
        return set()
    counts: Counter[str] = Counter()
    for lines in pages_lines:
        edge = [l for l in lines if l.strip()]
        edge = edge[:3] + edge[-3:]
        counts.update({_line_key(l) for l in edge if l.strip()})
    threshold = max(2, int(0.5 * len(pages_lines)))
    return {k for k, c in counts.items() if c >= threshold and k}


def _strip_repeated_lines(pages: list[str]) -> list[str]:
    pages_lines = [p.split("\n") for p in pages]
    rep = _repeated_keys(pages_lines)
    out = []
    for lines in pages_lines:
        nonempty = [i for i, l in enumerate(lines) if l.strip()]
        edge = set(nonempty[:3] + nonempty[-3:])
        out.append("\n".join(l for i, l in enumerate(lines) if not (i in edge and _line_key(l) in rep)))
    return out


@dataclass
class Line:
    page: int  # 1-based
    text: str
    size: float
    bold: bool
    x0: float
    x1: float
    top: float
    bottom: float
    chars: int = 0
    meta: dict = field(default_factory=dict)


def _reading_order(lines: list[Line], width: float) -> list[Line]:
    """Recover a right-then-left pair of columns. Leave mixed layouts and tables alone."""
    middle = width / 2
    for i in range(6, len(lines) - 5):
        if lines[i].top - lines[i - 1].top < 120:
            continue
        start = i
        while start and lines[start - 1].x0 >= middle:
            start -= 1
        end = i
        while end < len(lines) and lines[end].x1 <= middle:
            end += 1
        right, left = lines[start:i], lines[i:end]
        if min(len(left), len(right)) < 6:
            continue
        if any(col[0].top - col[-1].top < 120 or any(b.top > a.top + 5 for a, b in zip(col, col[1:]))
               for col in (right, left)):
            continue
        if abs(left[0].top - right[0].top) < 60:
            return lines[:start] + left + right + lines[end:]
    return lines


def read_lines(path: str | Path, metadata: dict | None = None) -> list[Line]:
    """Lines with typography and geometry, headers/footers removed (paper structure recovery)."""
    pdf = pdfium.PdfDocument(str(path))
    pages_lines: list[list[Line]] = []
    try:
        for pno in range(len(pdf)):
            page = pdf[pno]
            tp = page.get_textpage()
            if pno == 0 and metadata is not None:
                metadata.update(_article_metadata(pdf, clean_text(tp.get_text_range())))
            pages_lines.append(_reading_order(_page_lines(tp, pno + 1), page.get_width()))
    finally:
        pdf.close()
    rep = _repeated_keys([[l.text for l in pl] for pl in pages_lines])
    out: list[Line] = []
    for pl in pages_lines:
        edge = set(range(min(3, len(pl)))) | set(range(max(0, len(pl) - 3), len(pl)))
        out.extend(l for i, l in enumerate(pl) if not (i in edge and _line_key(l.text) in rep))
    return out


_SUP_OK = re.compile(r"^[\d,\-–−\s]+$")


def _char_size(tp, i: int, m) -> float:
    """Effective font size: many PDFs set size 1 and scale the text with the text matrix."""
    fs = pdfium_c.FPDFText_GetFontSize(tp.raw, i)
    if pdfium_c.FPDFText_GetMatrix(tp.raw, i, ctypes.byref(m)):
        scale = (m.b * m.b + m.d * m.d) ** 0.5
        if scale > 0:
            return fs * scale
    return fs


def _superscript_runs(chars: list[str], sizes: list[float], ys: list[float], line_size: float) -> list[tuple[int, int]]:
    """Index ranges of raised, smaller digit runs (superscript citation numbers such as ¹²,¹⁴⁻¹⁶)."""
    if line_size <= 0:
        return []
    normal = sorted(y for c, s, y in zip(chars, sizes, ys) if s >= 0.9 * line_size and c.strip())
    if not normal:
        return []
    base = normal[len(normal) // 2]
    small = [bool(c.strip()) and 0 < s <= 0.8 * line_size and y - base > 0.2 * line_size
             for c, s, y in zip(chars, sizes, ys)]
    runs, i = [], 0
    while i < len(chars):
        if small[i]:
            j = i
            while j < len(chars) and (small[j] or (not chars[j].strip() and j + 1 < len(chars) and small[j + 1])):
                j += 1
            text = "".join(chars[i:j])
            prev = next((c for c in reversed(chars[:i]) if c.strip()), "")
            # citation numbers follow a word or punctuation, never a digit (10⁶ is an exponent)
            if _SUP_OK.match(text) and any(ch.isdigit() for ch in text) and prev and not prev.isdigit() \
                    and not math_superscript("".join(chars[max(0, i - 6):i]).rstrip(), "".join(chars[j:j + 3])):
                runs.append((i, j))
            i = j
        else:
            i += 1
    return runs


def _page_lines(tp, page_no: int) -> list[Line]:
    n = tp.count_chars()
    lines: list[Line] = []
    buf: list[str] = []
    sizes: list[float] = []
    weights: list[int] = []
    ys: list[float] = []
    boxes: list[tuple[float, float, float, float]] = []
    l, r, b, t = (ctypes.c_double() for _ in range(4))
    ox, oy = ctypes.c_double(), ctypes.c_double()
    m = pdfium_c.FS_MATRIX()

    def flush():
        vis = [i for i, s in enumerate(sizes) if s > 0]
        size = Counter(round(sizes[i], 1) for i in vis).most_common(1)[0][0] if vis else 0.0
        # superscript citation numbers become "[n]" so the citation detector sees them
        runs = _superscript_runs(buf, sizes, ys, size)
        chars = list(buf)
        for a, z in reversed(runs):
            # SUP_MARK tells the citation detector this "[n]" was printed as a superscript
            chars[a:z] = [SUP_MARK + "[", "".join(chars[a:z]).strip().replace("−", "–").replace(" ", ""), "]"]
        text = clean_text("".join(chars)).replace("\n", " ").strip()
        if text and boxes:
            bold_frac = sum(1 for i in vis if weights[i] >= 600) / len(vis) if vis else 0
            lines.append(Line(
                page=page_no, text=text, size=size, bold=bold_frac >= 0.8,
                x0=min(bx[0] for bx in boxes), x1=max(bx[1] for bx in boxes),
                top=max(bx[3] for bx in boxes), bottom=min(bx[2] for bx in boxes), chars=len(vis),
                meta={"superscripts": len(runs)} if runs else {},
            ))
        buf.clear(); sizes.clear(); weights.clear(); boxes.clear(); ys.clear()

    for i in range(n):
        cp = pdfium_c.FPDFText_GetUnicode(tp.raw, i)
        ch = chr(cp) if cp else ""
        if ch in ("\r", "\n"):
            if buf and not (buf[-1:] and buf[-1] in _BREAK_HYPHENS):
                flush()
            continue
        buf.append(ch)
        if ch.strip():
            sizes.append(round(_char_size(tp, i, m), 2))
            weights.append(pdfium_c.FPDFText_GetFontWeight(tp.raw, i))
            pdfium_c.FPDFText_GetCharBox(tp.raw, i, ctypes.byref(l), ctypes.byref(r), ctypes.byref(b), ctypes.byref(t))
            boxes.append((l.value, r.value, b.value, t.value))
            pdfium_c.FPDFText_GetCharOrigin(tp.raw, i, ctypes.byref(ox), ctypes.byref(oy))
            ys.append(oy.value)
        else:
            sizes.append(0.0)
            weights.append(0)
            ys.append(0.0)
    flush()
    return lines
