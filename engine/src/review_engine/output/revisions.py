"""Apply only explicitly accepted language edits to a fresh copy of the checked DOCX."""

import hashlib
import io
import json
import tempfile
import threading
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


def revised_document(data, accepted, answers=None):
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


def revisions(folder: Path, request=None):
    with _lock:
        state = folder / "accepted.json"
        ids = set(json.loads(state.read_text())) if state.exists() else set()
        notes = folder / "answers.json"
        answers = json.loads(notes.read_bytes()) if notes.exists() else {}
        if request is not None:
            action = request.get("action")
            fid = request.get("id")
            if action == "answer":
                choice, text = request.get("choice"), request.get("text", "")
                if not isinstance(fid, str) or fid in ids:
                    raise ValueError("Undo the applied edit before changing your answer.")
                if choice not in ("keep", "revise", "later") or not isinstance(text, str) or len(text) > 4000:
                    raise ValueError("Invalid answer.")
                data = json.loads((folder / "run.json").read_bytes())
                f = next((f for f in data["findings"] if f["id"] == fid and f["kind"] in QUESTIONS), None)
                if not f or not f.get("location"):
                    raise ValueError("No matching question.")
                if choice != "later" and not text.strip():
                    raise ValueError("Enter your reason or proposed wording.")
                if choice == "revise" and text.strip() == f["location"]["text"].strip():
                    raise ValueError("Change the wording or choose Keep original.")
                answers[fid] = {"choice": choice, "text": text.strip()}
                tmp = notes.with_suffix(".tmp")
                tmp.write_text(json.dumps(answers))
                tmp.replace(notes)
                return {"accepted": sorted(ids), "answers": answers}
            if action == "export" and ids:
                word = revised_document(json.loads((folder / "run.json").read_text()), ids, answers)
                with tempfile.NamedTemporaryFile(dir=folder, prefix="Revised-", suffix=".docx", delete=False) as out:
                    word.save(out)
                return {"file": out.name}
            if action not in ("accept", "undo") or not isinstance(fid, str):
                raise ValueError("Choose a correction first.")
            if action == "accept":
                ids.add(fid)
                revised_document(json.loads((folder / "run.json").read_text()), ids, answers)
            else:
                ids.discard(fid)
            tmp = state.with_suffix(".tmp")
            tmp.write_text(json.dumps(sorted(ids)))
            tmp.replace(state)
        return {"accepted": sorted(ids), "answers": answers}
