"""Finding model: the single output currency of every layer."""

from __future__ import annotations

import hashlib
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class Severity(str, Enum):
    critical = "critical"
    major = "major"
    minor = "minor"
    suggestion = "suggestion"
    info = "info"


SEVERITY_ORDER = {s: i for i, s in enumerate(Severity)}


class Location(BaseModel):
    paragraph_id: str
    start: int
    end: int
    text: str  # verbatim span from the paper
    page: int | None = None


class Evidence(BaseModel):
    source_id: str  # library sha256 or a reference label such as "ref:12"
    label: str = ""
    page: int | None = None
    text: str = ""


class Finding(BaseModel):
    id: str = ""
    layer: Literal["L1", "L2", "L3", "L4"] = "L1"
    kind: str
    origin: Literal["deterministic", "ai"] = "deterministic"
    severity: Severity
    confidence: float = 1.0
    title: str
    message: str
    suggestion: str | None = None
    location: Location | None = None
    evidence: list[Evidence] = Field(default_factory=list)
    reference_index: int | None = None
    data: dict = Field(default_factory=dict)
    ai: dict | None = None  # AI assessment (task, verdict, explanation...) - audit drill-down

    def finalize(self) -> "Finding":
        if not self.id:
            loc = self.location
            key = f"{self.kind}|{loc.paragraph_id if loc else ''}|{loc.start if loc else ''}|{self.reference_index}|{self.message}"
            self.id = hashlib.sha1(key.encode()).hexdigest()[:12]
        return self
