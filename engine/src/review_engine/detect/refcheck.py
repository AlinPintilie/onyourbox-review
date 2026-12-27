"""Reference metadata checks against Crossref / Europe PMC (privacy level >= 1)."""

from __future__ import annotations

from rapidfuzz import fuzz

from ..fetch.http import Net
from ..fetch.scholarly import WorkInfo, crossref_search, crossref_work, doi_registered, europepmc_batch
from ..model import Document
from ..review.findings import Evidence, Finding, Severity
from .normalize import loose
from ..review.researcher import title_already_present


def _label(r) -> str:
    return f"[{r.number}]" if r.number else f"{r.first_author or '?'} {r.year or ''}".strip()


def lookup(doc: Document, net: Net, progress=None) -> tuple[dict[int, WorkInfo], list[Finding]]:
    infos: dict[int, WorkInfo] = {}
    evs: dict[int, list[Evidence]] = {}
    findings: list[Finding] = []
    for n, r in enumerate(doc.references, start=1):
        if progress:
            progress(f"Checking reference {n}/{len(doc.references)}")
        ev = [Evidence(source_id=f"ref:{r.index}", label=_label(r), text=r.raw)]
        doi = r.doi
        if not doi:
            item = crossref_search(net, r.raw)
            if item and r.title:
                cand_title = (item.get("title") or [""])[0]
                if fuzz.token_set_ratio(loose(r.title), loose(cand_title)) >= 92:
                    doi = (item.get("DOI") or "").lower() or None
                    if doi:
                        findings.append(Finding(
                            kind="reference_doi_available", severity=Severity.suggestion,
                            title=f"DOI found for reference {_label(r)}",
                            message=f"Reference {_label(r)} has no DOI; Crossref lists it as https://doi.org/{doi}.",
                            suggestion=f"Add the DOI {doi}.", reference_index=r.index, evidence=ev,
                            data={"doi": doi},
                        ))
        if not doi:
            continue
        infos[r.index] = crossref_work(net, doi)
        evs[r.index] = ev
    if infos:
        if progress:
            progress("Checking open-access copies and retractions")
        europepmc_batch(net, list(infos.values()))
    refs = {r.index: r for r in doc.references}
    for idx, info in infos.items():
        r, ev, doi = refs[idx], evs[idx], info.doi
        if not info.found and not info.pmcid and not doi_registered(net, doi):
            findings.append(Finding(
                kind="reference_doi_not_found", severity=Severity.major,
                title=f"DOI of reference {_label(r)} does not resolve",
                message=f"The DOI {doi} is not registered (checked with the DOI resolver). It may be mistyped.",
                reference_index=r.index, evidence=ev,
            ))
            continue
        if r.title and info.title:
            sim = fuzz.token_set_ratio(loose(r.title), loose(info.title))
            if sim < 70 and not title_already_present(r.raw, info.title):
                findings.append(Finding(
                    kind="reference_metadata_mismatch", severity=Severity.major,
                    title=f"DOI of reference {_label(r)} points to a different work",
                    message=f"The reference title does not match the DOI's registered title "
                            f"(“{info.title}”, similarity {sim:.0f}%).",
                    reference_index=r.index, evidence=ev, data={"registered_title": info.title, "similarity": sim},
                ))
        if r.year and info.year and abs(int(r.year) - info.year) > 1:
            findings.append(Finding(
                kind="reference_year_mismatch", severity=Severity.minor,
                title=f"Year of reference {_label(r)} differs from the registry",
                message=f"The reference gives {r.year}; the DOI is registered with {info.year}.",
                reference_index=r.index, evidence=ev,
            ))
        if info.retracted:
            notice = next((u for u in info.updates if u["type"] == "retraction"), None)
            findings.append(Finding(
                kind="retracted_reference", severity=Severity.critical,
                title=f"Reference {_label(r)} has been retracted",
                message="This work has been retracted" + (f" (notice {notice['doi']}, {notice['date']})" if notice and notice.get("doi") else "")
                        + ". Retracted work should not be cited as supporting evidence.",
                suggestion="Remove the citation or explicitly state that the work was retracted.",
                reference_index=r.index, evidence=ev, data={"updates": info.updates, "pub_types": info.pub_types},
            ))
        elif info.expression_of_concern:
            findings.append(Finding(
                kind="reference_expression_of_concern", severity=Severity.major,
                title=f"Expression of concern for reference {_label(r)}",
                message="The publisher has issued an expression of concern for this work.",
                reference_index=r.index, evidence=ev, data={"updates": info.updates},
            ))
    return infos, findings
