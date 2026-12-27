"""The paper to check, from a link the user pasted (an article page, a PDF link, a DOI or a PMC id).

Only the link the user gave is opened, plus what that page itself points to as the article's PDF
(``citation_pdf_url``, the tag journals publish for Google Scholar). When the publisher's site refuses
programs (many do), the open-access copy is taken from PubMed Central by the article's DOI.
The downloaded file is parsed like any file the user chooses; nothing else from the page is used.
"""

from __future__ import annotations

import io
import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse

from .http import Net
from .scholarly import MAX_PDF_BYTES, WorkInfo, europepmc_by_doi, pmc_oa_pdf

DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>]+)", re.I)
PMCID_RE = re.compile(r"\b(PMC\d{4,10})\b", re.I)


class PaperLinkError(RuntimeError):
    pass


def is_link(s: str) -> bool:
    s = s.strip()
    return bool(re.match(r"^(https?://|doi:\s*10\.|10\.\d{4,9}/|PMC\d{4,10}$)", s, re.I))


def normalise(s: str) -> str:
    """A pasted DOI or PMC id becomes a link; anything else must be an http(s) link."""
    s = s.strip()
    if m := re.match(r"^(?:doi:\s*)?(10\.\d{4,9}/\S+)$", s, re.I):
        return "https://doi.org/" + m.group(1)
    if re.match(r"^PMC\d{4,10}$", s, re.I):
        return "https://pmc.ncbi.nlm.nih.gov/articles/" + s.upper() + "/"
    u = urlparse(s)
    if u.scheme not in ("http", "https") or not u.netloc:
        raise PaperLinkError("The link must start with http:// or https://.")
    return s


def label(s: str) -> str:
    """A short name for the history list: the DOI, or the site and the last part of the address."""
    s = s.strip()
    if m := DOI_RE.search(s):
        return m.group(1).rstrip(".,;")
    if m := PMCID_RE.search(s):
        return m.group(1).upper()
    u = urlparse(s)
    last = [p for p in u.path.split("/") if p]
    return (u.netloc.removeprefix("www.") + ("/" + last[-1] if last else ""))[:80] or s[:80]


class _Meta(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.pdf_links: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            name = (a.get("name") or a.get("property") or "").lower()
            if name and a.get("content") and name not in self.meta:
                self.meta[name] = a["content"].strip()
        elif tag == "link" and "alternate" in a.get("rel", "") and "pdf" in a.get("type", ""):
            self.pdf_links.append(a.get("href", ""))


def _kind(body: bytes) -> str | None:
    if body[:1024].lstrip().startswith(b"%PDF"):
        return "pdf"
    if body.startswith(b"PK"):
        try:
            with zipfile.ZipFile(io.BytesIO(body)) as z:
                if "word/document.xml" in z.namelist():
                    return "docx"
        except zipfile.BadZipFile:
            return None
    return None


def fetch_paper(link: str, dest: Path, net: Net, progress=lambda _m: None) -> Path:
    """Download the paper behind ``link`` into ``dest`` (paper.pdf or paper.docx) and return its path."""
    url = normalise(link)
    dest.mkdir(parents=True, exist_ok=True)

    def save(body: bytes) -> Path | None:
        k = _kind(body)
        if not k:
            return None
        out = dest / f"paper.{k}"
        out.write_bytes(body)
        return out

    def get(u: str) -> tuple[int, bytes]:
        return net.get(u, purpose="paper from a link", binary=True, cache=False, max_bytes=MAX_PDF_BYTES)

    status, body = get(url)
    if status == 200 and (p := save(body)):
        return p
    doi = pmcid = None
    if m := DOI_RE.search(url):
        doi = m.group(1).rstrip(".,;")
    if m := PMCID_RE.search(url):
        pmcid = m.group(1).upper()
    if status == 200 and body:
        html = body[:3_000_000].decode("utf-8", "replace")
        meta = _Meta()
        try:
            meta.feed(html)
        except Exception:  # noqa: BLE001 - a broken page still may have given what we need
            pass
        doi = doi or next((DOI_RE.search(meta.meta[k]).group(1) for k in ("citation_doi", "dc.identifier",
                           "prism.doi", "doi") if k in meta.meta and DOI_RE.search(meta.meta[k])), None)
        for pdf in [meta.meta.get("citation_pdf_url", ""), *meta.pdf_links]:
            if pdf:
                progress("Downloading the article's PDF")
                s2, b2 = get(urljoin(url, pdf))
                if s2 == 200 and (p := save(b2)):
                    return p
    if doi and not pmcid:
        info = europepmc_by_doi(net, WorkInfo(doi=doi))
        pmcid = info.pmcid if info.open_access else None
    if pmcid:
        progress("Downloading the open-access copy from PubMed Central")
        p = pmc_oa_pdf(net, pmcid, dest)
        if p:
            return p.rename(dest / "paper.pdf")
    why = (f"the site answered {status}" if status not in (0, 200) else
           "the site could not be reached" if status == 0 else "the page links to no PDF we could download")
    raise PaperLinkError(f"Couldn't download the article from this link ({why}). Many publishers only serve the "
                         "PDF in a browser: download it there and choose the file instead.")
