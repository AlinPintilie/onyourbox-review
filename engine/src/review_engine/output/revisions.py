"""Apply only explicitly accepted language edits to a fresh copy of the checked DOCX."""

import hashlib
import io
import json
import tempfile
import threading
import time
from difflib import SequenceMatcher
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table

from ..ingest.docx_reader import _iter_block_items, _paragraph_text, paragraph_runs

from ..review.researcher import QUESTIONS

_lock = threading.Lock()


def _blocks(word):
    """Match read_blocks, with offsets for the individual paragraphs of table cells."""
    for block in _iter_block_items(word):
        if not isinstance(block, Table):
            text = _paragraph_text(block)[0]
            if text.strip():
                yield text, [(0, block)]
            continue
        for row in block.rows:
            text, parts, seen = "", [], set()
            for cell in row.cells:
                if cell._tc in seen or not cell.text.strip():
                    continue
                seen.add(cell._tc)
                if text:
                    text += " | "
                offset = len(text) - (len(cell.text) - len(cell.text.lstrip()))
                for par in cell.paragraphs:
                    if par.text == _paragraph_text(par)[0]:
                        parts.append((offset, par))
                    offset += len(par.text) + 1
                text += cell.text.strip()
            if text:
                yield text, parts


def _patch(par, start, end, value):
    """Edit a text-only run. Never flatten links, fields, pictures or formatting."""
    pos = 0
    for run in paragraph_runs(par):
        right = pos + len(run.text)
        if pos <= start <= end <= right and right > pos:
            if (run._r.getparent() is not par._p or par._p.xpath(".//w:fldChar")
                    or any(child.tag not in (qn("w:t"), qn("w:rPr")) for child in run._r)):
                break
            run.text = run.text[:start-pos] + value + run.text[end-pos:]
            return
        pos = right
    raise ValueError("This change crosses formatting or a protected field. Edit it manually in Word.")


def revised_document(data, accepted, answers=None, manual=None):
    doc = data["document"]
    if doc["format"] != "docx":
        raise ValueError("A DOCX original is required.")
    source = Path(doc["path"]).read_bytes()
    if hashlib.sha256(source).hexdigest() != doc["sha256"]:
        raise ValueError("The original has changed. Check the new version before applying edits.")
    word = Document(io.BytesIO(source))
    blocks = list(_blocks(word))
    paragraphs = {p["id"]: p["text"] for p in doc["paragraphs"]}
    edits = {}
    for f in data["findings"]:
        if f["id"] not in accepted:
            continue
        loc = f.get("location")
        new = f.get("data", {}).get("replacement")
        if f["kind"] in QUESTIONS:
            answer = (answers or {}).get(f["id"], {})
            new = answer.get("text") if answer.get("choice") == "revise" else None
        elif f["kind"] != "editorial":
            new = None
        if not loc or not new or f["id"] in edits:
            raise ValueError("No unique language replacement for this finding.")
        pid, a, b = loc["paragraph_id"], loc["start"], loc["end"]
        text = paragraphs[pid]
        if not pid.startswith("p") or not 0 <= a < b <= len(text) or text[a:b] != loc["text"]:
            raise ValueError("Cannot verify the original passage.")
        edits[f["id"]] = (pid, a, b, new)
    if len(edits) != len(accepted):
        raise ValueError("Unknown language correction.")

    for pid, replacement in (manual or {}).items():
        if pid not in paragraphs or not pid.startswith("p") or not pid[1:].isdigit():
            raise ValueError("This paragraph cannot be edited.")
        if not isinstance(replacement, str) or not replacement.strip() or len(replacement) > 16000:
            raise ValueError("Enter a nonempty paragraph of up to 16,000 characters.")
        # An author edit starts from the preview, including any previously accepted suggestions.
        edits = {key: v for key, v in edits.items() if v[0] != pid}
        edits[("manual", pid)] = (pid, 0, len(paragraphs[pid]), replacement)

    # Original offsets remain valid when working from the end of each paragraph.
    limit, expected = {}, {}
    for pid, a, b, new in sorted(edits.values(), reverse=True):
        if b > limit.get(pid, b):
            raise ValueError("Overlapping corrections. Undo the other one first.")
        limit[pid] = a
        text = paragraphs[pid]
        i = int(pid[1:])
        if i >= len(blocks) or blocks[i][0].count(text) != 1:
            raise ValueError("Cannot locate this paragraph unambiguously in Word.")
        raw, parts = blocks[i]
        shift = raw.index(text)
        before = expected.get(i, raw)
        expected[i] = before[:a + shift] + new + before[b + shift:]
        for tag, x, y, u, v in reversed(SequenceMatcher(None, text[a:b], new, autojunk=False).get_opcodes()):
            if tag == "equal":
                continue
            start, end = a + x, a + y
            if any(c["paragraph_id"] == pid and c["start"] < end and start < c["end"] for c in doc["citations"]):
                raise ValueError("This edit would change a citation. Check it manually in Word.")
            for offset, par in parts:
                s, e = start + shift - offset, end + shift - offset
                if 0 <= s <= e <= len(_paragraph_text(par)[0]):
                    _patch(par, s, e, new[u:v])
                    break
            else:
                raise ValueError("Cannot safely apply this change across table cells.")
    actual = [text for text, _ in _blocks(word)]
    if len(actual) != len(blocks) or any(text != expected.get(i, blocks[i][0]) for i, text in enumerate(actual)):
        raise ValueError("The Word preview differs from the accepted changes. Edit this passage manually.")
    return word


def _preview(data, pid, ids, answers):
    text = next((p["text"] for p in data["document"]["paragraphs"] if p["id"] == pid), None)
    if text is None:
        raise ValueError("Unknown paragraph.")
    edits = []
    for finding in data["findings"]:
        loc = finding.get("location") or {}
        if finding["id"] in ids and loc.get("paragraph_id") == pid:
            replacement = (answers.get(finding["id"], {}).get("text") or finding["data"]["replacement"])
            edits.append((loc["start"], loc["end"], replacement))
    for a, b, replacement in sorted(edits, reverse=True):
        text = text[:a] + replacement + text[b:]
    return text


def revisions(folder: Path, request=None):
    with _lock:
        state = folder / "accepted.json"
        ids = set(json.loads(state.read_text())) if state.exists() else set()
        notes = folder / "answers.json"
        answers = json.loads(notes.read_bytes()) if notes.exists() else {}
        journal = folder / "author-edits.json"
        changes = json.loads(journal.read_bytes()) if journal.exists() else {"manual": {}, "history": []}
        manual = changes["manual"]

        def snapshot():
            return dict(accepted=sorted(ids), answers=answers, **changes)

        def record(pid, before, after, action):
            if before == after:
                return
            changes["history"].append(dict(pid=pid, before=before, after=after, action=action, time=time.time()))
            tmp = journal.with_suffix(".tmp")
            tmp.write_text(json.dumps(changes))
            tmp.replace(journal)

        if request is not None:
            action = request.get("action")
            fid = request.get("id")
            data = json.loads((folder / "run.json").read_bytes())
            if action in ("edit", "reset"):
                pid = request.get("pid")
                base = _preview(data, pid, ids, answers)
                before = manual.get(pid, base)
                if request.get("before") != before:
                    raise ValueError("This paragraph has changed. Reopen the manuscript before editing.")
                after = request.get("text") if action == "edit" else base
                if after == base:
                    manual.pop(pid, None)
                else:
                    manual[pid] = after
                revised_document(data, ids, answers, manual)
                record(pid, before, after, action)
                return snapshot()
            if action in ("accept", "approve", "undo"):
                finding = next((f for f in data["findings"] if f["id"] == fid), None)
                if not finding or not finding.get("location"):
                    raise ValueError("Unknown change.")
                pid = finding["location"]["paragraph_id"]
                if pid in manual:
                    raise ValueError("This paragraph has manual edits. Edit it directly or reset it first.")
                before = _preview(data, pid, ids, answers)
            if action in ("answer", "approve"):
                choice = "revise" if action == "approve" else request.get("choice")
                text = request.get("text", "")
                if not isinstance(fid, str) or fid in ids:
                    raise ValueError("Undo the applied edit before changing your answer.")
                if choice not in ("keep", "revise", "later") or not isinstance(text, str) or len(text) > 4000:
                    raise ValueError("Invalid answer.")
                f = next((f for f in data["findings"] if f["id"] == fid and f["kind"] in QUESTIONS), None)
                if not f or not f.get("location"):
                    raise ValueError("No matching question.")
                if action == "approve":
                    text = (f.get("data", {}).get("source_review") or {}).get("proposal") or (f.get("ai") or {}).get("proposal")
                    if not isinstance(text, str) or not text.strip() or len(text) > 4000 or text != request.get("text"):
                        raise ValueError("The proposal has changed. Reopen this review.")
                if choice == "revise" and not text.strip():
                    raise ValueError("Enter your proposed wording.")
                if choice == "revise" and text.strip() == f["location"]["text"].strip():
                    raise ValueError("Change the wording or choose Keep original.")
                answers[fid] = {"choice": choice, "text": text.strip()}
                if action == "approve":
                    ids.add(fid)
                    revised_document(data, ids, answers, manual)
                tmp = notes.with_suffix(".tmp")
                tmp.write_text(json.dumps(answers))
                tmp.replace(notes)
                if action == "answer":
                    return snapshot()
            if action == "export" and (ids or manual):
                word = revised_document(data, ids, answers, manual)
                with tempfile.NamedTemporaryFile(dir=folder, prefix="Revised-", suffix=".docx", delete=False) as out:
                    word.save(out)
                return {"file": out.name}
            if action not in ("accept", "undo", "approve") or not isinstance(fid, str):
                raise ValueError("Choose a correction first.")
            if action == "accept":
                ids.add(fid)
                revised_document(data, ids, answers, manual)
            elif action == "undo":
                ids.discard(fid)
            tmp = state.with_suffix(".tmp")
            tmp.write_text(json.dumps(sorted(ids)))
            tmp.replace(state)
            record(pid, before, _preview(data, pid, ids, answers), action)
        return snapshot()
