import io
import json
import os
import time
import zipfile
from pathlib import Path

import httpx
import pytest
from docx import Document

from review_engine.output.revisions import revisions
from review_engine.server import Runs
from test_revisions import edit
from test_server import _paper, call, srv  # noqa: F401


def sample(base, app, folder):
    paper = _paper(folder)
    _, run = call(base, "/api/runs", "POST", {"paper": str(paper), "privacy": 0, "ai": False})
    r = app.runs.get(run["id"])
    for _ in range(100):
        if r.status == "done":
            return r
        time.sleep(.05)
    pytest.fail("Review did not finish")


def test_portable_roundtrip(srv, tmp_path):
    base, app = srv
    r = sample(base, app, tmp_path)
    path = r.dir / "run.json"
    data = json.loads(path.read_bytes())
    p = data["document"]["paragraphs"][2]
    first = edit("a", p["id"], p["text"], "shape", "influence")
    second = dict(first, id="b", kind="claim_needs_citation")
    data.update(findings=[first, second], network_log=[{"url": "private-token"}])
    data["manifest"]["llm"] = {"api_key": "private-token"}
    path.write_text(json.dumps(data))
    revisions(r.dir, dict(action="accept", id="a"))
    revisions(r.dir, dict(action="answer", id="b", choice="keep", text="Checked this."))
    status, info = call(base, f"/api/runs/{r.id}/portable", "POST")
    assert status == 200
    blob = Path(info["file"]).read_bytes()
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        assert set(z.namelist()) == {"review.json", "manuscript.docx"}
        payload = z.read("review.json")
        assert b"private-token" not in payload and str(tmp_path).encode() not in payload
        manuscript = z.read("manuscript.docx")
    Path(r.options.paper).unlink()
    api = base + "/api/import"
    assert httpx.post(api, content=blob).status_code == 401
    with httpx.Client(headers={"X-Token": "tok"}) as client:
        for _ in range(2):
            res = client.post(api, content=blob)
            assert res.status_code == 201
            copied = app.runs.get(res.json()["id"])
            assert copied.options.privacy == 0 and not copied.options.ai
            assert revisions(copied.dir) == revisions(r.dir)
            word = Document(revisions(copied.dir, {"action": "export"})["file"])
            assert "influence" in word.paragraphs[2].text
        assert len(Runs(app.runs.root).all()) == 3
        before = set(app.runs.root.iterdir())
        for name, raw in [("../escape", manuscript), ("manuscript.docx", b"changed")]:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr("review.json", payload)
                z.writestr(name, raw)
            assert client.post(api, content=buf.getvalue()).status_code == 400
        assert client.post(api, content=b"broken").status_code == 400
        assert set(app.runs.root.iterdir()) == before


@pytest.mark.skipif(not os.getenv("REVIEW_BROWSER"), reason="requires Chromium")
def test_portable_ui(srv, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright

    base, app = srv
    r = sample(base, app, tmp_path)
    monkeypatch.setattr("review_engine.server.open_path", lambda *args: None)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ["REVIEW_BROWSER"])
        page = browser.new_page()
        page.set_default_timeout(5000)
        page.goto(base + "/?token=tok")
        page.click(".hist")
        page.click("#share")
        with page.expect_response("**/portable"):
            page.click("#export-portable")
        with page.expect_file_chooser() as picker:
            page.click("#import-review")
        picker.value.set_files(r.dir / "portable-review.zip")
        page.wait_for_selector(".hist.active[data-id*='-import-']")
        page.click("#open-review")
        page.wait_for_selector("#review[open] article")
        assert "Gut bacteria" in page.inner_text("#review article")
        browser.close()
