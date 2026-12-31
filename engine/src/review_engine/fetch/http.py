"""The only module that talks to the network.

Every request is checked against the privacy level, logged (the log goes into the run output), and
GET responses are cached on disk so re-runs are fast and reproducible.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import socket
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from .. import __version__

USER_AGENT = f"onyourbox-review/{__version__} (open-source local paper checker)"


class PrivacyError(RuntimeError):
    pass


def public_host(url: str) -> bool:
    """True when every address of the link's host is on the public internet. Links taken from a paper (which may
    be someone else's) must not make this computer open pages on its own network (a router, a local server)."""
    try:
        u = httpx.URL(url)
        if u.scheme not in ("http", "https") or not u.host:
            return False
        infos = socket.getaddrinfo(u.host, u.port or (443 if u.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError, ValueError, httpx.InvalidURL):
        return False
    return bool(infos) and all(ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in infos)


@dataclass
class NetEntry:
    time: float
    purpose: str
    url: str
    status: int | str
    cached: bool


@dataclass
class Net:
    privacy_level: int
    cache_path: Path
    contact_email: str | None = None
    ttl_seconds: int = 7 * 24 * 3600
    log: list[NetEntry] = field(default_factory=list)

    def __post_init__(self):
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.cache_path)
        self._db.execute("CREATE TABLE IF NOT EXISTS http (key TEXT PRIMARY KEY, t REAL, status INTEGER, body BLOB)")
        headers = {"User-Agent": USER_AGENT}
        self._client = httpx.Client(timeout=30, headers=headers, follow_redirects=True)
        self._last: dict[str, float] = {}

    def close(self):
        self._client.close()
        self._db.close()

    def _require(self, level: int, purpose: str):
        if self.privacy_level < level:
            raise PrivacyError(f"'{purpose}' needs privacy level {level}, current level is {self.privacy_level}")

    def _throttle(self, url: str, min_interval: float = 0.12):
        host = httpx.URL(url).host
        wait = self._last.get(host, 0) + min_interval - time.time()
        if wait > 0:
            time.sleep(wait)
        self._last[host] = time.time()

    def get(self, url: str, params: dict | None = None, *, purpose: str, level: int = 1,
            binary: bool = False, cache: bool = True, max_bytes: int = 20 * 2**20,
            public_only: bool = False, deadline: float = 180, redact_query: bool = False) -> tuple[int, bytes]:
        """GET with privacy check, log and cache. Returns (status, body). A body over ``max_bytes`` is dropped
        (status 0, logged as "too large"). ``public_only``: the link and every redirect must point to the public
        internet (status 0, logged as "not a public address" otherwise)."""
        self._require(level, purpose)
        req = self._client.build_request("GET", url, params=params)
        full = str(req.url)
        log_url = full.partition("?")[0] if redact_query else full
        key = hashlib.sha256(full.encode()).hexdigest()
        if cache:
            row = self._db.execute("SELECT t, status, body FROM http WHERE key=?", (key,)).fetchone()
            if row and time.time() - row[0] < self.ttl_seconds:
                self.log.append(NetEntry(time.time(), purpose, log_url, row[1], True))
                return row[1], row[2]
        self._throttle(full)
        status: int | str
        body = b""
        for attempt in range(3):
            try:
                resp = self._send(req, public_only)
                if resp is None:
                    status = "not a public address"
                    break
                try:
                    n = int(resp.headers.get("Content-Length") or 0)
                    chunks, got = [], 0
                    slow = False
                    if n <= max_bytes:
                        t_end = time.time() + deadline
                        for chunk in resp.iter_bytes():
                            got += len(chunk)
                            if got > max_bytes:
                                break
                            chunks.append(chunk)
                            if time.time() > t_end:  # a server trickling bytes would never hit the read timeout
                                slow = True
                                break
                    if slow:
                        status, body = "error: too slow", b""
                        break
                    if n > max_bytes or got > max_bytes:
                        status, body = "too large", b""
                        break
                    status, body = resp.status_code, b"".join(chunks)
                finally:
                    resp.close()
                if status in (429, 502, 503, 504):
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break
            except httpx.HTTPError as e:
                status = f"error: {type(e).__name__}"
                time.sleep(1.0 * (attempt + 1))
        self.log.append(NetEntry(time.time(), purpose, log_url, status, False))
        if isinstance(status, int) and cache and (status == 200 or status == 404):
            with self._db:
                self._db.execute("INSERT OR REPLACE INTO http VALUES (?,?,?,?)", (key, time.time(), status, body))
        return (status if isinstance(status, int) else 0), body

    def _send(self, req: httpx.Request, public_only: bool) -> httpx.Response | None:
        if not public_only:
            return self._client.send(req, stream=True)
        for _ in range(8):  # follow redirects by hand so each hop is checked
            if not public_host(str(req.url)):
                return None
            resp = self._client.send(req, stream=True, follow_redirects=False)
            if not resp.is_redirect:
                return resp
            nxt = resp.next_request
            resp.close()
            if nxt is None:
                return None
            req = nxt
        return None

    def last_status(self) -> int | str:
        """The status of the latest request as logged: a number, or a reason ("error: ConnectError", ...)."""
        return self.log[-1].status if self.log else 0

    def get_json(self, url: str, params: dict | None = None, *, purpose: str, level: int = 1,
                 redact_query: bool = False) -> tuple[int, dict | None]:
        status, body = self.get(url, params, purpose=purpose, level=level, redact_query=redact_query)
        if status != 200:
            return status, None
        try:
            return status, json.loads(body)
        except ValueError:
            return status, None
