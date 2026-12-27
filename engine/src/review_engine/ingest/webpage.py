"""Readable text of a web page (a cited news article, report page, blog post, organisation fact sheet).

No scripts are run and nothing the page links to is loaded: the text comes from the HTML as downloaded.
Menus, headers, footers, cookie banners, forms and scripts are dropped; when the page marks its article
(``<article>`` or ``<main>``), only that part is kept. Pages that build their text with JavaScript give
little or no text here; the caller then tries the archived copy.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import unescape
from html.parser import HTMLParser

_SKIP = {"script", "style", "noscript", "svg", "template", "iframe", "nav", "header", "footer", "aside", "form",
         "button", "select", "dialog", "canvas", "object", "math"}
_BLOCK = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "br", "tr", "section", "article", "main",
          "blockquote", "pre", "td", "th", "dd", "dt", "figcaption", "caption", "table", "ul", "ol", "hr", "summary"}
_VOID = {"br", "hr", "img", "meta", "link", "input", "source", "wbr", "area", "base", "col", "embed", "param", "track"}
_ROLES = {"navigation", "banner", "contentinfo", "search", "dialog", "alert", "complementary", "menu", "menubar"}
_BOILER = re.compile(r"(?:^|[\s_-])(?:cookie|consent|gdpr|newsletter|subscribe|paywall|share|social|breadcrumb|"
                     r"sidebar|related|recommend|advert|ads?|promo|popup|modal|skip-link|comments?)(?:$|[\s_-])", re.I)


@dataclass
class WebPage:
    title: str | None
    text: str
    url: str | None = None  # the page's own address (canonical link, og:url, or "saved from url")
    meta: dict[str, str] = field(default_factory=dict)

    @property
    def words(self) -> int:
        return len(self.text.split())


class _Reader(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool]] = []  # (tag, starts a skipped subtree)
        self.skip = 0
        self.zones: dict[str, int] = {"article": 0, "main": 0}
        self.parts: dict[str, list[str]] = {"all": [], "article": [], "main": []}
        self.title: list[str] = []
        self.in_title = False
        self.meta: dict[str, str] = {}
        self.canonical: str | None = None

    def _out(self, s: str):
        self.parts["all"].append(s)
        for z, depth in self.zones.items():
            if depth:
                self.parts[z].append(s)

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            name = (a.get("name") or a.get("property") or "").lower()
            if name and a.get("content") and name not in self.meta:
                self.meta[name] = unescape(a["content"]).strip()
            return
        if tag == "link" and "canonical" in a.get("rel", "").lower().split() and a.get("href"):
            self.canonical = a["href"]
            return
        if tag == "title":
            self.in_title = True
        if tag in _VOID:
            if tag in ("br", "hr") and not self.skip:
                self._out("\n")
            return
        boiler = (tag in _SKIP or a.get("role", "").lower() in _ROLES or "hidden" in a or
                  a.get("aria-hidden") == "true" or bool(_BOILER.search(a.get("class", "") + " " + a.get("id", ""))))
        if tag in ("article", "main") and not self.skip:
            boiler = False  # a page's own article is never boilerplate, whatever its classes say
        self.stack.append((tag, boiler))
        if boiler:
            self.skip += 1
        if tag in self.zones and not self.skip:
            self.zones[tag] += 1
        if tag in _BLOCK and not self.skip:
            self._out("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if tag in _VOID:
            return
        # close up to the matching open tag (HTML in the wild is often unbalanced)
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                for t, boiler in reversed(self.stack[i:]):
                    if t in self.zones and not self.skip and self.zones[t]:
                        self.zones[t] -= 1
                    if boiler:
                        self.skip -= 1
                    if t in _BLOCK and not self.skip:
                        self._out("\n")
                del self.stack[i:]
                break

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)
        elif not self.skip:
            self._out(data)

    def handle_comment(self, data):
        m = re.search(r"saved from url=\(\d+\)(\S+)", data)
        if m and not self.canonical:
            self.canonical = m.group(1)


def _clean(parts: list[str]) -> str:
    text = "".join(parts).replace("\xa0", " ")
    lines = [re.sub(r"[ \t\r\f\v]+", " ", ln).strip() for ln in text.split("\n")]
    out: list[str] = []
    for ln in lines:
        if ln:
            out.append(ln)
        elif out and out[-1] != "":
            out.append("")
    return "\n".join(out).strip()


def decode(body: bytes) -> str:
    head = body[:4096].decode("ascii", "replace")
    m = re.search(r"""<meta[^>]+charset=["']?([\w-]+)""", head, re.I)
    for enc in ([m.group(1)] if m else []) + ["utf-8", "cp1252"]:
        try:
            return body.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", "replace")


def is_html(body: bytes) -> bool:
    head = body[:65536].lower()
    return head.lstrip().startswith(b"<!doctype html") or any(t in head for t in (b"<html", b"<head", b"<body"))


def read_html(html: str | bytes) -> WebPage:
    if isinstance(html, bytes):
        html = decode(html)
    r = _Reader()
    try:
        r.feed(html)
        r.close()
    except Exception:  # noqa: BLE001 - keep what was read before the broken part
        pass
    texts = {k: _clean(v) for k, v in r.parts.items()}
    n = {k: len(v.split()) for k, v in texts.items()}
    # the marked article, unless it holds only a fraction of the page's text (a teaser box marked <article>)
    best = next((k for k in ("article", "main") if n[k] >= 120 and n[k] >= 0.25 * n["all"]), "all")
    title = r.meta.get("citation_title") or r.meta.get("og:title") or re.sub(r"\s+", " ", "".join(r.title)).strip()
    url = r.canonical or r.meta.get("og:url")
    return WebPage(title=title or None, text=texts[best], url=url, meta=r.meta)
