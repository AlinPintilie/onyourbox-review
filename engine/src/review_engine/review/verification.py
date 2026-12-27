"""Offline checks for proposed edits. No model-supplied verdicts, URLs, quotes or page numbers."""
from collections import Counter, defaultdict
import re
import json
import sqlite3
from urllib.parse import quote
from pathlib import Path

from ..ai.sentences import split
from ..detect.references import resolve_detail
from .terminology import check_term, open_mesh
from .editorial_rules import rule_match, serial_comma


def _words(text):
    return set(re.findall(r"[^\W_]{4,}", text.casefold())) - {"this", "that", "were", "from", "with", "have", "been"}


def _clean(text):
    return re.sub(r"\s+([.,;:])", r"\1", " ".join(text.split()))


def _publisher_headings(library):
    """Optional DOI-to-heading mapping supplied by the local library owner."""
    root = getattr(library, "root", None)
    if not root:
        return {}
    try:
        entries = json.loads((root / "publisher-headings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(entries, dict):
        return {}
    return {key.lower(): text for key, text in entries.items() if isinstance(text, str)}


def _authority(ref, before, after, headings):
    """Compare the changed expression against a registered title or a curated publisher heading."""
    doi = (ref.get("doi") or "").lower()
    if not re.fullmatch(r"10\.\d{4,9}/\S+", doi):
        return
    url = "https://doi.org/" + quote(doi, safe="/:;()")
    for label, heading in (("Registered title", ref.get("registered_title")),
                           ("Local library · publisher heading", headings.get(doi))):
        if not heading or len(heading.split()) < 4:
            continue
        # Expanded society names can occur with or without parenthesised initials.
        expanded = re.sub(r" \([A-Z]+\)", "", heading)
        for wording in dict.fromkeys((heading, expanded, expanded.replace(" and the ", " and "))):
            for text, other, status in ((before, after, "contradicted"), (after, before, "verified")):
                if wording not in text or wording in other:
                    continue
                left, right = text.split(wording, 1)
                if not other.startswith(left) or not other.endswith(right):
                    continue
                alternate = other[len(left):len(other)-len(right)]
                words = _words(wording)
                if not words or len(words & _words(alternate)) < .8 * len(words):
                    continue
                reason = ("The proposed wording matches the publication." if status == "verified" else
                          "The publication uses the original wording. Check the proposed change against it.")
                return dict(status=status, label=label, url=url, doi=doi, quote=heading, reason=reason)


def _passages(source):
    # Split each physical page independently so a quote can always be found on the linked page.
    for a, b in zip(source.page_starts, source.page_starts[1:] + [len(source.text)]):
        for start, end in split(source.text[a:b], a):
            if 20 <= end-start <= 700:
                raw = source.text[start:end]
                yield _clean(raw), raw, source.page_of(start), _words(raw)


def verify_edits(result, library, preferences=None):
    """Attach a versioned check to every editorial finding, including inconclusive ones."""
    doc = result.document
    edits = [f for f in result.findings if f.kind == "editorial"]
    if not edits:
        return
    refs = {r["index"]: r for r in result.references}
    sources = {s["sha"]: s for s in result.sources if s.get("origin") != "prior" and s["sha"] != doc.sha256}
    resolution = resolve_detail(doc)
    ambiguous = {p for p, *_ in resolution.near + resolution.ties}
    numbers = Counter(r.number or r.index for r in doc.references)
    citations = defaultdict(list)
    for pos, (c, targets) in enumerate(zip(doc.citations, resolution.resolved)):
        uncertain = pos in ambiguous or c.ai_links or any(numbers[n] != 1 for n in c.numbers)
        citations[c.paragraph_id].append((c, [] if uncertain else targets))
    cache = {}
    headings = _publisher_headings(library)

    def check(f):
        loc, new = f.location, f.data.get("replacement")
        if not loc or not new:
            return dict(status="unverified", reason="No exact replacement to check.")
        p = doc.paragraph(loc.paragraph_id)
        a, b = loc.start, loc.end
        if p.text[a:b] != loc.text or not 0 <= a < b <= len(p.text):
            return dict(status="unverified", reason="The manuscript text could not be matched.")
        revised = p.text[:a] + new + p.text[b:]
        markers = citations[p.id]
        for c, ids in markers:
            if a < c.end and c.start < b and c.raw not in new:
                return dict(status="unverified", reason="The proposal changes a citation. Check it manually.")
        candidates = []
        for index in sorted({i for c, ids in markers for i in ids}):
            ref = refs.get(index)
            if ref and not ref.get("retracted"):
                if match := _authority(ref, loc.text, new, headings):
                    candidates.append(match)
        span = next(((s,e) for s,e in split(p.text) if s <= a < b <= e), None)
        if span:
            start, end = span
            before, after = p.text[start:end], revised[start:end+len(new)-(b-a)]
            for left, right, status in ((before, after, "verified"), (after, before, "contradicted")):
                if rule := rule_match(left, right, doc.language, preferences or {}):
                    candidates.append(dict(status=status, **rule))
        if candidates:
            if len({m["status"] for m in candidates}) > 1:
                return dict(status="unverified", reason="The applicable rules or sources disagree.", alternatives=candidates)
            return candidates[0]
        if not span:
            return dict(status="unverified", reason="The edit spans multiple sentences. Review it manually.")
        if doc.language == "en" and (style := serial_comma(before, after)):
            return style
        if f.data.get("category") in {"terminology", "spelling", "word_choice"}:
            if term := check_term(mesh, before, after):
                return term
        cited = [(c, ids) for c, ids in markers if start <= c.start and c.end <= end]
        if not cited:
            return dict(status="unverified", reason="No matching rule or citation in this sentence.")
        if any(not ids for c, ids in cited):
            return dict(status="unverified", reason="The citation is missing or ambiguous.")
        for c, ids in cited:
            before, after = before.replace(c.raw, ""), after.replace(c.raw, "")
        before, after = _clean(before), _clean(after)
        query = _words(after)
        best, score, exact = None, 0, {}
        missing = False
        found_original = None
        for index in sorted({i for c, ids in cited for i in ids}):
            ref = refs.get(index, {})
            sha, doi = ref.get("source_sha"), ref.get("doi")
            source = sources.get(sha)
            if (not source or ref.get("retracted") or ref.get("match_method") not in
                    ("doi", "fetched (PMC OA)", "web page", "web address")
                    or (source.get("doi") and doi and source["doi"].lower() != doi.lower())):
                missing = True
                continue
            if library is None:
                missing = True
                continue
            if sha not in cache:
                cache[sha] = list(_passages(library.text(sha)))
            if not cache[sha]:
                missing = True
            for sentence, raw, page, words in cache[sha]:
                overlap = len(query & words)
                rank = 2*overlap / max(1, len(query)+len(words))
                if sentence not in (before, after) and (overlap < 4 or rank < .52 or rank <= score):
                    continue
                ev = dict(label=ref.get("registered_title") or source["label"], sha=sha,
                          quote=raw, page=page, doi=doi)
                if doi and re.fullmatch(r"10\.\d{4,9}/\S+", doi):
                    ev["url"] = "https://doi.org/" + quote(doi, safe="/:;()")
                if rank > score:
                    score, best = rank, ev
                if len(query) >= 4 and before != after:
                    if sentence == after:
                        exact["verified"] = ev
                    elif sentence == before:
                        found_original = ev
                        if re.findall(r"\d+(?:[.,]\d+)?", before) != re.findall(r"\d+(?:[.,]\d+)?", after):
                            exact["contradicted"] = ev
        if found_original and "verified" in exact:
            return dict(status="unverified", reason="The sources contain conflicting versions.", alternatives=[found_original, exact["verified"]])
        if exact and not missing and len({i for c, ids in cited for i in ids}) == 1:
            status, ev = next(iter(exact.items()))
            reason = ("The revised sentence matches the cited text verbatim. Check quotation requirements."
                      if status == "verified" else "The cited sentence contains the original numbers, not the proposed values.")
            return dict(status=status, reason=reason, **ev)
        if best:
            return dict(status="unverified", reason="Related passage only. The full change could not be confirmed.", **best)
        return dict(status="unverified", reason=("No reliable full text for one or more citations." if missing else
                                                "No supporting passage found in the cited text."))

    try:
        mesh = open_mesh(library)
    except sqlite3.Error:
        mesh = None
    try:
        counts = Counter()
        for f in edits:
            try:
                verdict = check(f)
            except (KeyError, OSError, ValueError, sqlite3.Error):
                verdict = dict(status="unverified", reason="The source or manuscript location could not be read.")
            f.data["verification"] = verdict
            counts[verdict["status"]] += 1
    finally:
        if mesh:
            mesh.close()
    result.manifest["editorial_verification"] = {"version": 1, "counts": dict(counts)}


def verify_legacy(result, library_dir=None):
    """Older reports can be checked in memory without rewriting run.json or repeating AI calls."""
    from ..config import default_home
    from ..library.store import SourceLibrary

    if result.manifest.get("editorial_verification") or not any(f.kind == "editorial" for f in result.findings):
        return
    root = Path(library_dir) if library_dir else default_home() / "library"
    lib = None
    try:
        if (root / "library.sqlite3").is_file():
            lib = SourceLibrary(root)
    except (OSError, sqlite3.Error):
        pass
    try:
        verify_edits(result, lib)
    finally:
        if lib:
            lib.close()
