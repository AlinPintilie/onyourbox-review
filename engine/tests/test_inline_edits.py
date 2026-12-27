import os
from pathlib import Path

import pytest
from docx import Document

from review_engine.output.revisions import revisions
from review_engine.report.portable import export_portable, restore
from test_portable import sample
from test_server import srv  # noqa: F401


def test_manual_transfer(srv, tmp_path):
    r = sample(*srv, tmp_path)
    original = Document(r.options.paper).paragraphs[2].text
    text = original
    change = dict(action="edit", pid="p0002", before=text, text=text.replace("shape", "influence"))
    saved = revisions(r.dir, change)
    assert saved["history"][0]["before"] == text
    with pytest.raises(ValueError, match="changed"):
        revisions(r.dir, change)
    with pytest.raises(ValueError, match="citation"):
        revisions(r.dir, dict(change, before=change["text"], text=change["text"].replace("[1]", "[9]")))
    dest = tmp_path / "imported"
    dest.mkdir()
    restore(Path(export_portable(r.dir)["file"]).read_bytes(), dest)
    assert revisions(dest) == saved
    assert Document(revisions(dest, {"action":"export"})["file"]).paragraphs[2].text == change["text"]
    reset = revisions(dest, dict(action="reset", pid="p0002", before=change["text"]))
    assert not reset["manual"] and len(reset["history"]) == 2
    assert Document(r.options.paper).paragraphs[2].text == original


@pytest.mark.skipif(not os.getenv("REVIEW_BROWSER"), reason="requires Chromium")
def test_inline_edit(srv, tmp_path):
    from playwright.sync_api import sync_playwright
    r = sample(*srv, tmp_path)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ["REVIEW_BROWSER"])
        page = browser.new_page()
        page.set_default_timeout(5000)
        page.goto(srv[0] + "/?token=tok")
        page.click(".hist")
        page.click("#open-review")
        page.click("#edit-text")
        page.locator("#review article p").filter(has_text="Gut bacteria shape").first.click()
        area = page.locator("#review article textarea")
        before = area.input_value()
        after = before.replace("shape", "influence")
        area.fill(after)
        page.click("#review article button.primary")
        page.wait_for_selector("#review article .manual")
        page.click("#review-close")
        page.click("#open-review")
        assert page.inner_text("#review article .manual") == after
        page.click("#change-log")
        assert page.inner_text("#change-entries ins") == after
        page.click("#change-entries button")
        assert area.input_value() == before
        page.get_by_text("Reset paragraph", exact=True).click()
        page.wait_for_selector("#review article textarea", state="detached")
        assert not revisions(r.dir)["manual"]
        browser.close()


def test_manual_after_approval(tmp_path):
    import json
    from test_revisions import edit
    from review_engine.service import review, ReviewOptions

    file = tmp_path / "source.docx"
    doc = Document()
    doc.add_heading("Study", 0)
    text = "These is the original text."
    doc.add_paragraph(text)
    doc.save(file)
    folder = tmp_path / "run"
    review(ReviewOptions(paper=str(file), ai=False, privacy=0, library=str(tmp_path / "library")), folder)
    path = folder / "run.json"
    data = json.loads(path.read_bytes())
    data["findings"] = [edit("a", "p0001", text, "These", "This")]
    path.write_text(json.dumps(data))
    revisions(folder, dict(action="accept", id="a"))
    preview = text.replace("These", "This")
    revised = preview.replace("original", "updated")
    revisions(folder, dict(action="edit", pid="p0001", before=preview, text=revised))
    assert Document(revisions(folder, dict(action="export"))["file"]).paragraphs[1].text == revised
    revisions(folder, dict(action="reset", pid="p0001", before=revised))
    assert Document(revisions(folder, dict(action="export"))["file"]).paragraphs[1].text == preview
    assert [entry["action"] for entry in revisions(folder)["history"]] == ["accept", "edit", "reset"]
