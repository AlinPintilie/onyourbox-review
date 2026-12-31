"""Reusable local source library.

Sources are PDFs, Word files, web pages (HTML, downloaded or saved from a browser) and plain text. Every source
is parsed, fingerprinted and stored once (keyed by file SHA-256) and reused by all
projects. Files are copied into the library so results stay reproducible if the originals move.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import time
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path

from ..detect.normalize import tokenize
from ..detect.winnow import kgram_hashes, winnow
from ..ingest.bibliography import DOI_RE, clean_doi, header_doi
from ..ingest.language import detect_language
from ..ingest.loader import file_sha256
from ..ingest.pdf import read_pages

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
  sha TEXT PRIMARY KEY, file TEXT NOT NULL, original_name TEXT, origin TEXT, title TEXT,
  dois TEXT, lang TEXT, n_pages INTEGER, n_words INTEGER, meta TEXT, added_at REAL,
  k INTEGER, window INTEGER
);
CREATE TABLE IF NOT EXISTS pages (sha TEXT, page INTEGER, text TEXT, PRIMARY KEY (sha, page));
CREATE TABLE IF NOT EXISTS fingerprints (hash INTEGER, sha TEXT, pos INTEGER);
CREATE INDEX IF NOT EXISTS fp_hash ON fingerprints(hash);
CREATE INDEX IF NOT EXISTS fp_sha ON fingerprints(sha);
"""


@dataclass
class SourceRecord:
    sha: str
    file: Path
    original_name: str
    origin: str  # "user" | "fetched" | "prior"
    title: str | None
    dois: list[str]
    lang: str
    n_pages: int
    n_words: int
    meta: dict

    @property
    def is_prior(self) -> bool:
        return self.origin == "prior" or bool(self.meta.get("prior_work"))


@dataclass
class SourceText:
    sha: str
    text: str
    page_starts: list[int]  # char offset where each page starts (page n = index + 1)
    paged: bool = True  # False for web pages, Word and text files: they have no page numbers

    def page_of(self, offset: int) -> int | None:
        return bisect_right(self.page_starts, offset) if self.paged else None


class SourceLibrary:
    def __init__(self, root: str | Path, k: int = 5, window: int = 4):
        self.root = Path(root)
        (self.root / "files").mkdir(parents=True, exist_ok=True)
        self.k, self.window = k, window
        self.db = sqlite3.connect(self.root / "library.sqlite3")
        self.db.executescript(SCHEMA)
        self._text_cache: dict[str, SourceText] = {}

    def close(self):
        self.db.close()

    def update_meta(self, rec: "SourceRecord", meta: dict) -> None:
        rec.meta = {**rec.meta, **meta}
        self.db.execute("UPDATE sources SET meta=? WHERE sha=?", (json.dumps(rec.meta), rec.sha))
        self.db.commit()

    # ---- adding -------------------------------------------------------------------------------
    def add_file(self, path: str | Path, origin: str = "user", meta: dict | None = None) -> SourceRecord:
        path = Path(path)
        ext = SOURCE_TYPES.get(path.suffix.lower())
        if not ext:
            raise ValueError(f"Unsupported source file: {path.name}")
        # A partial registry response must not erase a DOI or title from the PDF.
        meta = {key: value for key, value in (meta or {}).items() if value is not None and value != ""}
        sha = file_sha256(path)
        existing = self.get(sha)
        if existing:  # get() returns None when indexed with other k/window -> re-index below
            if origin == "prior" and not existing.is_prior:
                meta["prior_work"] = True
            if meta:
                self.update_meta(existing, meta)
            return existing
        dest = self.root / "files" / f"{sha}{ext}"
        if not dest.exists():
            shutil.copyfile(path, dest)
        pages, extra = _read(dest)
        meta = {**extra, **meta}
        text = "\n\n".join(pages)
        lang = detect_language(text)
        head = "\n".join(pages[:2])
        dois = []
        for m in DOI_RE.finditer(head):
            d = clean_doi(m.group(1))
            if d not in dois:
                dois.append(d)
        title = meta.get("title") or _guess_title(pages[0] if pages else "")
        words = [t.norm for t in tokenize(text, lang)]
        fps = winnow(kgram_hashes(words, self.k), self.window)
        with self.db:
            self.db.execute("DELETE FROM fingerprints WHERE sha=?", (sha,))
            self.db.execute("DELETE FROM pages WHERE sha=?", (sha,))
            self.db.execute(
                "INSERT OR REPLACE INTO sources VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (sha, str(dest), path.name, origin, title, json.dumps(dois), lang, len(pages), len(words),
                 json.dumps(meta), time.time(), self.k, self.window),
            )
            self.db.executemany("INSERT INTO pages VALUES (?,?,?)", [(sha, i + 1, t) for i, t in enumerate(pages)])
            self.db.executemany("INSERT INTO fingerprints VALUES (?,?,?)", [(h, sha, p) for h, p in fps])
        return self.get(sha)  # type: ignore[return-value]

    add_pdf = add_file

    # ---- reading ------------------------------------------------------------------------------
    def get(self, sha: str) -> SourceRecord | None:
        row = self.db.execute(
            "SELECT sha,file,original_name,origin,title,dois,lang,n_pages,n_words,meta,k,window FROM sources WHERE sha=?",
            (sha,),
        ).fetchone()
        if not row:
            return None
        if (row[10], row[11]) != (self.k, self.window):
            return None  # indexed with other parameters -> caller re-indexes
        return SourceRecord(row[0], Path(row[1]), row[2], row[3], row[4], json.loads(row[5] or "[]"), row[6],
                            row[7], row[8], json.loads(row[9] or "{}"))

    def primary_doi(self, rec: SourceRecord) -> str | None:
        """Prefer publisher metadata. Read only a prefix for older manually imported records."""
        if rec.meta.get("doi"):
            return clean_doi(rec.meta["doi"])
        # A line break after the slash can leave the flat DOI list empty.
        row = self.db.execute("SELECT substr(text,1,6000) FROM pages WHERE sha=? AND page=1", (rec.sha,)).fetchone()
        return header_doi(row[0]) if row else None

    def all(self) -> list[SourceRecord]:
        shas = [r[0] for r in self.db.execute("SELECT sha FROM sources ORDER BY added_at")]
        records = [r for s in shas if (r := self.get(s))]
        verified = {r.meta["pmcid"] for r in records if r.meta.get("pmcid") and r.meta.get("pmc_main_pdf")}
        return [r for r in records if not self._legacy_supplement(r, verified)]

    def _legacy_supplement(self, rec: SourceRecord, verified: set[str]) -> bool:
        """Keep old run evidence intact but don't reuse an attachment as the main article."""
        if rec.origin != "fetched" or not rec.meta.get("pmcid") or rec.meta.get("pmc_main_pdf"):
            return False
        if rec.meta["pmcid"] in verified:
            return True
        head = self.db.execute("SELECT substr(text,1,400) FROM pages WHERE sha=? AND page=1", (rec.sha,)).fetchone()
        return bool(head and any(re.fullmatch(
            r"(?i)(?:supplement(?:ary|al)?(?: (?:information|materials?|data|appendix|table|figure))?"
            r"|supporting information)(?:\s+(?:for\b.*|S?\d+\b.*))?",
            line.strip()) for line in head[0].splitlines()[:3]))

    def text(self, sha: str) -> SourceText:
        if sha not in self._text_cache:
            pages = [r[0] for r in self.db.execute("SELECT text FROM pages WHERE sha=? ORDER BY page", (sha,))]
            row = self.db.execute("SELECT file FROM sources WHERE sha=?", (sha,)).fetchone()
            starts, pos = [], 0
            for p in pages:
                starts.append(pos)
                pos += len(p) + 2
            paged = not row or Path(row[0]).suffix.lower() == ".pdf"
            self._text_cache[sha] = SourceText(sha, "\n\n".join(pages), starts, paged)
        return self._text_cache[sha]

    def candidates(self, hashes: set[int], among: set[str] | None = None, min_shared: int = 2) -> dict[str, int]:
        """Sources sharing at least ``min_shared`` fingerprints with the given k-gram hashes."""
        counts: dict[str, int] = {}
        hl = list(hashes)
        for i in range(0, len(hl), 900):
            chunk = hl[i:i + 900]
            q = f"SELECT sha, COUNT(*) FROM fingerprints WHERE hash IN ({','.join('?' * len(chunk))}) GROUP BY sha"
            for sha, c in self.db.execute(q, chunk):
                if among is None or sha in among:
                    counts[sha] = counts.get(sha, 0) + c
        return {s: c for s, c in counts.items() if c >= min_shared}


SOURCE_TYPES = {".pdf": ".pdf", ".docx": ".docx", ".html": ".html", ".htm": ".html", ".xhtml": ".html",
                ".txt": ".txt", ".md": ".txt"}


def _read(path: Path) -> tuple[list[str], dict]:
    """(pages of text, metadata found in the file). Files without pages give one "page"."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        metadata = {}
        return read_pages(path, metadata), metadata
    if ext == ".html":
        from ..ingest.webpage import read_html

        page = read_html(path.read_bytes())
        meta = {k: v for k, v in (("url", page.url), ("title", page.title)) if v}
        return [page.text], meta
    if ext == ".docx":
        from ..ingest.docx_reader import read_blocks

        return ["\n\n".join(b["text"] for b in read_blocks(path))], {}
    from ..ingest.webpage import decode

    return [decode(path.read_bytes())], {}


def _guess_title(first_page: str) -> str | None:
    lines = [l.strip() for l in first_page.split("\n") if l.strip()]
    candidates = [l for l in lines[:40] if 25 <= len(l) <= 250 and not re.search(r"doi|http|©|copyright|journal|vol\.|issn", l, re.I)]
    return candidates[0] if candidates else None
