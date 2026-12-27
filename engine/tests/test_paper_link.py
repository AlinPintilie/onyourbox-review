"""Checking a paper from a pasted link (no network: a scripted Net)."""

from __future__ import annotations

import pytest

from test_server import srv  # noqa: F401  (fixture)

from review_engine.fetch import paper as pl

PDF = b"%PDF-1.7\n fake"


class FakeNet:
    def __init__(self, pages: dict[str, tuple[int, bytes]]):
        self.pages, self.asked = pages, []

    def get(self, url, params=None, **kw):
        self.asked.append(url)
        return self.pages.get(url, (404, b""))

    def get_json(self, url, params=None, **kw):
        self.asked.append(url)
        return 200, {"resultList": {"result": [{"pmcid": "PMC123456", "isOpenAccess": "Y"}]}}


def test_link_forms_and_labels():
    assert pl.is_link("https://x.org/a") and pl.is_link("10.1038/abc") and pl.is_link("doi: 10.1/xyz")
    assert pl.is_link("PMC1234567") and not pl.is_link("/Users/me/paper.docx")
    assert pl.normalise("10.1038/abc") == "https://doi.org/10.1038/abc"
    assert pl.normalise("pmc1234567").endswith("/PMC1234567/")
    with pytest.raises(pl.PaperLinkError):
        pl.normalise("file:///etc/passwd")
    assert pl.label("https://doi.org/10.1038/s41586-020-2649-2") == "10.1038/s41586-020-2649-2"
    assert pl.label("https://www.example.org/articles/my-paper") == "example.org/my-paper"


def test_direct_pdf_and_citation_pdf_url(tmp_path):
    p = pl.fetch_paper("https://j.org/a.pdf", tmp_path, FakeNet({"https://j.org/a.pdf": (200, PDF)}))
    assert p.name == "paper.pdf" and p.read_bytes() == PDF
    page = b'<html><head><meta name="citation_pdf_url" content="/content/a.full.pdf"></head></html>'
    net = FakeNet({"https://j.org/a": (200, page), "https://j.org/content/a.full.pdf": (200, PDF)})
    assert pl.fetch_paper("https://j.org/a", tmp_path / "2", net).read_bytes() == PDF


def test_blocked_publisher_falls_back_to_pmc(tmp_path, monkeypatch):
    def fake_pmc(net, pmcid, dest):
        (dest / f"{pmcid}.pdf").write_bytes(PDF)
        return dest / f"{pmcid}.pdf"

    monkeypatch.setattr(pl, "pmc_oa_pdf", fake_pmc)
    p = pl.fetch_paper("10.1000/blocked", tmp_path, FakeNet({"https://doi.org/10.1000/blocked": (403, b"")}))
    assert p.name == "paper.pdf" and p.read_bytes() == PDF


def test_unreachable_article_says_what_to_do(tmp_path, monkeypatch):
    monkeypatch.setattr(pl, "pmc_oa_pdf", lambda *a: None)
    with pytest.raises(pl.PaperLinkError, match="download it there"):
        pl.fetch_paper("https://j.org/paywalled", tmp_path, FakeNet({"https://j.org/paywalled": (200, b"<html></html>")}))


def test_run_from_link_is_accepted_and_named(srv, monkeypatch):  # noqa: F811
    from review_engine import server

    base, app = srv
    from test_server import call

    assert call(base, "/api/runs", "POST", {"paper": "ftp://x.org/a.pdf"})[0] == 400  # neither file nor link
    seen = []
    monkeypatch.setattr(server, "review", lambda o, out, progress: seen.append(o.paper) or {})
    code, r = call(base, "/api/runs", "POST", {"paper": "10.1038/s41586-020-2649-2", "privacy": 0, "ai": False})
    assert code == 201 and r["paper_name"] == "10.1038/s41586-020-2649-2" and "s41586" in r["id"]
