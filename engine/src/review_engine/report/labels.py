"""Plain-language grouping of findings, shared by the report and the app.

Severity is mapped to three groups a non-specialist can act on (Fix / Check / Optional); language edits
form their own group because there are many of them and they are rarely urgent. Finding kinds are mapped
to a handful of categories instead of showing internal ids.
"""

from __future__ import annotations

GROUPS = {"fix": "Fix", "check": "Check", "optional": "Optional", "language": "Language"}
GROUP_HELP = {
    "fix": "Serious problems to fix before submitting",
    "check": "Worth checking; may need a change",
    "optional": "Suggestions and notes",
    "language": "Grammar, spelling and wording",
}


def group_of(kind: str, severity: str) -> str | None:
    """fix / check / optional / language; None for findings shown as banners (parse warnings)."""
    kind = kind.split(":")[0]
    if kind == "parse_warning":
        return None
    if kind == "editorial":
        return "language"
    if severity in ("critical", "major"):
        return "fix"
    if severity == "minor":
        return "check"
    return "optional"


def category_of(kind: str) -> str:
    k = kind.split(":")[0]
    if k.startswith(("similarity", "self_similarity", "paraphrase", "translation", "quote_")):
        return "Copied text"
    if k.startswith(("claim_", "citation_", "abstract_number")):
        return "Citation"
    if k.startswith("reference_") or k in ("retracted_reference", "duplicate_reference", "bibliography_missing"):
        return "Reference list"
    if k.startswith(("missing_section", "missing_mention")):
        return "Structure"
    if k == "reviewer_comment":
        return "Reviewer comment"
    if k == "editorial":
        return "Language"
    return "Other"


def group_counts(findings) -> dict[str, int]:
    """Counts per group for findings with ``kind`` and ``severity`` (objects or dicts)."""
    out = dict.fromkeys(GROUPS, 0)
    for f in findings:
        kind = f["kind"] if isinstance(f, dict) else f.kind
        sev = f["severity"] if isinstance(f, dict) else f.severity
        g = group_of(kind, getattr(sev, "value", sev))
        if g:
            out[g] += 1
    return out
