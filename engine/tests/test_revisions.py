import hashlib
import json
import os
import time
from pathlib import Path

import pytest
from docx import Document

from review_engine.output.revisions import revisions
from test_server import call, srv  # noqa: F401


def edit(fid, pid, text, before, after):
    start = text.index(before)
    return dict(id=fid, kind="editorial", severity="minor", title="Grammar", message="Check agreement.",
                suggestion=f"{before} → {after}", data=dict(replacement=after),
                location=dict(paragraph_id=pid, start=start, end=start+len(before), text=before))


def test_docx_copy(tmp_path):
    original = tmp_path / "source.docx"
    d = Document()
    p = d.add_paragraph()
    p.add_run("This").bold = True
    p.add_run(" are good [1].")
    table = d.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Value"
    table.cell(0, 1).text = "Two case"
    d.save(original)
    raw = original.read_bytes()
    row = "Value | Two case"
    data = dict(document=dict(path=str(original), format="docx", sha256=hashlib.sha256(raw).hexdigest(),
                              paragraphs=[dict(id="p0000", text=p.text), dict(id="p0001", text=row)],
                              citations=[dict(paragraph_id="p0000", start=14, end=17)]),
                findings=[edit("a","p0000",p.text,"This are","This is"),
                          edit("b","p0001",row,"Two case","Two cases"),
                          edit("c","p0000",p.text,"are good","is fine"),
                          edit("d","p0000",p.text,"[1]","[3]")])
    (tmp_path/"run.json").write_text(json.dumps(data))
    for fid in "ab":
        revisions(tmp_path, dict(action="accept", id=fid))
    for fid in ("c", "d", "unknown"):
        with pytest.raises(ValueError):
            revisions(tmp_path, dict(action="accept", id=fid))
    assert revisions(tmp_path)["accepted"] == ["a","b"]
    result = Document(revisions(tmp_path, dict(action="export"))["file"])
    assert result.paragraphs[0].text == "This is good [1]."
    assert result.paragraphs[0].runs[0].bold
    assert result.tables[0].cell(0,1).text == "Two cases"
    assert original.read_bytes() == raw
    assert revisions(tmp_path, dict(action="undo", id="a"))["accepted"] == ["b"]
    original.write_bytes(raw + b"changed")
    with pytest.raises(ValueError, match="changed"):
        revisions(tmp_path, dict(action="export"))


@pytest.mark.skipif(not os.getenv("REVIEW_BROWSER"), reason="requires Chromium")
def test_accept_from_paper_and_undo_in_dialog(srv, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    from review_engine.report.html import write_report
    from review_engine.review.pipeline import RunResult

    base, app = srv
    opened = []
    monkeypatch.setattr("review_engine.server.open_path", lambda path, reveal: opened.append(path))
    d = Document()
    d.add_heading("Introduction", 1)
    text = "This are an example of a sentence with a small grammar issue [1]."
    d.add_paragraph(text)
    d.add_heading("References", 1)
    d.add_paragraph("1. Doe J. Example publication. J Test. 2020, 1:1-2. doi:10.1234/example")
    paper = tmp_path/"example.docx"
    d.save(paper)
    _, run = call(base, "/api/runs", "POST", {"paper": str(paper), "privacy": 0, "ai": False})
    r = app.runs.get(run["id"])
    for _ in range(300):
        if r.status == "done":
            break
        time.sleep(.1)
    path = r.dir/"run.json"
    data = json.loads(path.read_text())
    data["references"][0]["registered_title"] = "Example publication"
    data["findings"] = [edit("abc","p0001",text,"This are","This is")]
    path.write_text(json.dumps(data))
    write_report(RunResult.model_validate(data), r.dir/"report.html")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ["REVIEW_BROWSER"])
        page = browser.new_page()
        page.set_default_timeout(4000)
        page.goto(base + "/?token=tok")
        page.click(".hist")
        frame = page.frame_locator("#report")
        frame.locator('[data-tab="paper"]').click()
        language = frame.locator('#docbar .seg button[data-g="language"]')
        assert language.inner_text().strip() == "Language 1"
        language.click()
        assert frame.locator('.counter.g-language').get_attribute("aria-pressed") == "false"
        language.click()
        assert not frame.locator("#docbar .verdict").count()
        frame.locator("#tab-paper .fl").first.click()
        link = frame.locator("#detail .basis a").last
        assert link.get_attribute("href") == "https://doi.org/10.1234/example"
        assert "Verified" in frame.locator("#detail .basis").inner_text()
        frame.locator("#detail [data-edit]").click()
        frame.locator("#detail [data-edit]:has-text('Undo')").wait_for()
        assert frame.locator(".applied").inner_text() == "This is"
        with page.expect_response("**/api/open"):
            frame.locator("[data-revised]").click()
        assert Document(Path(opened[0])).paragraphs[1].text.startswith("This is")
        page.click("#open-review")
        assert page.locator("#review .basis a").last.get_attribute("href") == "https://doi.org/10.1234/example"
        page.click("#review [data-edit]:has-text('Undo')")
        page.wait_for_selector("#review [data-edit]:has-text('Accept change')")
        page.click("#review-close")
        frame.locator("#detail [data-edit]:has-text('Accept change')").wait_for()
        assert not frame.locator(".applied").count()
        question = dict(id="claim", kind="claim_not_supported", severity="minor", origin="ai",
                        title="Uncertain", message="Evidence unclear", location=dict(
                            paragraph_id="p0001", start=0, end=len(text), text=text))
        data["findings"].append(question)
        path.write_text(json.dumps(data))
        write_report(RunResult.model_validate(data), r.dir/"report.html")
        page.reload()
        page.click(".hist")
        q = frame.locator("#flist [data-question]")
        q.locator('[data-choice="keep"]').click()
        q.get_by_text("Original kept", exact=True).wait_for()
        assert not q.locator("textarea").count()
        assert revisions(r.dir)["answers"][question["id"]] == {"choice": "keep", "text": ""}
        q.get_by_text("Add reason (optional)").click()
        q.locator("textarea").fill("Supported by table 2.")
        q.locator('[data-choice="save"]').click()
        q.get_by_text("Supported by table 2.").wait_for()
        assert not frame.locator("[data-revised]").is_visible()
        page.click("#open-review")
        page.select_option("#review select", "questions")
        page.get_by_text("Supported by table 2.").wait_for()
        page.click('#review [data-choice="revise"]')
        revision = text.replace("This are", "This is")
        page.fill("#review textarea", revision)
        page.click('#review [data-choice="save"]')
        page.wait_for_selector("#review ins")
        assert not page.is_visible("#review [data-revised]")
        page.click('#review [data-choice="apply"]')
        page.wait_for_selector("#review mark.applied")
        with page.expect_response("**/api/open"):
            page.click("#review [data-revised]")
        assert Document(opened[-1]).paragraphs[1].text == revision
        page.click("#review-close")
        q.get_by_text("Undo", exact=True).wait_for()
        q.get_by_text("Undo", exact=True).click()
        q.get_by_text("Decide later").click()
        q.get_by_text("Open · revisit later").wait_for()
        browser.close()
