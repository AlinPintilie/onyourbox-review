"""Match sources to bibliography entries: DOI first, then the web address, then fuzzy title on the first pages."""

from __future__ import annotations

from rapidfuzz import fuzz

from ..detect.normalize import loose
from ..model import Reference
from .store import SourceLibrary, SourceRecord


def match_sources(refs: list[Reference], sources: list[SourceRecord], library: SourceLibrary,
                  metadata_only: set[str] | None = None) -> tuple[dict[int, str], dict[int, str]]:
    """Return (reference index -> source sha, reference index -> method)."""
    metadata_only = metadata_only or set()
    out: dict[int, str] = {}
    how: dict[int, str] = {}
    by_doi = {r.doi: r.index for r in refs if r.doi}

    # 1) DOI: explicit metadata (fetched sources) wins, then the earliest DOI printed on the first pages
    primary = {s.sha: library.primary_doi(s) for s in sources} if by_doi else {}
    for s in sources:
        meta_doi = primary.get(s.sha)
        if meta_doi and meta_doi in by_doi and by_doi[meta_doi] not in out:
            out[by_doi[meta_doi]] = s.sha
            how[by_doi[meta_doi]] = "doi"
    used = set(out.values())
    for s in sources:
        if s.sha in used or s.sha in metadata_only or not by_doi or primary.get(s.sha):
            continue
        for d in s.dois:
            if d in by_doi and by_doi[d] not in out:
                out[by_doi[d]] = s.sha
                how[by_doi[d]] = "doi"
                used.add(s.sha)
                break

    # 2) web address: a page the app downloaded, or one saved from a browser (its canonical address)
    from ..fetch.web import norm_url

    by_url: dict[str, int] = {}
    for r in refs:
        if r.url and r.index not in out:
            by_url.setdefault(norm_url(r.url), r.index)
    for s in sources:
        u = s.meta.get("url")
        if s.sha not in used and u and (ri := by_url.get(norm_url(u))) is not None and ri not in out:
            out[ri] = s.sha
            how[ri] = "web address"
            used.add(s.sha)

    # 3) fuzzy title against the beginning of the source text
    pending_refs = [r for r in refs if r.index not in out and r.title and len(r.title) >= 20]
    if not pending_refs:
        return out, how
    pending_src = [s for s in sources if s.sha not in used and s.sha not in metadata_only]
    scored = []
    heads = {s.sha: loose(library.text(s.sha).text[:6000]) for s in pending_src}
    for r in pending_refs:
        t = loose(r.title)
        for s in pending_src:
            score = fuzz.partial_ratio(t, heads[s.sha])
            if score >= 90:
                scored.append((score, r.index, s.sha))
    for score, ri, sha in sorted(scored, reverse=True):
        if ri not in out and sha not in used:
            out[ri] = sha
            how[ri] = f"title ({score:.0f}%)"
            used.add(sha)
    return out, how
