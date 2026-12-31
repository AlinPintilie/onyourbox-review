"""Integration across document parsing, comparison, report, CLI, authenticated UI and mocked HTTP."""
import io
import json
import os
import shutil
import zipfile
from pathlib import Path

import httpx
import pytest
from docx import Document
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from typer.testing import CliRunner

from review_engine.cli import app
from review_engine.config import RunConfig
from review_engine.fetch.http import Net, PrivacyError
from review_engine.fetch.scholarly import EUROPEPMC, PMC_OA_BUCKET, search_open_articles
from review_engine.library.store import SourceLibrary
from review_engine.report.export import export_run
from review_engine.report.portable import export_portable
from review_engine.review.pipeline import run
from review_engine.service import OptionsError, ReviewOptions, build_config, review
from test_server import call, srv  # noqa: F401

LEFT = "Winter storms transport fine sediment"
RIGHT = "across the shallow coastal shelf"
TEXT = LEFT + " " + RIGHT


def paper(tmp_path, title="Field observations", parts=(LEFT, RIGHT)):
    doc = Document()
    doc.add_heading(title, 0)
    doc.add_heading("Results", 1)
    for text in parts:
        doc.add_paragraph(text)
    result = tmp_path / "study.docx"
    doc.save(result)
    return result


def source(tmp_path, text=TEXT, name="coast.txt", origin="user", meta=None):
    f = tmp_path / name
    f.write_text(text)
    lib = SourceLibrary(tmp_path / "home/library")
    try:
        return lib.add_file(f, origin=origin, meta=meta)
    finally:
        lib.close()


def offline(tmp_path, **options):
    return RunConfig(privacy_level=0, library_dir=tmp_path / "home/library", **options)


def test_selective_archive_end_to_end_and_same_paper_excluded(tmp_path):
    doc = paper(tmp_path)
    src = source(tmp_path)
    source(tmp_path, TEXT + " during winter", "other.txt")
    lib = SourceLibrary(offline(tmp_path).library_dir)
    lib.add_file(doc)
    lib.close()
    assert run(doc, None, offline(tmp_path)).sources == []
    cfg = offline(tmp_path, library_ids=[src.sha[:12], src.sha])
    result = run(doc, None, cfg)
    assert [r["sha"] for r in result.sources] == [src.sha]
    assert result.scores["matched_words"] == 10 and result.scores["similarity_percent"] == 100
    assert len(result.findings) >= 2
    assert [m["source_text"] for m in result.matches] == [LEFT, RIGHT]
    assert result.network_log == []
    assert len(run(doc, None, offline(tmp_path), all_library=True).sources) == 2
    with pytest.raises(ValueError, match="unavailable"):
        run(doc, None, offline(tmp_path, library_ids=["f" * 64]))


def test_prior_priority_and_duplicates(tmp_path):
    doc = paper(tmp_path)
    src = source(tmp_path)
    prior = tmp_path / "own"
    prior.mkdir()
    shutil.copy(doc, prior)
    for name in ("own.txt", "duplicate.txt"):
        (prior / name).write_text(TEXT)
    result = run(doc, prior, offline(tmp_path), prior_dir=prior, all_library=True)
    assert [(r["sha"], r["origin"], r["matched_words"]) for r in result.sources] == [(src.sha, "prior", 10)]
    assert result.scores["prior_similarity_percent"] == 100 and not result.scores["matched_words"]
    assert not run(doc, None, offline(tmp_path), all_library=True).sources
    lib = SourceLibrary(offline(tmp_path).library_dir)
    assert [s.sha for s in lib.all()] == [src.sha]
    lib.close()


def test_published_doi_not_reintroduced_by_library(tmp_path):
    doc = paper(tmp_path, "Article DOI: 10.1234/ABCD")
    source(tmp_path, meta={"doi": "10.1234/abcd"})
    assert not run(doc, None, offline(tmp_path), all_library=True).sources


def test_no_sources_does_not_claim_zero_percent(tmp_path):
    source(tmp_path, "too short")
    options = ReviewOptions(paper=str(paper(tmp_path)), privacy=0, ai=False, all_library=True,
                            library=str(offline(tmp_path).library_dir))
    summary = review(options, tmp_path / "output")
    html = Path(summary["report"]).read_text()
    assert "Source similarity unavailable" in html and "0% of the text matches" not in html


def test_cli_library_id_and_permissions(tmp_path):
    src = source(tmp_path)
    args = ["check", str(paper(tmp_path)), "--no-ai", "--privacy", "0",
            "--library", str(offline(tmp_path).library_dir), "--out", str(tmp_path / "check")]
    result = CliRunner().invoke(app, args + ["--library-id", src.sha[:12]])
    assert result.exit_code == 0 and "100.0%" in result.output
    assert CliRunner().invoke(app, args + ["--search-terms", "coastal shelf"]).exit_code == 2
    with pytest.raises(OptionsError):
        build_config(ReviewOptions(paper="test", all_library=True, library_ids=[src.sha]))


@pytest.mark.parametrize("level", [0, 1])
def test_keyword_search_requires_consent_at_every_layer(tmp_path, level):
    with pytest.raises(OptionsError):
        build_config(ReviewOptions(paper="test", privacy=level, search_terms="coastal shelf"))
    with pytest.raises(ValueError):
        run("missing.docx", None, RunConfig(privacy_level=level, search_terms="coastal shelf"))
    net = Net(level, tmp_path / "net.sqlite")
    try:
        with pytest.raises(PrivacyError):
            search_open_articles(net, "coastal shelf")
        assert not net.log
    finally:
        net.close()


def pdf_bytes(text):
    writer = PdfWriter()
    page = writer.add_blank_page(800, 600)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 14 Tf 50 500 Td ({text}) Tj ET".encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_discovery_mock_search_and_pdf_download(tmp_path, monkeypatch):
    urls = []
    terms = "estuary transport"
    def respond(self, req, public_only):
        url = str(req.url)
        urls.append(url)
        if url.startswith(EUROPEPMC):
            assert req.url.params["query"] == f"({terms}) AND OPEN_ACCESS:Y"
            rows = [{"pmcid": "PMC55", "isOpenAccess": "N"}, {"pmcid": "bad", "isOpenAccess": "Y"},
                    {"pmcid": "PMC66", "isOpenAccess": "Y", "title": "RETRACTED"}]
            rows += [{"pmcid": f"PMC{i}", "isOpenAccess": "Y", "title": "Research"} for i in [1, 1, 2, 3, 4]]
            return httpx.Response(200, json={"resultList": {"result": rows}})
        assert url.startswith(PMC_OA_BUCKET)
        if req.url.params.get("prefix") == "PMC1.":
            return httpx.Response(200, content=b'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                                  b'<Contents><Key>PMC1.1/PMC1.1.pdf</Key></Contents><Contents><Key>PMC1.1/mmc1.pdf</Key></Contents></ListBucketResult>')
        if url.endswith("/PMC1.1.pdf"):
            return httpx.Response(200, content=pdf_bytes(TEXT))
        if url.endswith(".json"):
            return httpx.Response(200, json={"license_code": "CC BY"})
        return httpx.Response(404)
    monkeypatch.setattr(Net, "_send", respond)
    monkeypatch.setattr(Net, "_throttle", lambda *a: None)
    out = tmp_path / "output"
    opts = ReviewOptions(paper=str(paper(tmp_path)), privacy=2, search_terms=terms, ai=False,
                         library=str(offline(tmp_path).library_dir))
    result = review(opts, out)
    assert result["discovery"] == {"status": "complete", "available": 1, "attempted": 3, "compared": 1}
    assert result["matched_words"] == 10 and not any("PMC4" in url for url in urls)
    with_search, _ = build_config(opts)
    first_urls = urls.copy()
    cached = run(opts.paper, None, with_search)
    assert cached.network_log[0]["cached"] and cached.network_log[0]["url"] == EUROPEPMC
    assert cached.scores["matched_words"] == 10 and urls == first_urls
    data = json.loads((out / "run.json").read_text())
    assert data["sources"][0]["license"] == "cc by"
    assert len(data["network_log"]) == len(urls)
    assert data["network_log"][0]["url"] == EUROPEPMC
    for include in (True, False):
        shared = export_run(out, Path(opts.library), include_sources=include)
        with zipfile.ZipFile(shared["file"]) as z:
            assert b"estuary" not in z.read("report.html")
    report = Path(result["report"]).read_text()
    assert "Europe PMC search" in report and "estuary" not in report
    assert "continuous 10-word match" in report
    archive = export_portable(out, Path(opts.library))
    with zipfile.ZipFile(archive["file"]) as z:
        exported = json.loads(z.read("review.json"))
        assert not exported["result"]["network_log"]
        assert terms not in str(exported)
    assert run(opts.paper, None, offline(tmp_path), all_library=True).scores["matched_words"] == 10


def test_failed_discovery_preserves_local_results(tmp_path, monkeypatch):
    monkeypatch.setattr(Net, "get_json", lambda *a, **kw: (503, None))
    src = source(tmp_path)
    cfg = RunConfig(privacy_level=2, library_dir=offline(tmp_path).library_dir,
                    search_terms="coastal shelf", library_ids=[src.sha])
    result = run(paper(tmp_path), None, cfg)
    assert result.manifest["discovery"]["status"] == "unavailable"
    assert result.scores["matched_words"] == 10


def test_library_api_filters_private_work(srv, tmp_path):
    base, _ = srv
    src = source(tmp_path)
    source(tmp_path, "Personal notes", "notes.txt", "prior")
    assert call(base, "/api/library", token="wrong")[0] == 401
    code, data = call(base, "/api/library")
    assert code == 200 and [s["id"] for s in data] == [src.sha]
    assert str(tmp_path) not in str(data)
    assert call(base, "/api/runs", "POST", {"paper": str(paper(tmp_path)), "privacy": 1,
                                             "search_terms": "coastal shelf"})[0] == 400


@pytest.mark.skipif(not os.getenv("REVIEW_BROWSER"), reason="requires Chromium")
def test_library_browser_selection_and_search_consent(srv, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    base, server = srv
    path = paper(tmp_path)
    monkeypatch.setattr("review_engine.server.pick", lambda *args: str(path))
    src = source(tmp_path, name="Study <marine>.txt")
    source(tmp_path, "different text", "Other.txt")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ["REVIEW_BROWSER"])
        page = browser.new_page(viewport={"width": 980, "height": 720})
        page.set_default_timeout(7000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script("localStorage.setItem('pr-last-sources', '/old/sources')")
        page.goto(base + "/?token=tok")
        page.click("#clear-sources")
        assert not page.evaluate("localStorage.getItem('pr-last-sources')")
        page.click("#paper-pick")
        page.select_option("#library-mode", "choose")
        page.fill("#library-filter", "marine")
        page.check("#library-list input")
        assert "Study <marine>" in page.inner_text("#library-list")
        page.fill("#library-filter", "other")
        assert "1 selected" in page.inner_text("#library-count")
        page.click("#view-new details.more summary")
        page.check("#discover")
        page.fill("#keywords", "unused words")
        page.uncheck("#online")
        assert page.is_disabled("#discover") and not page.input_value("#keywords")
        if page.is_checked("#ai"):
            page.click("label:has(#ai)")
        page.click("#start")
        frame = page.frame_locator("#report")
        frame.get_by_text("100.0% of the text", exact=False).first.wait_for()
        run = server.runs.all()[0]
        assert run.options.library_ids == [src.sha] and run.options.privacy == 0 and not run.options.sources
        assert run.summary["matched_words"] == 10 and not errors
        browser.close()


def test_selected_source_is_also_prior_then_explicit_elsewhere(tmp_path):
    doc = paper(tmp_path)
    src = source(tmp_path)
    folder = tmp_path / "articles"
    folder.mkdir()
    (folder / "coast.txt").write_text(TEXT)
    result = run(doc, None, offline(tmp_path, library_ids=[src.sha]), prior_dir=folder)
    assert result.scores["prior_similarity_percent"] == 100
    assert result.scores["source_count"] == 0
    assert run(doc, folder, offline(tmp_path)).scores["matched_words"] == 10
    assert run(doc, None, offline(tmp_path), all_library=True).sources == []


@pytest.mark.parametrize("marks", ["“”", '""', "„“", "«»"])
def test_split_quotation_with_adjacent_citation(tmp_path, marks):
    src = source(tmp_path, meta={"doi": "10.1234/abc"})
    doc = paper(tmp_path, parts=(marks[0] + LEFT, RIGHT + marks[1] + " [1]."))
    edited = Document(doc)
    edited.add_heading("References", 1)
    edited.add_paragraph("1. Field J. A collection of research notes. 2025. doi:10.1234/abc")
    edited.save(doc)
    result = run(doc, None, offline(tmp_path, library_ids=[src.sha]))
    assert len(result.matches) == 2 and result.scores["matched_words"] == 0
    assert all(m["excluded"] == "quoted_and_cited" for m in result.matches)
    assert not any(f.kind.startswith(("similarity_", "quote_")) for f in result.findings)


def test_opening_citation_is_not_a_paper_doi_or_an_archive_reference(tmp_path):
    doc = paper(tmp_path, parts=("Our method builds on a previous paper (doi:10.1234/abc) [1].", TEXT))
    edited = Document(doc)
    edited.add_heading("References", 1)
    edited.add_paragraph("1. Field J. A collection of research notes. 2025. doi:10.1234/abc")
    edited.save(doc)
    source(tmp_path, TEXT + ". Cited article doi:10.1234/abc", "unrelated.txt")
    result = run(doc, None, offline(tmp_path), all_library=True)
    assert result.manifest["paper_doi"] is None and not result.scores["references_with_source"]
    cited = source(tmp_path, TEXT, meta={"doi": "10.1234/abc"})
    result = run(doc, None, offline(tmp_path), all_library=True)
    assert result.references[0]["source_sha"] == cited.sha
    assert result.scores["matched_words"] == 10


def test_single_fingerprint_and_source_language(tmp_path):
    text = "Ploile abundente modifică structura solului în regiunile montane"
    src = source(tmp_path, text)
    doc = paper(tmp_path, parts=(text,))
    result = run(doc, None, offline(tmp_path, library_ids=[src.sha]))
    assert result.scores["matched_words"] == result.scores["body_words"] == 8
    with pytest.raises(OptionsError):
        build_config(ReviewOptions(paper=str(doc), min_words=4))


def test_large_irrelevant_library_does_not_read_text(tmp_path, monkeypatch):
    for i in range(20):
        source(tmp_path, f"Sample {i} was unrelated to all other manuscripts in this test.")
    def unexpected(self, sha):
        pytest.fail("No archive text should be loaded for unrelated fingerprints")
    monkeypatch.setattr(SourceLibrary, "text", unexpected)
    result = run(paper(tmp_path), None, offline(tmp_path), all_library=True)
    assert result.scores["source_count"] == 20
    assert not result.matches


@pytest.mark.parametrize("cut", [3, 10])
def test_unbalanced_split_quote_excluded(tmp_path, cut):
    text = TEXT + " during winter nights"
    src = source(tmp_path, text, meta={"doi": "10.1234/abc"})
    words = text.split()
    doc = paper(tmp_path, parts=("“" + " ".join(words[:cut]), " ".join(words[cut:]) + "” [1]."))
    edited = Document(doc)
    edited.add_heading("References", 1)
    edited.add_paragraph("1. Field J. A collection of research notes. 2025. doi:10.1234/abc")
    edited.save(doc)
    result = run(doc, None, offline(tmp_path, library_ids=[src.sha]))
    assert result.matches and result.scores["matched_words"] == 0
    assert not any(f.kind.startswith(("similarity_", "quote_")) for f in result.findings)


def test_archive_header_doi_and_incidental_doi(tmp_path):
    doc = paper(tmp_path, title="Field observations. DOI:10.1234/own")
    article = source(tmp_path, "DOI: 10.1234/article\n" + TEXT)
    unrelated = source(tmp_path, "Based on 10.1234/own. " + TEXT, name="related.txt")
    edited = Document(doc)
    edited.add_heading("References", 1)
    edited.add_paragraph("1. Field J. A collection of research notes. 2025. doi:10.1234/article")
    edited.save(doc)
    result = run(doc, None, offline(tmp_path), all_library=True)
    assert result.references[0]["source_sha"] == article.sha
    assert {s["sha"] for s in result.sources} == {article.sha, unrelated.sha}


def _html(tmp_path, doc, name):
    options = ReviewOptions(paper=str(doc), privacy=0, ai=False, all_library=True,
                            library=str(offline(tmp_path).library_dir))
    return Path(review(options, tmp_path / name)["report"])


def test_copied_text_section_says_what_was_found_and_when_nothing_was(tmp_path):
    source(tmp_path, "An unrelated note about how volunteers count migrating birds near the northern lake every spring.")
    html = _html(tmp_path, paper(tmp_path), "clean").read_text()
    assert "No passages flagged." in html and "Compared with 1 source, not the whole web." in html
    assert 'data-g="copied"' not in html
    source(tmp_path, name="copied.txt")
    html = _html(tmp_path, paper(tmp_path), "found").read_text()
    assert "No passages flagged." not in html and 'data-g="copied"' in html
    assert "Compared with 2 sources" in html


@pytest.mark.skipif(not os.getenv("REVIEW_BROWSER"), reason="requires Chromium")
def test_copied_text_button_shows_only_those_findings(tmp_path):
    from playwright.sync_api import sync_playwright
    source(tmp_path)
    report = _html(tmp_path, paper(tmp_path), "found")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ["REVIEW_BROWSER"])
        page = browser.new_page()
        page.set_default_timeout(5000)
        page.goto(report.as_uri())
        page.click("#copied button")
        assert page.get_attribute("#copied button", "aria-pressed") == "true"
        assert page.locator(".counter[aria-pressed=true]").count() == 0
        shown = page.locator("#flist > .finding:visible .cat").all_inner_texts()
        assert shown and all("Copied text" in text for text in shown)
        page.click("#copied button")
        assert page.locator(".counter[aria-pressed=true]").count()
        browser.close()
