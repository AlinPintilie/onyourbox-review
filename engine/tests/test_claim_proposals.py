import json
import os
import time

import pytest
from docx import Document

from review_engine.ai.stage import claim_proposal
from review_engine.output.revisions import revisions
from review_engine.review.researcher import title_already_present
from test_server import call, srv  # noqa: F401


def test_proposal_guardrails():
    original = "The sample contained 40 records [1]."
    quote = "We included 44 records."
    good = "The sample contained 44 records [1]."
    assert claim_proposal(original, good, quote) == good
    for bad in [original, good.replace("44", "55"), good.replace("[1]", "[2]"), "", None]:
        assert not claim_proposal(original, bad, quote)
    assert not claim_proposal(original, good, "")
    assert title_already_present("Doe J. A study of lake temperatures. 2025.", "A Study of Lake Temperatures")
    assert not title_already_present("Doe J. A study of lake temperatures.", "A study of ocean temperatures")


@pytest.mark.skipif(not os.getenv("REVIEW_BROWSER"), reason="requires Chromium")
def test_approve_edit_and_undo(srv, tmp_path):
    from playwright.sync_api import sync_playwright

    base, app = srv
    d = Document()
    d.add_heading("Stream monitoring", 0)
    text = "The sample contained 40 records [1]."
    d.add_paragraph(text)
    d.add_heading("References", 1)
    d.add_paragraph("1. Doe J. Example publication. J Test. 2020, 1:1-2.")
    paper = tmp_path / "paper.docx"
    d.save(paper)
    _, run = call(base, "/api/runs", "POST", {"paper": str(paper), "privacy": 0, "ai": False})
    r = app.runs.get(run["id"])
    for _ in range(150):
        if r.status == "done":
            break
        time.sleep(.05)
    path = r.dir / "run.json"
    data = json.loads(path.read_bytes())
    proposal = text.replace("40", "44")
    data["findings"] = [dict(id="demo", kind="claim_number_mismatch", title="Check number",
        severity="major", message="Review the count.", reference_index=1, data={},
        ai=dict(evidence_verified=True, proposal=proposal),
        evidence=[dict(source_id="ref:1", text="We included 44 records.")],
        location=dict(paragraph_id="p0001", start=0, end=len(text), text=text))]
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="proposal has changed"):
        revisions(r.dir, dict(action="approve", id="demo", text="Wrong draft"))
    assert not revisions(r.dir)["accepted"]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ["REVIEW_BROWSER"])
        page = browser.new_page()
        page.set_default_timeout(5000)
        page.goto(base + "/?token=tok")
        page.click(".hist")
        page.click("#open-review")
        page.select_option("#review select", "fix")
        page.click("#review-detail [data-choice=approve]")
        page.wait_for_selector("#review mark.applied")
        assert page.inner_text("#review mark.applied") == proposal
        page.click("#review-detail [data-choice=apply]")
        page.click("#review-detail [data-choice=revise]")
        assert page.input_value("#review-detail textarea") == proposal
        custom = proposal.replace("contained", "included")
        page.fill("#review-detail textarea", custom)
        page.click("#review-detail [data-choice=save]")
        page.click("#review-detail [data-choice=apply]")
        page.wait_for_selector("#review mark.applied")
        assert page.inner_text("#review mark.applied") == custom
        browser.close()
    assert Document(revisions(r.dir, {"action":"export"})["file"]).paragraphs[1].text == custom
    assert Document(paper).paragraphs[1].text == text
