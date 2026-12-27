"""Declarative profile rules: required sections and required mentions."""

from __future__ import annotations

import re

from ..config import Profile
from ..model import Document, ParagraphKind
from ..review.findings import Finding


def check(doc: Document, profile: Profile) -> list[Finding]:
    findings = []
    headings = [p.text.strip() for p in doc.paragraphs if p.kind == ParagraphKind.heading]
    for rule in profile.required_sections:
        rx = re.compile(rule.pattern, re.I)
        # strip "2.1 " / "IV. " numbering (not the "I" of "Introduction")
        if not any(rx.search(re.sub(r"^(?:\d+(?:\.\d+)*\.?|[IVXLC]+\.)\s+", "", h)) for h in headings):
            findings.append(Finding(kind=f"missing_section:{rule.name}", severity=rule.severity,
                                    title=f"Missing section: {rule.name}", message=rule.message))
    body = "\n".join(p.text for p in doc.paragraphs if p.kind == ParagraphKind.body)
    for rule in profile.required_mentions:
        if not re.search(rule.pattern, body, re.I):
            findings.append(Finding(kind=f"missing_mention:{rule.name}", severity=rule.severity,
                                    title=f"Not addressed: {rule.name.replace('_', ' ')}", message=rule.message))
    return findings
