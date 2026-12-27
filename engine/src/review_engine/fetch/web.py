"""Web pages cited in the reference list (privacy level 1: only the reference's own address is opened).

For a reference with a web address and no open-access article, the page is downloaded once, as a browser
would, without running its scripts or loading anything it links to. A PDF at that address (a report, a
guideline) is kept as a PDF; an HTML page is kept as HTML and its readable text is compared like any source.
When the page is gone (404, the site no longer exists) or has almost no text (a page built by JavaScript, a
cookie wall), the Internet Archive's copy closest to the date the author accessed it is used instead.
Only addresses on the public internet are opened (see ``http.public_host``).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from ..ingest.webpage import is_html, read_html
from .http import Net

WAYBACK_API = "https://archive.org/wayback/available"
MAX_BYTES = 50 * 2**20
MIN_WORDS = 150  # less than this is a cookie wall, a login page or a page built by JavaScript


@dataclass
class WebFetch:
    path: Path | None  # the downloaded page or PDF; None when nothing usable was found
    url: str  # the address in the reference
    status: int | str  # what the address itself answered
    archived: str | None = None  # Internet Archive timestamp (YYYYMMDDhhmmss) when its copy was used
    title: str | None = None

    @property
    def dead(self) -> bool:
        """The address no longer works: not found, gone, or the site does not exist any more."""
        s = self.status
        return s in (404, 410) or (isinstance(s, str) and any(x in s for x in ("ConnectError", "ConnectTimeout",
                                                                               "UnsupportedProtocol")))


def norm_url(u: str) -> str:
    """For matching: no scheme, no "www.", no fragment, no trailing slash, lower-case host."""
    u = re.sub(r"^https?://", "", u.strip(), flags=re.I).split("#")[0]
    host, _, rest = u.partition("/")
    host = host.lower().removeprefix("www.")
    return (host + ("/" + rest if rest else "")).rstrip("/")


def _usable(body: bytes) -> str | None:
    """"pdf" / "html" when the body is a document worth comparing, else None."""
    if body[:1024].lstrip().startswith(b"%PDF"):
        return "pdf"
    if is_html(body) and read_html(body).words >= MIN_WORDS:
        return "html"
    return None


def _save(body: bytes, kind: str, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / f"{hashlib.sha256(body).hexdigest()[:16]}.{kind}"
    out.write_bytes(body)
    return out


def fetch_web(net: Net, url: str, dest: Path, when: str | None = None) -> WebFetch:
    """Download the page at ``url`` (or its archived copy) into ``dest``. ``when``: YYYYMMDD or YYYY, the date
    the author read it, used to pick the archived copy."""
    get = dict(purpose="cited web page", binary=True, max_bytes=MAX_BYTES, public_only=True)
    status, body = net.get(url, **get)
    first = net.last_status() if status == 0 else status
    if status == 200 and (kind := _usable(body)):
        title = read_html(body).title if kind == "html" else None
        return WebFetch(_save(body, kind, dest), url, first, title=title)

    # the archived copy closest to when the author read the page
    params = {"url": url}
    if when:
        params["timestamp"] = when
    st, data = net.get_json(WAYBACK_API, params, purpose="archived copy of a cited web page")
    snap = (((data or {}).get("archived_snapshots") or {}).get("closest") or {})
    ts = str(snap.get("timestamp") or "")
    if st == 200 and snap.get("available") and re.fullmatch(r"\d{14}", ts):
        # "id_" asks for the page as it was archived, without the archive's own toolbar
        st2, body2 = net.get(f"https://web.archive.org/web/{ts}id_/{url}", **get)
        if st2 == 200 and (kind := _usable(body2)):
            title = read_html(body2).title if kind == "html" else None
            return WebFetch(_save(body2, kind, dest), url, first, archived=ts, title=title)
    return WebFetch(None, url, first)
