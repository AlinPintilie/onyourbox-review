"""Bibliography splitting and heuristic parsing of reference entries."""

from __future__ import annotations

import re

from ..model import Reference

DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>]+)", re.I)
PMID_RE = re.compile(r"\bPMID:?\s*(\d{5,9})\b", re.I)
YEAR_RE = re.compile(r"\b((?:1[6-9]|20)\d{2})[a-z]?\b")
NUMBERED_RE = re.compile(r"^\s*(?:\[(\d{1,4})\]|(\d{1,4})(?:[.)]|(?=\s+[A-ZÀ-Þ][\w'’\-]*\s[A-Z]{1,3}\b)))\s+")


def clean_doi(doi: str) -> str:
    doi = doi.strip().rstrip(".,;)]}>")
    # unbalanced closing parenthesis left from the surrounding text
    while doi.count(")") > doi.count("("):
        doi = doi[: doi.rfind(")")]
    return doi.lower()


def header_doi(text: str) -> str | None:
    """Recognize standalone, publisher banner and repeated first-page DOI links."""
    if "10." not in text:
        return None
    # Publisher title blocks often break the DOI immediately after "/" or ".".
    text = re.sub(r"(10\.\d{4,9}/)[ \t]*\r?\n[ \t]*(?=[a-zA-Z0-9])", r"\1", text)
    # A final period may also end a sentence. Join only a split suffix with
    # a numeric component, such as a journal code followed by an article ID.
    text = re.sub(r"(10\.\d{4,9}/\S+[.\-])[ \t]*\r?\n[ \t]*(?=[a-z.-]*\d)", r"\1", text)
    lines = text.splitlines()
    for line in lines[:12]:
        if line.strip().lower().rstrip(":") in {"references", "bibliography", "referințe", "bibliografie"}:
            break
        match = re.fullmatch(r"(?i)\s*(?:doi\s*:?\s*|https?://(?:dx\.)?doi\.org/)?"
                             r"(10\.\d{4,9}/[^\s]+)\s*", line)
        if match:
            return clean_doi(match.group(1))
    # Some first pages print the same DOI in both a citation box and a footer.
    # Require two identical resolver links, not just an incidental DOI in the prose.
    first_page = re.split(r"(?im)^\s*(?:references|bibliography|referințe|bibliografie)\s*:?\s*$", text[:6000])[0]
    # Publisher banners and page counters may be stripped later as running headers.
    for line in first_page.splitlines():
        banner = re.fullmatch(r"(?i)\s*(?:article|CZU:\s*\d.{0,90}|.{0,90}\bvol\.?\s+\d+.{0,40})\s+"
                              r"https?://doi\.org/(10\.\d{4,9}/\S+)(?:\s+1 of \d+)?\s*", line)
        if banner:
            return clean_doi(banner[1])
    links = [clean_doi(m) for m in re.findall(r"(?i)https?://doi\.org/(10\.\d{4,9}/[^\s<>]+)", first_page)]
    if len(links) >= 2 and len(set(links)) == 1:
        return links[0]
    return None


_PARTICLE_START = re.compile(r"(?:van|von|de|der|den|da|del|di|le|la)\s+[A-ZÀ-Þ][\w'’\-]+,")


def split_entries(blocks: list[str], lines: bool = True) -> list[tuple[int | None, str]]:
    """Split reference-section text blocks into entries.

    Numbered lists are split on their numbers (wrapped lines are re-joined); otherwise each block is an entry.
    ``lines``: blocks are PDF text blocks, where an entry can be broken over several blocks (a DOCX paragraph is
    one entry).
    """
    # A block may hold several entries when the PDF layout merged them: split at "N. " / "[N] "
    # boundaries followed by a non-digit or a year ("4. 2020 Alzheimer's disease facts...").
    if blocks and re.match(r"^\s*\(1\)\s+", blocks[0]):
        # ACS journals use (1) instead of [1]. Keep four-digit years intact.
        blocks = [re.sub(r"(?<!\S)\((\d{1,3})\)(?=\s+[A-ZÀ-Þ])", r"[\1]", b) for b in blocks]
    joined = " ".join(b.strip() for b in blocks)
    if lines:
        # A duplicated list number can be attached directly to the surname
        # during PDF extraction ("3. 3Petrescu"). Require the same number.
        joined = re.sub(r"(?<!\S)(\d{1,3})\.\s+\1(?=[A-ZÀ-ÞȘȚŞŢĂ][a-zà-ÿășțşţ])", r"\1. ", joined)
    parts = re.split(r"(?:(?<=\s)|^)(?=(?:\[\d{1,4}\]|\d{1,4}\.)\s+(?:[^\s\d]|(?:1[6-9]|20)\d{2}\b)"
                     r"|\d{1,4}\s+[A-ZÀ-Þ][\w'’\-]*\s[A-Z]{1,3}\b)", joined)
    sequence = 0
    for part in parts:
        m = NUMBERED_RE.match(part.strip())
        if m and int(m.group(1) or m.group(2)) == sequence + 1:
            sequence += 1
    # "Vol. 1. London ... 2. ed." inside an author-year list is not numbering: most entries of a numbered list
    # start a block with their number
    starts = sum(1 for b in blocks if NUMBERED_RE.match(b.strip()))
    if sequence >= 3 and (len(blocks) < 4 or starts >= 0.3 * len(blocks)):
        entries: list[tuple[int | None, str]] = []
        expected = None
        for part in parts:
            part = part.strip()
            if not part:
                continue
            m = NUMBERED_RE.match(part)
            num = int(m.group(1) or m.group(2)) if m else None
            if m and (expected is None or num == expected):
                entries.append((num, part[m.end():].strip()))
                expected = num + 1
            elif entries:  # a number that is not the next entry (e.g. a volume "12.") -> continuation
                n, prev = entries[-1]
                entries[-1] = (n, f"{prev} {part}")
            else:
                entries.append((None, part))
        return entries
    # unnumbered (author-year): a block boundary is an entry boundary unless the next block continues the
    # previous one (a DOI or URL broken over lines, a lowercase continuation)
    merged: list[str] = []
    for b in (b.strip() for b in blocks):
        if not b:
            continue
        if merged and lines and (re.search(r"[/\-,]$", merged[-1]) or not YEAR_RE.search(merged[-1])
                                 or (re.match(r"[a-z0-9(]|doi\b", b) and not _PARTICLE_START.match(b))):
            merged[-1] = f"{merged[-1]}{'' if merged[-1].endswith('/') else ' '}{b}"
        else:
            merged.append(b)
    entries = []
    for b in merged:
        entries += [(None, e.strip()) for e in _split_author_year(_join_doi(b)) if e.strip()]
    return entries


def _join_doi(text: str) -> str:
    """Re-join a DOI broken over two PDF lines: "10.1016/j. drugalcdep.2019.1", "10.4067/ S0718-4808"."""
    text = text.replace("doi.org/ ", "doi.org/")
    text = re.sub(r"(\b10\.\d{4,9}/)\s+(?=\S)", r"\1", text)
    text = re.sub(r"(\b10\.\d{4,9}/\S*[./\-_])\s+(?=[a-z0-9])", r"\1", text)
    # a digit run split by a line break at the very end of the entry: "10.4067/s0718-4808201 1000100005"
    return re.sub(r"(\b10\.\d{4,9}/\S*\d)\s+(\d{3,}[\w.\-]*)\.?\s*$", r"\1\2", text)


# start of an author-year entry: "Surname, A.", "Surname-Other, A. B.", "van der Berg, C.", or a group
# author followed by its year: "World Health Organization (2014)."
_AY_START = re.compile(
    r"(?<=\S)\s+(?=(?:(?:van|von|de|der|den|da|del|di|le|la)\s+)*[A-ZÀ-Þ][\w'’\-]+(?:\s[A-ZÀ-Þ][\w'’\-]+)?,"
    r"\s(?:[A-ZÀ-Þ]\.(?:\s?-?[A-ZÀ-Þ]\.)*)(?:,|\s\(|\sand\s|\s&\s|\s\d{4})"
    r"|(?:[A-ZÀ-Þ][\w&’'\-]*\s(?:(?:of|for|and|the|&)\s)?){1,7}\((?:1[6-9]|20)\d{2}[a-z]?\)\.)"
    # Vancouver-style names: "Chan RY, Seiser C, ..." or a single author "Hellström-Lindberg E. 2005."
    r"|(?<=[.\d)])\s+(?=(?:(?:van|von|de|der|den|da|del|di|le|la)\s+)*[A-ZÀ-Þ][\w'’\-]+(?:\s[A-ZÀ-Þ][\w'’\-]+)?"
    r"\s[A-Z]{1,4}(?:-[A-Z])?(?:,\s[A-ZÀ-Þ]|\.\s(?:1[6-9]|20)\d{2}[a-z]?\.))"
)


def _split_author_year(block: str) -> list[str]:
    """A PDF block may hold several unnumbered entries; split where a new "Surname, I." entry begins after
    the previous one ended (it already has a year and some length)."""
    parts, last = [], 0
    for m in _AY_START.finditer(block):
        before = block[last:m.start()]
        if YEAR_RE.search(before) and len(before) > 40:
            parts.append(before)
            last = m.end()
    parts.append(block[last:])
    return parts


_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                       "dec"), start=1)}
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_ACCESS = re.compile(r"(?:accessed|cited|retrieved|viewed|last visited|consulted)(?:\s+(?:on|at))?\s*:?\s*"
                     r"(?P<d>[^\]\)\n]{4,40})", re.I)


_URL_START = re.compile(r"https?://|\bwww\.", re.I)
_URL_PART = re.compile(r"[^\s<>\"'\]\[]+")


def _urlish(piece: str) -> bool:
    return bool(re.search(r"[/_\-=&?#%]|\.\w", piece)) and not re.match(r"(?:https?:|www\.)", piece, re.I)


def _url_at(text: str, start: int) -> str:
    """The address starting at ``start``, rejoined over the spaces a PDF line break leaves in it
    ("https:// who.int", "www. who.int", "fact- sheets/x", "salud. gob.ec/a", "uspreventi veservices.org/x",
    "?id= L20&from =export"): the next piece is joined only when it looks like more address (has "/", "_",
    "-", "=", "&", "?", "#" or ".x") and is not another address; a word like "Accessed" or "[cited" never is."""
    url = _URL_PART.match(text, start).group(0)
    pos = start + len(url)
    while True:
        m = re.match(r"[ \t]*\n?[ \t]*(" + _URL_PART.pattern + ")", text[pos:])
        if not m or m.start(1) == 0:
            break
        nxt = m.group(1)
        ends = url[-1:]
        archived = re.search(r"archive\.org/web/\d+\w*/$", url) and re.match(r"(?:https?:|www\.)", nxt, re.I)
        if archived or ends == "=" and re.match(r"\w+(?:[&#]|$)", nxt) or _urlish(nxt) and (
                ends in "/-_?=&~%." or nxt[0] in "=&?#/" or (ends.isalnum() and re.match(r"[a-z0-9]", nxt))):
            url += nxt
            pos += m.end()
        else:
            break
    return url


def find_url(raw: str) -> str | None:
    """The web address in a reference entry; doi.org links are DOIs, not web pages."""
    raw = re.sub(r"[\u200b\u00ad\u2060\ufeff]", "", raw).replace("\u2011", "-")
    for m in _URL_START.finditer(raw):
        if m.start() and raw[m.start() - 1] in "/.":  # "http://www.x" was already taken from "http://"
            continue
        u = _url_at(raw, m.start()).rstrip(".,;:>#")
        while u.endswith(")") and u.count("(") < u.count(")"):
            u = u[:-1].rstrip(".,;:")
        if re.match(r"(?:https?://)?(?:dx\.)?doi\.org/", u, re.I) or len(u) < 12:
            continue
        return u if u.lower().startswith("http") else "https://" + u
    return None


def accessed_date(raw: str) -> str | None:
    """"Accessed 12 March 2021", "accessed on March 12, 2021", "[cited 2021 Mar 12]", "Accessed: 2021-03-12"."""
    for m in _ACCESS.finditer(raw):
        if d := _date(m.group("d")):
            return d
    return None


def _date(d: str) -> str | None:
    if x := re.search(r"(20\d\d|19\d\d)-(\d\d)-(\d\d)", d):
        return x.group(1) + x.group(2) + x.group(3)
    for rx, order in ((rf"(\d{{1,2}})(?:st|nd|rd|th)?\s+{_MON},?\s+((?:19|20)\d\d)", "dmy"),
                      (rf"{_MON}\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+((?:19|20)\d\d)", "mdy"),
                      (rf"((?:19|20)\d\d)\s+{_MON}\s+(\d{{1,2}})", "ymd"),
                      (rf"{_MON}\s+((?:19|20)\d\d)", "my")):
        if x := re.search(rx, d, re.I):
            g = x.groups()
            if order == "dmy":
                day, mon, year = g
            elif order == "mdy":
                mon, day, year = g
            elif order == "ymd":
                year, mon, day = g
            else:
                (mon, year), day = g, "1"
            return f"{year}{_MONTHS[mon.lower()[:3]]:02d}{int(day):02d}"
    if x := re.search(r"(\d{1,2})[./](\d{1,2})[./]((?:19|20)\d\d)", d):
        return f"{x.group(3)}{int(x.group(2)):02d}{int(x.group(1)):02d}"  # day first: the usual outside the US
    return None


def parse_entry(index: int, number: int | None, raw: str, paragraph_id: str | None = None) -> Reference:
    doi = None
    m = DOI_RE.search(_join_doi(raw))
    if m:
        doi = clean_doi(m.group(1))
    pmid = PMID_RE.search(raw)
    year = pick_year(raw)
    first_author = None
    am = re.match(r"^\s*((?:(?:van|von|de|der|den|da|del|di|le|la)\s+)*[A-ZÀ-ɏ][\w'’\-]+)", raw)
    if am:
        first_author = am.group(1)
    fm = _FULLNAME_BLOCK.match(re.sub(r"\s+", " ", raw).strip())
    if fm and not _vancouver_title(raw):
        # "Jimmy Lei Ba, Jamie Ryan Kiros, and Geoffrey E Hinton." -> the first author's surname is "Ba"
        first_author = [w for w in fm.group("first").split() if not re.fullmatch(r"[A-ZÀ-Þ]\.?", w)][-1]
    return Reference(index=index, number=number, raw=raw, paragraph_id=paragraph_id, doi=doi,
                     pmid=pmid.group(1) if pmid else None, year=year,
                     first_author=first_author, title=guess_title(raw), url=find_url(raw),
                     accessed=accessed_date(raw))


_INITIALS = r"[A-ZÀ-Þ]{1,4}(?:-[A-ZÀ-Þ]{1,2})?"
_AUTHOR = re.compile(
    rf"^(?:et al\.?|(?:[\w'’\-]+\s){{1,4}}{_INITIALS}|{_INITIALS}\s(?:[\w'’\-]+\s?){{1,3}}"
    r"|[\w'’\-]+(?:\s[\w'’\-]+){0,5}\s(?:Investigators|Group|Collaborators|Consortium|Committee|Trialists|Collaboration))$"
)


def _vancouver_title(text: str) -> str | None:
    """Vancouver: "Surname AB, Surname CD, et al. Title. Journal. 2020;..." -> the sentence after the author block."""
    parts = re.split(r"(?<=[.?!])\s+", text)
    if len(parts) < 2:
        return None
    authors = [a.strip() for a in re.split(r"[,;]\s*|\s+and\s+", parts[0].rstrip(".")) if a.strip()]
    if not authors or not all(_AUTHOR.match(a) for a in authors):
        return None
    title = parts[1].rstrip(".").strip()
    return title if len(title) > 15 else None


def pick_year(raw: str) -> str | None:
    """Publication year: "(2019)" (APA), then "2004;" (Vancouver), then the last year of the entry. Years inside
    DOIs, URLs, arXiv ids ("arXiv:1607.06450", "abs/1703.03906") and page ranges are ignored."""
    text = re.sub(r"\b10\.\d{4,9}/\S+|https?://\S+|\b(?:abs/)?\d{4}\.\d{4,5}(?:v\d+)?\b|\b\d+\s*[-–]\s*\d+\b",
                  " ", _join_doi(raw))
    for rx in (r"\(((?:1[6-9]|20)\d{2})[a-z]?(?:,[^)]*)?\)", r"\b((?:1[6-9]|20)\d{2})[a-z]?\s*;"):
        m = re.search(rx, text)
        if m:
            return m.group(1)
    years = YEAR_RE.findall(text)
    return years[-1] if years else None


_NAME = r"[A-ZÀ-Þ][\w'’\-]+(?:\s(?:[A-ZÀ-Þ]\.?|[A-ZÀ-Þ][\w'’\-]+|van|von|de|der|den|da|del|di|le|la)){1,4}"
_FULLNAME_BLOCK = re.compile(
    rf"^(?P<first>{_NAME})(?:(?:,\s{_NAME})*,?\sand\s{_NAME}|,\set al\.?)?\.\s(?P<title>[^.?!]{{10,}}[.?!])(?:\s|$)")


def guess_title(raw: str) -> str | None:
    text = re.sub(r"\s+", " ", raw).strip()
    t = _vancouver_title(text)
    if t:
        return t
    # APA / Harvard: Authors (2019). Title. Journal...
    m = re.search(r"\((?:1[6-9]|20)\d{2}[a-z]?\)\.?\s+(.+?[.?!])(?:\s|$)", text)
    if m:
        return m.group(1).rstrip(".").strip()
    # full names (CS style): "Jimmy Lei Ba, Jamie Ryan Kiros, and Geoffrey E Hinton. Layer normalization. arXiv..."
    m = _FULLNAME_BLOCK.match(text)
    if m:
        return m.group("title").rstrip(".").strip()
    # AMA / Cureus: Authors: Title. Journal. 2020
    m = re.match(r"^[^:]{3,400}?(?:et al\.?)?\s*:\s+(.+?[.?!])(?:\s|$)", text)
    if m and re.search(r"[A-Z]{1,3}\b|et al", text[: m.start(1)]):
        return m.group(1).rstrip(".").strip()
    # Fallback for nonstandard Vancouver author blocks. Scan to the author
    # terminator once. Repeating a pattern that can itself consume commas
    # caused exponential backtracking on long lists of initials without a dot.
    m = re.match(r"^[^.]*?\b[A-Z]{1,3}(?:\.|,\s*et al\.?)\s+(.+?[.?!])(?:\s|$)", text)
    if m and len(m.group(1)) > 15:
        return m.group(1).rstrip(".").strip()
    parts = [p.strip() for p in re.split(r"\.\s+", text) if p.strip()]
    if len(parts) >= 2:
        return max(parts[:3], key=len)
    return None
