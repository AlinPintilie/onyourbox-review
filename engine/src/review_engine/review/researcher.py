"""One author-facing selection for reports, the manuscript reader and Word."""
import json
import re
from collections import Counter
from pathlib import Path

from .findings import Severity
from .verification import verify_legacy


QUESTIONS = {
    "claim_needs_citation": "Which source supports this statement, or is it your own interpretation?",
    "claim_overstated": "Does the evidence support the full scope of this statement?",
    "claim_not_supported": "Which passage supports this conclusion?",
    "claim_not_found_in_source": "Is this the intended reference for this statement?",
    "claim_number_mismatch": "Which value and population should the manuscript report?",
    "claim_contradicted": "How do you reconcile this statement with the cited passage?",
}


def _screen(f):
    check = f.data.get("verification") or {}
    text = f.location.text if f.location else ""
    new = f.data.get("replacement")
    if check.get("status") == "contradicted":
        return "Source conflicts with the proposed change."
    if (not text or not new or text.strip() == new.strip() or len(f.message) >= 160
            or re.search(r"\b(?:actually the original|ignore this|no (?:change|correction) (?:needed|required))\b",
                         f.message, re.I)):
        return "Incomplete or inconsistent suggestion."
    if check.get("status") == "verified":
        return "verified"
    if check.get("style") == "serial_comma" or check.get("reason", "").startswith("Possible serial comma"):
        return "style"
    return "Insufficient evidence for a correction."


def title_already_present(raw, registered):
    from ..detect.normalize import loose
    title = loose(registered or "")
    return len(title.split()) >= 4 and f" {title} " in f" {loose(raw)} "


def researcher_view(result, library_dir=None, accepted=()):
    verify_legacy(result, library_dir)
    visible, audit = [], []
    refs = {r.index: r.raw for r in result.document.references}
    reviewed = {}
    for f in result.findings:
        if f.kind == "reference_metadata_mismatch" and title_already_present(
                refs.get(f.reference_index, ""), f.data.get("registered_title")):
            continue
        if f.kind == "editorial":
            decision = _screen(f)
            if decision not in ("verified", "style"):
                audit.append({"id": f.id, "reason": decision, "suggestion": f.suggestion,
                              "verification": f.data.get("verification")})
                if f.id not in accepted:
                    continue
                decision = "previous"
            f = f.model_copy(deep=True)
            f.data["display"] = decision
            if decision == "style":
                f.title = "Optional style · Serial comma"
                f.message = "Use the target journal’s convention for lists."
            if decision == "previous":
                f.title = "Previously accepted change"
                f.message = "This change no longer passes the checks. You can undo it."
        elif f.kind in QUESTIONS and f.location:
            f = f.model_copy(deep=True)
            backed = bool((f.ai or {}).get("evidence_verified") and any(e.text for e in f.evidence))
            if f.data.get("source_review"):
                f.title = "Original supported · optional clarification"
                f.message = f.data["source_review"]["reason"]
                f.suggestion = None
                f.severity = Severity.suggestion
                f.evidence = []
                reviewed[(f.location.paragraph_id, f.location.start, f.location.end)] = f.message
            elif backed and f.kind in ("claim_contradicted", "claim_number_mismatch"):
                f.data["warning"] = True
            else:
                f.data["question"] = QUESTIONS[f.kind]
                f.title = f.data["question"]
                f.suggestion = None
                if f.severity in (Severity.major, Severity.critical):
                    f.severity = Severity.minor
        visible.append(f)
    counts = Counter(f.severity.value for f in visible)
    scores = dict(result.scores, findings_by_severity={s.value: counts[s.value] for s in Severity})
    ai = result.ai
    if reviewed and ai and ai.get("claims"):
        claims = []
        for row in ai["claims"]:
            key = (row.get("paragraph_id"), row.get("start"), row.get("end"))
            if key in reviewed:
                row = dict(row, verdict="supported", numbers="consistent", explanation=reviewed[key], evidence="")
            claims.append(row)
        ai = dict(ai, claims=claims)
    return result.model_copy(update={"findings": visible, "scores": scores, "ai": ai}), audit


def saved_view(folder):
    from .pipeline import RunResult
    data = RunResult.model_validate_json((folder / "run.json").read_bytes())
    meta = folder / "meta.json"
    library = json.loads(meta.read_bytes())["options"].get("library") if meta.exists() else None
    state = folder / "accepted.json"
    accepted = json.loads(state.read_bytes()) if state.exists() else []
    return researcher_view(data, Path(library) if library else None, accepted)[0]
