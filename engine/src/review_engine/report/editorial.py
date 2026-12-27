"""Reading links from the manuscript, never evidence for a copy editor's proposal."""

import re
from urllib.parse import quote

from ..detect.references import resolve_detail


def editorial_context(result):
    paragraphs = {f.location.paragraph_id for f in result.findings if f.kind == "editorial" and f.location}
    if not paragraphs:
        return {}
    doc = result.document
    resolution = resolve_detail(doc)
    uncertain = {pos for pos, *_ in resolution.ties + resolution.near}
    metadata = {r["index"]: r for r in result.references}
    refs = {r.index: r for r in doc.references}
    by_par = {}
    for pos, (citation, targets) in enumerate(zip(doc.citations, resolution.resolved)):
        pid = citation.paragraph_id
        if pid not in paragraphs or pos in uncertain or citation.ai_links:
            continue
        for index in targets:
            ref = refs[index]
            entry = metadata.get(index, {})
            title = entry.get("registered_title") or ref.title or ref.raw
            doi = ref.doi or entry.get("doi") or ""
            link = None
            if re.fullmatch(r"10\.\d{4,9}/\S+", doi):
                link = "https://doi.org/" + quote(doi, safe="/:;()")
            elif ref.pmid and ref.pmid.isdigit():
                link = f"https://pubmed.ncbi.nlm.nih.gov/{ref.pmid}/"
            label = f"[{ref.number}]" if ref.number else citation.raw
            by_par.setdefault(pid, {})[index] = {
                "label": label, "title": title if len(title) <= 165 else title[:162] + "…",
                "link": link, "sha": entry.get("source_sha"),
            }
    return {pid: list(entries.values()) for pid, entries in by_par.items()}
