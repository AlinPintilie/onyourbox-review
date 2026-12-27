"""Private, resumable reviews. Never extract archive paths or import executable HTML or app settings."""
import hashlib
import io
import json
import re
import tempfile
import zipfile
import zlib
from pathlib import Path

from ..output.revisions import revisions
from ..review.pipeline import RunResult
from ..review.researcher import QUESTIONS, researcher_view
from ..review.verification import verify_legacy
from .html import write_report
from .labels import group_counts

LIMIT = 128 * 1024 * 1024
DATA_LIMIT = 32 * 1024 * 1024
VERSION = "onyourbox-review/1"


def _check_paper(doc, raw):
    if doc.format not in ("docx", "pdf") or hashlib.sha256(raw).hexdigest() != doc.sha256:
        raise ValueError("The original manuscript is missing or has changed.")
    if doc.format == "docx":
        with zipfile.ZipFile(io.BytesIO(raw)) as word:
            if ("word/document.xml" not in word.namelist() or len(word.filelist) > 5000
                    or sum(e.file_size for e in word.filelist) > 2 * LIMIT):
                raise ValueError("Invalid or oversized Word document.")
    elif b"%PDF-" not in raw[:1024]:
        raise ValueError("Invalid PDF.")


def export_portable(folder: Path, library=None, destination=None):
    result = RunResult.model_validate_json((folder / "run.json").read_bytes())
    doc = result.document
    paper = Path(doc.path)
    if not paper.is_file():
        raise ValueError("Restore the original manuscript to its original location before exporting.")
    if paper.stat().st_size > LIMIT:
        raise ValueError("The manuscript exceeds 128 MiB.")
    raw = paper.read_bytes()
    _check_paper(doc, raw)
    verify_legacy(result, library)
    doc.path = "manuscript." + doc.format
    result.manifest["paper"] = doc.path
    result.manifest.pop("llm", None)
    result.network_log = []
    if result.ai:
        audit_keys = ("model", "embed_model", "tier", "calls", "cached", "failed", "seconds",
                      "tasks", "claims", "prompts")
        result.ai = {k: result.ai[k] for k in audit_keys if k in result.ai}
        if result.ai.get("failed"):
            result.ai["errors"] = ["Request failed"] * min(result.ai["failed"], 1000)
        for key in ("model", "embed_model"):
            if result.ai.get(key):
                result.ai[key] = re.split(r"[/\\]", result.ai[key])[-1]
    for item in [*result.sources, *result.manifest.get("corpus", [])]:
        if item.get("file"):
            item["file"] = re.split(r"[/\\]", item["file"])[-1]
    payload = json.dumps(dict(version=VERSION, result=result.model_dump(mode="json"),
                              **revisions(folder)), ensure_ascii=False).encode()
    if len(payload) > DATA_LIMIT or len(raw) + len(payload) > LIMIT:
        raise ValueError("Review too large for portable export.")
    dest = destination or folder / "portable-review.zip"
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as out:
        part = Path(out.name)
    try:
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("review.json", payload)
            z.writestr(doc.path, raw, compress_type=zipfile.ZIP_STORED)
        if part.stat().st_size > LIMIT:
            raise ValueError("Archive exceeds 128 MiB.")
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)
    return {"file": str(dest), "bytes": dest.stat().st_size}


def _validate_links(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "url" and child and not re.match(r"^https?://", child, re.I):
                raise ValueError("Invalid source link.")
            _validate_links(child)
    elif isinstance(value, list):
        for child in value:
            _validate_links(child)


def restore(data: bytes, folder: Path):
    """Populate a new private directory. Caller publishes it only after successful validation."""
    try:
        return _restore(data, folder)
    except (zipfile.BadZipFile, zlib.error, KeyError, TypeError, AttributeError, IndexError,
            RuntimeError, OverflowError, UnicodeError, EOFError, json.JSONDecodeError) as exc:
        raise ValueError("Damaged review. Choose a ZIP made with Export portable review.") from exc


def _restore(data, folder):
    if len(data) > LIMIT:
        raise ValueError("Archive exceeds 128 MiB.")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if len(z.filelist) != 2 or "review.json" not in z.namelist():
            raise ValueError("Choose Export portable review on the other computer, not Share report only.")
        if (z.getinfo("review.json").file_size > DATA_LIMIT or sum(e.file_size for e in z.filelist) > LIMIT
                or any(e.compress_type not in (0, 8) or e.flag_bits & 1 for e in z.filelist)):
            raise ValueError("Oversized or unsupported archive.")
        obj = json.loads(z.read("review.json"))
        if obj["version"] != VERSION:
            raise ValueError("Unsupported portable review version.")
        _validate_links(obj)
        result = RunResult.model_validate(obj["result"])
        doc = result.document
        if doc.format not in ("docx", "pdf"):
            raise ValueError("Unsupported manuscript format.")
        paper = folder / ("manuscript." + doc.format)
        raw = z.read(paper.name)
        _check_paper(doc, raw)
    for match in result.matches:
        if not isinstance(match["words"], int) or (match["page"] is not None and not isinstance(match["page"], int)):
            raise ValueError("Invalid source passage.")
    if any(not re.fullmatch("[a-f0-9]{64}", s["sha"]) for s in result.sources):
        raise ValueError("Invalid source identifier.")
    accepted, answers = obj["accepted"], obj["answers"]
    ids = {f.id: f for f in result.findings}
    if (not isinstance(accepted, list) or not isinstance(answers, dict)
            or len(set(accepted)) != len(accepted) or not set(accepted) <= ids.keys()):
        raise ValueError("Invalid accepted changes.")
    for fid, answer in answers.items():
        if (fid not in ids or ids[fid].kind not in QUESTIONS or answer["choice"] not in ("keep", "later", "revise")
                or not isinstance(answer["text"], str) or len(answer["text"]) > 4000):
            raise ValueError("Invalid author answer.")
    for fid in accepted:
        if ids[fid].kind != "editorial" and answers.get(fid, {}).get("choice") != "revise":
            raise ValueError("Unknown accepted correction.")
    manual, history = obj.get("manual", {}), obj.get("history", [])
    pids = {p.id for p in doc.paragraphs}
    if not isinstance(manual, dict) or not isinstance(history, list) or not manual.keys() <= pids:
        raise ValueError("Invalid change log.")
    for entry in history:
        if (entry["pid"] not in pids or not isinstance(entry["time"], (int, float))
                or not all(isinstance(entry[k], str) for k in ("before", "after", "action"))):
            raise ValueError("Invalid change log.")
    paper.write_bytes(raw)
    doc.path = result.manifest["paper"] = str(paper)
    view, _ = researcher_view(result, accepted=accepted)
    run = folder / "run.json"
    run.write_text(result.model_dump_json(), encoding="utf-8")
    (folder / "accepted.json").write_text(json.dumps(accepted))
    (folder / "answers.json").write_text(json.dumps(answers))
    if manual:
        from ..output.revisions import revised_document
        revised_document(result.model_dump(mode="json"), accepted, answers, manual)
    (folder / "author-edits.json").write_text(json.dumps(dict(manual=manual, history=history)))
    report = write_report(result, folder / "report.html", accepted=accepted)
    from ..output.annotate import write_annotated

    try:
        annotated = write_annotated(doc, view.findings, folder)
    except Exception:
        annotated = {"error": "Could not recreate the annotated copy."}
    summary = dict(view.scores, title=doc.title, format=doc.format, paper=str(paper), report=str(report),
                   run_json=str(run), groups=group_counts(view.findings), annotated=annotated, imported=True)
    return summary, result.manifest.get("profile")
