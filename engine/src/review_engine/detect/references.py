"""Citation ↔ bibliography consistency checks (deterministic)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from rapidfuzz import fuzz

from ..model import Citation, Document, Reference
from ..review.findings import Evidence, Finding, Location, Severity
from .normalize import fold, loose


def ref_by_number(doc: Document) -> dict[int, int]:
    """Citation number -> reference index."""
    out = {}
    for r in doc.references:
        out[r.number if r.number is not None else r.index] = r.index
    return out


_PARTICLES = {"van", "von", "de", "der", "den", "da", "del", "di", "le", "la"}


def _author_block(raw: str, year: str | None) -> str:
    """The part of an entry before its year or title: where the authors are."""
    i = raw.find(year) if year else -1
    return raw[: i if 0 < i < 400 else 200]


def _surnames(block: str) -> list[str]:
    return [w for w in re.findall(r"[A-ZÀ-ÞĀ-ſ][\w'’\-]+", block) if len(w) > 1 and not w.isupper() or len(w) > 3]


def _key_context(c: Citation, surname: str) -> tuple[bool, str | None]:
    """(et al. follows the surname, second author's surname) as written in the citation:
    "Smith et al." -> (True, None), "Smith and Jones" / "Smith, Jones, et al." -> (.., "Jones")."""
    m = re.search(rf"{re.escape(surname)}(?:['’]s)?((?:[\s,]+(?:and\s+|&\s*)?(?:et\s*al\.?|(?:(?:van|von|de|der|den|da|del|di|le|la)\s+)*[A-ZÀ-Þ][\w'’\-]+))*)",
                  c.raw)
    tail = m.group(1) if m else ""
    names = [w for w in re.findall(r"[A-ZÀ-Þ][\w'’\-]+", tail)]
    return bool(re.search(r"et\s*al", tail)), (names[0] if names else None)


def _pick(c: Citation, surname: str, year: str, hits: list[int], refs: dict) -> list[int]:
    """Several entries share first author and year: the year suffix ("2020a"), the second author and the number
    of authors (et al. = three or more) decide; still tied -> all of them stay candidates."""
    if len(hits) <= 1:
        return hits
    if len(year) == 5:
        by_suffix = [i for i in hits if re.search(rf"\b{year}\b", refs[i].raw)]
        if by_suffix:
            hits = by_suffix
    et_al, second = _key_context(c, surname)
    scored = []
    for i in hits:
        r = refs[i]
        block = fold(_author_block(r.raw, r.year))
        n = len({fold(w) for w in _surnames(_author_block(r.raw, r.year))})
        sc = 0
        if second:
            sc += 2 if fold(second.split()[-1]) in block else -2
        elif et_al:
            sc += 1 if n >= 3 else -1
        else:
            sc += 1 if n <= 2 else -1
        scored.append((sc, i))
    best = max(sc for sc, _ in scored)
    return [i for sc, i in scored if sc == best]


def _by_text(surname: str, year: str, refs: list[Reference]) -> list[int]:
    """Fallback when the first author could not be parsed (group authors, unusual layouts): entries whose author
    part contains the surname and whose text contains the year."""
    s = fold(surname)
    out = []
    for r in refs:
        if year[:4] not in r.raw:
            continue
        block = fold(_author_block(r.raw, year[:4]))
        if re.search(rf"(?<![\w]){re.escape(s)}(?![\w])", block):
            out.append(r.index)
    return out


@dataclass
class Candidate:
    index: int  # reference index
    name: int  # 0-100: how close the cited surname is to an author surname of the entry
    year: str  # "same", "near" (one year off) or "other"

    @property
    def score(self) -> float:
        return self.name + {"same": 30, "near": 10, "other": 0}[self.year]


def candidates(surname: str, year: str, refs: list[Reference], limit: int = 6) -> list[Candidate]:
    """Entries that could be the cited work although the key does not match exactly (a misspelt name, a year one
    off, a group author written as an acronym), best first."""
    s = fold(surname)
    y = int(year[:4])
    out = []
    for r in refs:
        block = _author_block(r.raw, r.year)
        names = [fold(w) for w in _surnames(block)] or [fold(r.first_author or "")]
        name = max((fuzz.ratio(s, n) for n in names if n), default=0)
        if surname.isupper() and len(surname) >= 2:  # "WHO" for "World Health Organization"
            initials = "".join(w[0] for w in re.findall(r"[A-ZÀ-Þ][\w'’\-]*", block))
            if surname in initials:
                name = max(name, 95)
        if r.raw and fold(surname) in fold(block):
            name = max(name, 100)
        years = {int(v) for v in re.findall(r"\b((?:1[6-9]|20)\d{2})\b", r.raw)}
        rel = "same" if y in years else "near" if {y - 1, y + 1} & years else "other"
        if name >= 75 or (rel == "same" and name >= 50):
            out.append(Candidate(r.index, name, rel))
    out.sort(key=lambda c: -c.score)
    return out[:limit]


@dataclass
class Resolution:
    resolved: list[list[int]]  # per citation, the reference indices it points to
    unresolved: list[tuple[Citation, str]]  # (citation, key label) linked to nothing
    ties: list[tuple[int, str, list[int]]]  # (citation position, key label, equally good entries)
    open: list[tuple[int, str, list[Candidate]]]  # unresolved keys that have near candidates (for the AI)
    near: list[tuple[int, str, int]]  # (citation position, key label, entry) linked despite a small mismatch


def resolve_detail(doc: Document) -> Resolution:
    out = Resolution([], [], [], [], [])
    by_num = ref_by_number(doc)
    refs = {r.index: r for r in doc.references}
    ay_index: dict[tuple[str, str], list[int]] = {}
    for r in doc.references:
        if r.first_author and r.year:
            ay_index.setdefault((fold(r.first_author), r.year), []).append(r.index)
    for pos, c in enumerate(doc.citations):
        targets: list[int] = []
        if c.style == "numeric":
            for n in c.numbers:
                if n in by_num:
                    targets.append(by_num[n])
                else:
                    out.unresolved.append((c, f"[{n}]"))
        else:
            for surname, year in c.keys:
                label = f"{surname}, {year}"
                if label in c.ai_links:
                    targets.append(c.ai_links[label])
                    if not _exact(surname, year, refs[c.ai_links[label]]):
                        out.near.append((pos, label, c.ai_links[label]))
                    continue
                hits = ay_index.get((fold(surname), year[:4]), []) or _by_text(surname, year, doc.references)
                hits = _pick(c, surname, year, hits, refs)
                if len(hits) == 1:
                    targets.append(hits[0])
                elif hits:
                    targets.append(hits[0])  # tied: the first, unless the AI decides otherwise
                    out.ties.append((pos, label, hits))
                else:
                    cands = candidates(surname, year, doc.references)
                    # one clear near match: a one-letter typo with the right year, or the right name a year off
                    strong = [k for k in cands if (k.name >= 85 and k.year == "same") or (k.name == 100 and k.year == "near")]
                    if len(strong) == 1 and (len(cands) == 1 or cands[1].score < strong[0].score - 10):
                        targets.append(strong[0].index)
                        out.near.append((pos, label, strong[0].index))
                    else:
                        out.unresolved.append((c, label))
                        if cands:
                            out.open.append((pos, label, cands))
        out.resolved.append(sorted(set(targets)))
    return out


def _exact(surname: str, year: str, r: Reference) -> bool:
    return fold(surname) in fold(_author_block(r.raw, r.year)) and year[:4] in r.raw


def resolve(doc: Document) -> tuple[list[list[int]], list[tuple[Citation, str]]]:
    """For each citation (same order as doc.citations) the reference indices it points to,
    plus the list of unresolved (citation, label) pairs."""
    d = resolve_detail(doc)
    return d.resolved, d.unresolved


def _loc(doc: Document, c: Citation) -> Location:
    p = doc.paragraph(c.paragraph_id)
    return Location(paragraph_id=p.id, start=c.start, end=c.end, text=p.text[c.start:c.end], page=p.page)


def check(doc: Document, citation_order: str = "any") -> list[Finding]:
    findings: list[Finding] = []
    if not doc.references:
        if doc.citations:
            findings.append(Finding(kind="bibliography_missing", severity=Severity.major,
                                    title="No bibliography found",
                                    message="In-text citations were found but no reference list could be detected."))
        return findings
    d = resolve_detail(doc)
    resolved, unresolved = d.resolved, d.unresolved
    refs = {r.index: r for r in doc.references}

    for pos, label, idx in d.near:
        c, r = doc.citations[pos], refs[idx]
        shown = f"{r.first_author or r.raw[:40]}{', ' + r.year if r.year else ''}"
        findings.append(Finding(
            kind="citation_mismatch", severity=Severity.minor, title=f"Citation {label} differs from its reference",
            message=f"The citation {label} most likely refers to {shown}, but the name or year differs. "
                    "Check the spelling and the year.",
            location=_loc(doc, c), reference_index=idx,
            evidence=[Evidence(source_id=f"ref:{idx}", label=shown, text=r.raw)],
        ))

    for c, label in unresolved:
        findings.append(Finding(
            kind="citation_unresolved", severity=Severity.major, title=f"Citation {label} has no reference",
            message=f"The in-text citation {label} does not match any entry in the reference list.",
            location=_loc(doc, c),
        ))

    cited = {i for targets in resolved for i in targets}
    for r in doc.references:
        if r.index not in cited:
            label = f"[{r.number}]" if r.number else f"{r.first_author or '?'} {r.year or ''}".strip()
            findings.append(Finding(
                kind="reference_uncited", severity=Severity.minor, title=f"Reference {label} is never cited",
                message=f"Reference {label} appears in the bibliography but is not cited in the text.",
                reference_index=r.index, evidence=[Evidence(source_id=f"ref:{r.index}", label=label, text=r.raw)],
            ))

    if citation_order == "sequential" and doc.citation_style == "numeric":
        highest = 0
        known = set(ref_by_number(doc))
        for c in doc.citations:
            for n in c.numbers:
                if n not in known:
                    continue  # already reported as unresolved
                if n > highest + 1:
                    findings.append(Finding(
                        kind="citation_out_of_order", severity=Severity.minor,
                        title=f"Reference [{n}] cited before [{highest + 1}]",
                        message=(f"References should be numbered in order of first citation, but [{n}] is first "
                                 f"cited here while [{highest + 1}]–[{n - 1}] have not been cited yet."),
                        location=_loc(doc, c),
                    ))
                highest = max(highest, n)

    # duplicates
    refs = doc.references
    for a in range(len(refs)):
        for b in range(a + 1, len(refs)):
            ra, rb = refs[a], refs[b]
            same_doi = ra.doi and rb.doi and ra.doi == rb.doi
            same_title = (ra.title and rb.title and len(ra.title) > 20
                          and fuzz.ratio(loose(ra.title), loose(rb.title)) >= 95 and ra.year == rb.year)
            if same_doi or same_title:
                la = f"[{ra.number}]" if ra.number else ra.first_author
                lb = f"[{rb.number}]" if rb.number else rb.first_author
                findings.append(Finding(
                    kind="duplicate_reference", severity=Severity.minor, title=f"Duplicate references {la} and {lb}",
                    message=f"References {la} and {lb} appear to be the same work"
                            f"{' (same DOI ' + ra.doi + ')' if same_doi else ' (same title and year)'}.",
                    reference_index=rb.index,
                    evidence=[Evidence(source_id=f"ref:{ra.index}", label=str(la), text=ra.raw),
                              Evidence(source_id=f"ref:{rb.index}", label=str(lb), text=rb.raw)],
                ))
    return findings
