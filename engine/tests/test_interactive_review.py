"""Optional UI smoke test. Install playwright and set REVIEW_BROWSER to a Chromium executable."""

import json
import os
import time

import pytest

from test_server import _paper, call, srv  # noqa: F401


@pytest.mark.skipif(not os.getenv("REVIEW_BROWSER"), reason="requires a Chromium browser")
def test_manuscript_from_history(srv, tmp_path):
    from playwright.sync_api import sync_playwright

    from docx import Document

    base, app = srv
    paper = _paper(tmp_path)
    doc = Document(paper)
    doc.paragraphs[2].text = (
        "Gut bacteria shape the brain through several pathways [1]. "
        "Recent studies have examined how microbial metabolites influence neural signalling [2]. "
        "The relative contribution of each pathway remains unclear."
    )
    doc.save(paper)
    code, run = call(base, "/api/runs", "POST", {"paper": str(paper), "privacy": 0, "ai": False})
    assert code == 201
    r = app.runs.get(run["id"])
    for _ in range(300):
        if r.status in ("done", "failed"):
            break
        time.sleep(0.1)
    assert r.status == "done"
    path = r.dir / "run.json"
    data = json.loads(path.read_text())
    assert data["findings"]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ["REVIEW_BROWSER"])
        page = browser.new_page(viewport={"width": 1000, "height": 720})
        page.set_default_timeout(4000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(base + "/?token=tok")
        page.click(".hist")
        page.click("#open-review")
        page.wait_for_selector("#review[open]")
        assert "Gut bacteria shape" in page.inner_text("#review article")
        assert page.locator("#review nav button").count() == len(data["findings"])
        page.click("#review-close")
        assert page.is_visible("#report") and page.is_visible("#open-annotated")

        p = data["document"]["paragraphs"][0]
        p["text"] = "🧪 <b>sample</b>"
        data["findings"] = [
            dict(kind="reviewer_comment", id="a", title="First", severity="major", message="Check", suggestion="Edit",
                 location=dict(paragraph_id=p["id"], start=5, end=11, text="sample")),
            dict(kind="missing_section", id="b", title="Second", severity="minor", message="General"),
            dict(kind="reference_missing", id="c", title="Third", severity="minor", message="Check reference", reference_index=1),
        ]
        path.write_text(json.dumps(data))
        page.click("#open-review")
        assert page.inner_text("#review mark") == "sample"
        assert not page.locator("#review article b").count()
        page.click("#review-next")
        assert "No linked passage" in page.inner_text("#review-detail")
        assert not page.locator("#review mark").count()
        page.click("#review-next")
        assert "Doe J" in page.inner_text("#review .selected")
        page.click("#review article .linked >> nth=0")
        assert page.inner_text("#review mark") == "sample"
        page.select_option("#review select", "check")
        assert page.locator("#review nav button").count() == 2
        page.keyboard.press("Escape")
        page.wait_for_selector("#review", state="hidden")
        assert not errors
        browser.close()
