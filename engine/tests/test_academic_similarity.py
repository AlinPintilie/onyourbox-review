"""Offline regression fixtures for failures observed in public PMC articles."""
from types import SimpleNamespace

import numpy as np
import pytest
from docx import Document

from review_engine.ai.stage import _closest_passages
from review_engine.config import load_profile
from review_engine.fetch.scholarly import pmc_oa_pdf, search_open_articles
from review_engine.ingest.bibliography import header_doi
from review_engine.ingest.loader import load_document
from review_engine.ingest.pdf import Line, _reading_order
from review_engine.library.store import SourceLibrary
from review_engine.review.corpus import discover
from review_engine.review.pipeline import PUBLISHER_TEXT, _is_statistics_or_abbreviations


@pytest.mark.parametrize("query", ["10.1234/abc", "https://doi.org/10.1234/abc", "doi: 10.1234/abc"])
def test_normalized_search_and_non_pdf_hit(query):
    class Search:
        def get_json(self, url, params, **kwargs):
            assert params["query"] == '(DOI:"10.1234/abc") AND OPEN_ACCESS:Y'
            assert kwargs["level"] == 2 and kwargs["redact_query"]
            return 200, {"resultList": {"result": [
                {"pmcid": "PMC1234", "hasPDF": "N", "isOpenAccess": "Y"},
                {"pmcid": "PMC1235", "hasPDF": "Y", "isOpenAccess": "Y"},
            ]}}
    assert [a.pmcid for a in search_open_articles(Search(), query)] == ["PMC1235"]


@pytest.mark.parametrize("versions", [[], ["PMC12.1/mmc1.pdf"], ["PMC12.1/PMC12.2.pdf"],
                                       ["PMC12.2/PMC12.2.pdf", "PMC12.10/PMC12.10.pdf", "PMC12.10/z.pdf"]])
def test_supplement_never_substituted_for_article(tmp_path, versions):
    class Bucket:
        def get(self, url, *args, **kwargs):
            if args:
                keys = "".join(f"<Contents><Key>{k}</Key></Contents>" for k in versions)
                return 200, ('<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">' +
                             keys + '</ListBucketResult>').encode()
            assert url.endswith("/PMC12.10/PMC12.10.pdf")
            return 200, b"%PDF-1.6"
    path = pmc_oa_pdf(Bucket(), "PMC12", tmp_path)
    assert bool(path) == ("PMC12.10/PMC12.10.pdf" in versions)


@pytest.mark.parametrize("heading", ["Supplemental information", "Supplementary Table S1",
                                     "Supporting Information for Marine Heatwaves"])
def test_attachment_in_old_cache_kept_but_not_automatically_reused(tmp_path, heading):
    lib = SourceLibrary(tmp_path / "lib")
    try:
        path = tmp_path / "mislabelled.txt"
        path.write_text(f"Journal of Oceanography\n{heading}\nExtra data")
        rec = lib.add_file(path, origin="fetched", meta={"pmcid": "PMC2345"})
        assert lib.get(rec.sha) and not lib.all()
        path.write_text("Journal of Oceanography\nResearch article\nNew study")
        main = lib.add_file(path, origin="fetched", meta={"pmcid": "PMC2345", "pmc_main_pdf": True})
        assert [s.sha for s in lib.all()] == [main.sha]
    finally:
        lib.close()


def test_discovery_rechecks_legacy_download_only_once(tmp_path, monkeypatch):
    lib = SourceLibrary(tmp_path / "lib")
    try:
        old = tmp_path / "attachment.txt"
        old.write_text("Unlabelled supplementary file")
        attachment = lib.add_file(old, origin="fetched", meta={"pmcid": "PMC2345"})
        main = tmp_path / "article.txt"
        main.write_text("Main article text")
        info = SimpleNamespace(pmcid="PMC2345", title="Article", doi="", license=None)
        calls = []
        monkeypatch.setattr("review_engine.review.corpus.search_open_articles", lambda *_: [info])
        monkeypatch.setattr("review_engine.review.corpus.pmc_oa_pdf", lambda *args: calls.append(args) or main)
        for _ in range(2):
            found, _status = discover(None, "ocean", lib, lib.all(), lambda _: None)
            assert [r.original_name for r in found] == ["article.txt"]
        assert len(calls) == 1
        assert lib.get(attachment.sha) and [r.original_name for r in lib.all()] == ["article.txt"]
    finally:
        lib.close()


def test_split_doi_with_no_flat_doi_in_legacy_record(tmp_path):
    lib = SourceLibrary(tmp_path / "lib")
    try:
        path = tmp_path / "article.txt"
        path.write_text("Journal\nhttps://doi.org/10.1234/\nabc123")
        rec = lib.add_file(path)
        assert not rec.dois and lib.primary_doi(rec) == "10.1234/abc123"
    finally:
        lib.close()


def test_scientific_prose_is_not_an_abbreviation_list():
    prose = ("Initially, all precipitation was recorded at noon. However, the daytime surveys revealed a bias. "
             "Subsequently, another observation was added. Furthermore, the team compared the records across years.")
    assert not _is_statistics_or_abbreviations(prose)
    assert _is_statistics_or_abbreviations("BMI, body mass index; BP, blood pressure; HR, heart rate")


def test_only_full_administrative_lines_are_excluded():
    assert PUBLISHER_TEXT.fullmatch("Funding: This research received no external funding")
    assert PUBLISHER_TEXT.fullmatch("https://doi.org/10.1234/a https://www.example.org/journal")
    assert not PUBLISHER_TEXT.fullmatch("The authors declare no conflict of interest in the data from coastal sites.")


@pytest.mark.parametrize("header", [
    "https://doi.org/10.1234/\nstudy01",
    "Article https://doi.org/10.1234/study01",
    "Journal 2024 Vol. 12 No. 8 https://doi.org/10.1234/study01 1 of 3",
    "Citation: A. Example https://doi.org/10.1234/study01\nOther text\nhttps://doi.org/10.1234/study01 2024",
])
def test_journal_doi_headers(header):
    assert header_doi(header) == "10.1234/study01"
    assert header_doi("References\n" + header) is None


def test_doi_line_break_does_not_absorb_prose():
    assert header_doi("10.1234/study01.\nnext line of text") == "10.1234/study01"
    assert header_doi("10.1234/journal.\nissue.001") == "10.1234/journal.issue.001"


def test_missing_registry_fields_preserve_pdf_metadata(tmp_path, monkeypatch):
    fields = {"title": "Original title", "doi": "10.1234/paper"}
    monkeypatch.setattr("review_engine.library.store._read", lambda _: (["Example paper"], fields))
    path = tmp_path / "source.pdf"
    path.write_bytes(b"%PDF")
    lib = SourceLibrary(tmp_path / "lib")
    try:
        for value in (None, ""):
            rec = lib.add_file(path, origin="fetched", meta={"doi": value, "title": value})
            assert rec.title == fields["title"] and lib.primary_doi(rec) == fields["doi"]
    finally:
        lib.close()


def test_reversed_columns_are_reordered_without_sorting_tables():
    def column(x):
        return [Line(1, str(n), 10, False, x, x + 215, 600 - n * 20, 592 - n * 20) for n in range(10)]
    left, right = column(50), column(320)
    assert _reading_order(right + left, 600) == left + right
    assert _reading_order(left + right, 600) == left + right
    table = [line for pair in zip(left, right) for line in pair]
    assert _reading_order(table, 600) == table


def test_paper_with_title_but_no_subheadings(tmp_path):
    path = tmp_path / "essay.docx"
    doc = Document()
    doc.add_heading("Essay", 0)
    doc.add_paragraph("A complete essay with no internal heading can still contain several paragraphs.")
    doc.add_heading("References", 1)
    doc.add_paragraph("1. Field J. Methods. 2025.")
    doc.save(path)
    paper = load_document(path, load_profile("generic"))
    assert paper.paragraphs[1].kind == "body" and len(paper.references) == 1


def test_unheaded_numbered_references_at_end_of_pdf(tmp_path, monkeypatch):
    blocks = [dict(kind="text", text="Body paragraph.") for _ in range(10)]
    blocks.extend(dict(kind="text", text=f"{i}. A. Author. Paper {i}, Journal (2020).") for i in range(1, 5))
    monkeypatch.setattr("review_engine.ingest.loader._raw_blocks", lambda *_: ("pdf", blocks))
    path = tmp_path / "example.pdf"
    path.touch()
    doc = load_document(path, load_profile("generic"))
    assert [r.number for r in doc.references] == [1, 2, 3, 4]
    blocks[-1]["text"] = "4. A final step in a list without publication dates."
    assert not load_document(path, load_profile("generic")).references


def test_translation_can_retrieve_abstract_from_same_source():
    class Encoder:
        def embed(self, texts):
            return np.array([[.9, .1] if t.startswith("First") else [.3, .7] for t in texts])

    chunks = [SimpleNamespace(i=0, sha="a", text="First sentence with several details here."),
              SimpleNamespace(i=11, sha="a", text="Discussion sentence with several details here.")]
    args = (np.array([[1., 0.]]), np.array([[.55, .4], [.72, .3]]), chunks, Encoder())
    best, scores = _closest_passages(*args, ["ro"], {"a": "en"})
    assert best.tolist() == [0] and scores[0] == pytest.approx(.90)
    best, scores = _closest_passages(*args, ["en"], {"a": "en"})
    assert best.tolist() == [1] and scores[0] < .80


def test_long_author_list_without_terminator():
    from review_engine.ingest.bibliography import guess_title

    # An unpunctuated year after a long list used to trigger exponential backtracking.
    raw = ", ".join(["Example AB"] * 45) + " 2024. Surveying coastal biodiversity. Journal."
    assert guess_title(raw) != "2024"
    assert guess_title("Name AB, et al. Coastal biodiversity across seasons. Journal.") == (
        "Coastal biodiversity across seasons")


def test_romanian_library_classification_and_legacy_diacritics(tmp_path):
    assert header_doi("CZU: 123.456(7) https://doi.org/10.1234/abc(12)2025_01") == "10.1234/abc(12)2025_01"
    path = tmp_path / "legacy.docx"
    doc = Document()
    doc.add_heading("Articol", 0)
    doc.add_paragraph("O introducere generală.")
    doc.add_heading("Referinţe:", 1)
    doc.add_paragraph("1. Field J. Methods. 2025.")
    doc.add_paragraph("Date despre autori:")
    doc.add_paragraph("Un departament de cercetare.")
    doc.save(path)
    paper = load_document(path, load_profile("generic"))
    assert len(paper.references) == 1
    assert "departament" not in paper.references[0].raw
    assert paper.paragraphs[-1].section == "Date despre autori:"


def test_acs_bibliography_across_pdf_pages(tmp_path, monkeypatch):
    header = "Journal of Testing pubs.example.org/testing Science"
    blocks = [dict(kind="text", page=1, text="Introductory paragraph."),
              dict(kind="heading", page=1, level=1, text="■ REFERENCES")]
    for i in range(1, 7):
        page = (i + 1) // 2
        if i in (3, 5):
            blocks.append(dict(kind="heading", page=page, level=1, text=header))
        blocks.append(dict(kind="text", page=page, text=f"({i}) Example A. Research topic {i} (2021)."))
    monkeypatch.setattr("review_engine.ingest.loader._raw_blocks", lambda *_: ("pdf", blocks))
    path = tmp_path / "example.pdf"
    path.touch()
    doc = load_document(path, load_profile("generic"))
    assert [r.number for r in doc.references] == list(range(1, 7))
    assert all(header not in r.raw and "(2021)" in r.raw for r in doc.references)


def test_publisher_messages_do_not_hide_adjacent_research():
    from review_engine.review.pipeline import _publisher_match

    science = "Coastal sediments contain particles from many different sources."
    license_text = ("This is an open access article distributed under the terms of the Creative Commons "
                    "Attribution License, provided the original author and source are credited.")
    text = science + " " + license_text
    assert _publisher_match(text, len(science) + 1, len(text))
    assert not _publisher_match(text, 0, len(science))
    assert not _publisher_match(text, 0, len(text))
    assert not _publisher_match("The study examines Creative Commons Attribution in the arts.", 0, 40)
    assert not _publisher_match(license_text + " " + science, len(license_text) + 1, len(text))


def test_multilingual_abstract_before_heading_is_compared(tmp_path, monkeypatch):
    from review_engine.review.pipeline import run
    from review_engine.config import RunConfig

    abstract = ("Echipa a analizat rezultatele obținute prin măsurarea emisiilor industriale din mai multe orașe. "
                "Stațiile aflate în apropierea pădurilor au înregistrat valori diferite în primele luni de primăvară. "
                "Au fost comparate mediile zilnice din timpul săptămânii cu observațiile de la sfârșitul săptămânii.")
    blocks = [dict(kind="heading", page=1, level=0, text="Paper title"),
              dict(kind="text", page=1, text="Author, University of Example"),
              dict(kind="text", page=2, text=abstract),
              dict(kind="text", page=2, text="Cuvinte-cheie: emisii, orașe"),
              dict(kind="heading", page=2, level=1, text="ABSTRACT"),
              dict(kind="text", page=3, text="Other text unrelated to the original source.")]
    monkeypatch.setattr("review_engine.ingest.loader._raw_blocks", lambda *_: ("pdf", blocks))
    path = tmp_path / "example.pdf"
    path.touch()
    sources = tmp_path / "sources"
    sources.mkdir()
    (sources / "original.txt").write_text(abstract)
    result = run(path, sources, RunConfig(privacy_level=0, library_dir=tmp_path / "lib"))
    assert result.document.paragraphs[1].kind == "front"
    assert result.document.paragraphs[2].kind == "body"
    assert result.scores["matched_words"] >= 40


def test_duplicated_pdf_reference_number_attached_to_author():
    from review_engine.ingest.bibliography import split_entries

    blocks = ["1. One A. Study, 2019. 2. Two B. Survey, 2020.",
              "3. 3Petrescu I. Field notes, 2021. 4. Example A. Observations, 2022. 5. More A. Results, 2023."]
    entries = split_entries(blocks)
    assert [n for n, _ in entries] == [1, 2, 3, 4, 5]
    assert entries[2][1].startswith("Petrescu")
