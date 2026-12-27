"""Sources that are web pages: reading them, downloading them (no network: a scripted Net), matching, report."""

from __future__ import annotations

from docx import Document as NewDocx

from review_engine.fetch import web
from review_engine.fetch.http import public_host
from review_engine.ingest.bibliography import accessed_date, find_url, parse_entry
from review_engine.ingest.webpage import read_html

BODY = " ".join(f"Sentence {i} about air pollution and dementia risk in older adults living in cities." for i in range(40))
PAGE = (f"<html><head><title>Air pollution fact sheet</title><link rel='canonical' href='https://www.who.int/fs/air'>"
        f"</head><body><nav>Home About Contact</nav><div id='cookie-consent'>We use cookies</div>"
        f"<main><h1>Air pollution</h1><p>{BODY}</p><div class='share-bar'>Share this</div></main>"
        f"<footer>Copyright</footer><script>track()</script></body></html>").encode()


def test_readable_text_of_a_page():
    p = read_html(PAGE)
    assert p.title == "Air pollution fact sheet" and p.url == "https://www.who.int/fs/air"
    assert p.text.startswith("Air pollution\n") and "cookies" not in p.text and "Share this" not in p.text
    assert "track()" not in p.text and "Home About" not in p.text and p.words > 300
    saved = b"<!-- saved from url=(0024)https://example.org/post -->\n<html><body><p>x</p></body></html>"
    assert read_html(saved).url == "https://example.org/post"


def test_reference_urls_and_access_dates():
    raw = ("World Health Organization. Dementia [Internet]. 2023 [cited 2024 Feb 3]. Available from: "
           "https://www.who.int/news-room/fact- sheets/detail/dementia.")
    r = parse_entry(1, 1, raw)
    assert r.url == "https://www.who.int/news-room/fact-sheets/detail/dementia" and r.accessed == "20240203"
    assert find_url("Doe J. Title. J Med. 2020. https://doi.org/10.1/abc") is None  # a DOI, not a web page
    assert accessed_date("Retrieved March 5, 2021, from www.x.org/a") == "20210305"
    assert web.norm_url("https://www.WHO.int/a/#top") == web.norm_url("http://who.int/a")


def test_private_addresses_are_never_opened():
    for u in ("http://127.0.0.1/", "http://localhost:8080/x", "http://192.168.1.1/admin", "http://10.0.0.2/",
              "http://169.254.169.254/latest/meta-data", "file:///etc/passwd", "ftp://x.org/a"):
        assert not public_host(u), u


class FakeNet:
    def __init__(self, pages):
        self.pages, self.asked, self.status = pages, [], 0

    def get(self, url, params=None, **kw):
        assert kw.get("public_only"), "cited web pages must be fetched with public_only"
        self.asked.append(url)
        st = self.pages.get(url, (404, b""))
        self.status = st[0]
        return (st[0] if isinstance(st[0], int) else 0), st[1]

    def last_status(self):
        return self.status

    def get_json(self, url, params=None, **kw):
        self.asked.append((url, params))
        snap = self.pages.get("wayback")
        return 200, {"archived_snapshots": {"closest": snap} if snap else {}}


def test_live_page_dead_page_and_archive(tmp_path):
    url = "https://www.who.int/fs/air"
    w = web.fetch_web(FakeNet({url: (200, PAGE)}), url, tmp_path)
    assert w.path.suffix == ".html" and not w.archived and w.title == "Air pollution fact sheet"
    # gone, but archived: the copy closest to the access date is used
    ts = "20210305120000"
    net = FakeNet({"wayback": {"available": True, "timestamp": ts},
                   f"https://web.archive.org/web/{ts}id_/{url}": (200, PAGE)})
    w = web.fetch_web(net, url, tmp_path, "20210301")
    assert w.dead and w.archived == ts and w.path and net.asked[1][1]["timestamp"] == "20210301"
    # a cookie wall (almost no text): not dead, and the archive is tried
    w = web.fetch_web(FakeNet({url: (200, b"<html><body>Accept cookies</body></html>")}), url, tmp_path)
    assert not w.dead and w.path is None
    w = web.fetch_web(FakeNet({url: ("error: ConnectError", b"")}), url, tmp_path)
    assert w.dead and w.path is None


def test_saved_page_in_sources_folder_is_matched_by_address(tmp_path):
    from review_engine.config import RunConfig, SimilarityConfig
    from review_engine.review.pipeline import run

    src = tmp_path / "sources"
    src.mkdir()
    (src / "who.html").write_bytes(PAGE)
    copied = BODY[:400]
    d = NewDocx()
    d.add_heading("A test paper", 0)
    d.add_heading("Introduction", 1)
    d.add_paragraph(f"{copied} [1].")
    d.add_heading("References", 1)
    d.add_paragraph("1. World Health Organization. Air pollution. 2023. Available from: https://who.int/fs/air/")
    paper = tmp_path / "paper.docx"
    d.save(paper)
    cfg = RunConfig(privacy_level=0, profile="generic", similarity=SimilarityConfig(min_words=8))
    cfg.library_dir = tmp_path / "lib"
    res = run(paper, src, cfg)
    ref = res.references[0]
    assert ref["match_method"] == "web address" and ref["source_sha"]
    s = next(x for x in res.sources if x["sha"] == ref["source_sha"])
    assert s["url"] == "https://www.who.int/fs/air" and s["matched_words"] > 40
    assert all(m["page"] is None for m in res.matches)  # web pages have no page numbers

    from review_engine.report.html import build_context
    ctx = build_context(res, cfg.library_dir)
    assert ctx["weburl"][s["sha"]] == "https://www.who.int/fs/air" and s["sha"] not in ctx["pdfs"]


def test_addresses_split_by_pdf_line_breaks():
    cases = {
        "Available: https://www. ecuadorencifras.gob.ec/a/Defunciones_ 2020/r.pdf": "https://www.ecuadorencifras.gob.ec/a/Defunciones_2020/r.pdf",
        "https://www.salud. gob.ec/msp-se-adhiere/ [cited 2023]": "https://www.salud.gob.ec/msp-se-adhiere/",
        "https://www.uspreventi veservicestaskforce.org/uspstf/rec. Accessed 9 Aug 2022": "https://www.uspreventiveservicestaskforce.org/uspstf/rec",
        "https://www.cancer.gov/ types/prostate/hp/prostate-​prevention-​pdq. Accessed": "https://www.cancer.gov/types/prostate/hp/prostate-prevention-pdq",
        "https://x.org/results?subaction =viewrecord &id = L20&from =export": "https://x.org/results?subaction=viewrecord&id=L20&from=export",
        "https://web.archive.org/web/20130918214724/ http://www.inec.gob.ec/ libros/a.pdf#": "https://web.archive.org/web/20130918214724/http://www.inec.gob.ec/libros/a.pdf",
        "https://x.org/ Accessed 2020": "https://x.org/",
        "https://a.org/x https://b.org/y": "https://a.org/x",
    }
    for raw, want in cases.items():
        assert find_url(raw) == want, raw


def test_europe_pmc_is_asked_once_for_all_references():
    from review_engine.fetch.scholarly import WorkInfo, europepmc_batch

    class Net:
        calls = []

        def get_json(self, url, params=None, **kw):
            self.calls.append(params["query"])
            return 200, {"resultList": {"result": [
                {"doi": "10.1/a", "pmcid": None, "isOpenAccess": "N", "pubType": "journal article"},
                {"doi": "10.1/A", "pmcid": "PMC1", "isOpenAccess": "Y", "pubType": "retracted publication; journal article"},
            ]}}

    infos = [WorkInfo(doi="10.1/a"), WorkInfo(doi="10.1/b")]
    net = Net()
    europepmc_batch(net, infos)
    assert len(net.calls) == 1 and 'DOI:"10.1/a" OR DOI:"10.1/b"' == net.calls[0]
    assert infos[0].pmcid == "PMC1" and infos[0].open_access and infos[0].retracted  # the record with a PMC id wins
    assert infos[1].pmcid is None
