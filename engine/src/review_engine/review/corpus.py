"""Resolve the extra comparison sources for a single review."""
from __future__ import annotations

from dataclasses import replace
from typing import Callable

from ..fetch.http import Net
from ..fetch.scholarly import pmc_oa_pdf, search_open_articles
from ..library.store import SourceLibrary, SourceRecord


def select_library(records: list[SourceRecord], ids: list[str], all_library: bool,
                   current_prior: set[str]) -> list[SourceRecord]:
    # When a selected article also belongs to this run's prior folder, resolve its
    # ID normally. separate_corpora will count that file only as earlier work.
    eligible = [r for r in records if not r.is_prior or r.sha in current_prior]
    if all_library:
        return eligible
    by_sha = {r.sha: r for r in eligible}
    selected = {}
    for key in ids:
        if len(key) == 64:
            matches = [by_sha[key]] if key in by_sha else []
        else:
            matches = [r for r in eligible if r.sha.startswith(key)]
        if len(matches) != 1:
            raise ValueError(f"Library ID {key[:12]} is unavailable or ambiguous. Refresh the selection.")
        selected[matches[0].sha] = matches[0]
    return list(selected.values())


def explicit_source(s: SourceRecord) -> SourceRecord:
    """An explicit source folder overrides historical prior status for this run only."""
    if not s.is_prior:
        return s
    meta = s.meta.copy()
    meta.pop("prior_work", None)
    return replace(s, origin="user", meta=meta)


def separate_corpora(sources: list[SourceRecord], prior: list[SourceRecord], paper_sha: str,
                     doi: str | None, lib: SourceLibrary) -> tuple[list[SourceRecord], list[SourceRecord]]:
    """Deduplicate by file, give the explicit prior folder priority, exclude the paper in both sets."""
    def eligible(s):
        return s.sha != paper_sha and not (doi and lib.primary_doi(s) == doi)

    own = {s.sha: replace(s, origin="prior") for s in prior if eligible(s)}
    ordinary = {s.sha: s for s in sources if s.sha not in own and not s.is_prior and eligible(s)}
    return list(ordinary.values()), list(own.values())


def discover(net: Net, terms: str, lib: SourceLibrary, records: list[SourceRecord], say: Callable[[str], None]):
    """Optional discovery failures must leave the local comparison usable."""
    say("Searching Europe PMC for additional articles")
    try:
        articles = search_open_articles(net, terms)
    except Exception as e:
        say(f"Europe PMC search unavailable ({type(e).__name__})")
        return [], {"status": "unavailable", "attempted": 0}
    # Older downloads used the same PMCID for the article and its attachments.
    # Revalidate once through the archive even when an attachment has no title.
    existing = {s.meta.get("pmcid"): s for s in records
                if s.origin == "fetched" and not s.is_prior and s.meta.get("pmc_main_pdf") is True}
    found = []
    for info in articles:
        say(f"Checking open-access article {info.pmcid}")
        if info.pmcid in existing:
            found.append(existing[info.pmcid])
            continue
        try:
            path = pmc_oa_pdf(net, info.pmcid, lib.root / "downloads", info)
            if path:
                found.append(lib.add_file(path, origin="fetched", meta={
                    "pmcid": info.pmcid, "doi": info.doi or None, "license": info.license,
                    "title": info.title, "via": "PMC OA", "pmc_main_pdf": True,
                }))
        except Exception as e:
            say(f"Skipped {info.pmcid} ({type(e).__name__})")
    return found, {"status": "complete", "attempted": len(articles), "available": len(found)}
