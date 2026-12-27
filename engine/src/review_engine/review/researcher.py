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


def researcher_view(result, library_dir=None, accepted=()):
    verify_legacy(result, library_dir)
    visible, audit = [], []
    for f in result.findings:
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
            if backed and f.kind in ("claim_contradicted", "claim_number_mismatch"):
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
    return result.model_copy(update={"findings": visible, "scores": scores}), audit


def saved_view(folder):
    from .pipeline import RunResult
    data = RunResult.model_validate_json((folder / "run.json").read_bytes())
    meta = folder / "meta.json"
    library = json.loads(meta.read_bytes())["options"].get("library") if meta.exists() else None
    state = folder / "accepted.json"
    accepted = json.loads(state.read_bytes()) if state.exists() else []
    return researcher_view(data, Path(library) if library else None, accepted)[0]
