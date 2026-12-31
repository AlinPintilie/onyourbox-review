"""Canonical document model shared by every layer.

Offsets are character offsets into ``Paragraph.text``. Every finding points back to a paragraph id
and a span, so reports and annotated outputs can locate it exactly.
"""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, PrivateAttr


class ParagraphKind(str, Enum):
    heading = "heading"
    body = "body"
    reference = "reference"  # a bibliography entry
    caption = "caption"
    front = "front"  # title block, affiliations, licence text


class Paragraph(BaseModel):
    id: str
    section: str = ""  # title of the enclosing section ("" before the first heading)
    kind: ParagraphKind = ParagraphKind.body
    text: str
    page: int | None = None  # 1-based, PDF only
    level: int | None = None  # heading level when kind == heading


class Citation(BaseModel):
    """One in-text citation marker, e.g. ``[3,5-7]`` or ``(Smith et al., 2019)``."""

    paragraph_id: str
    start: int
    end: int
    raw: str
    style: Literal["numeric", "author_year"]
    numbers: list[int] = Field(default_factory=list)  # numeric style
    keys: list[tuple[str, str]] = Field(default_factory=list)  # author_year: (surname, year)
    # set when a key could not be linked by the rules and the AI chose the reference (verified afterwards):
    # key label -> reference index, e.g. {"Smith, 2019": 12}
    ai_links: dict[str, int] = Field(default_factory=dict)


class Reference(BaseModel):
    """One bibliography entry."""

    index: int  # 1-based position in the reference list
    number: int | None = None  # explicit number printed in the list, if any
    raw: str
    paragraph_id: str | None = None
    doi: str | None = None
    pmid: str | None = None
    year: str | None = None
    first_author: str | None = None
    title: str | None = None
    url: str | None = None  # a web address in the entry (not a doi.org link)
    accessed: str | None = None  # "YYYYMMDD" from "Accessed 12 March 2021" / "[cited 2021 Mar 12]"


class Document(BaseModel):
    path: str
    format: Literal["docx", "pdf"]
    sha256: str
    doi: str | None = None
    title: str | None = None
    language: str = "en"
    paragraphs: list[Paragraph]
    citations: list[Citation] = Field(default_factory=list)
    references: list[Reference] = Field(default_factory=list)
    citation_style: Literal["numeric", "author_year", "unknown"] = "unknown"

    _pidx: dict[str, Paragraph] | None = PrivateAttr(default=None)

    def paragraph(self, pid: str) -> Paragraph:
        if self._pidx is None or len(self._pidx) != len(self.paragraphs):
            self._pidx = {p.id: p for p in self.paragraphs}
        return self._pidx[pid]

    def body(self) -> list[Paragraph]:
        return [p for p in self.paragraphs if p.kind in (ParagraphKind.body, ParagraphKind.heading)]
