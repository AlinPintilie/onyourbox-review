"""AI fallback for citations the rules could not link (L2, small model).

The rules link almost every citation (eval/citations.py). What is left are author-year citations with a
misspelt name or a wrong year that has several near candidates, and ties (two entries with the same first
author and year that the citation does not tell apart). For each, the model picks one of the candidates the
rules found (never an entry outside that list) or none; the answer is stored in ``Citation.ai_links`` and the
citation checks then report the link as a mismatch the author should correct.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

from ..detect.references import resolve_detail
from ..model import Document
from . import prompts
from .client import LLMClient

SCHEMA = {"type": "object", "properties": {"choice": {"type": "integer"}}, "required": ["choice"]}


def _sentence(doc: Document, pid: str, start: int, end: int) -> str:
    text = doc.paragraph(pid).text
    a = max(text.rfind(". ", 0, start) + 2, start - 300, 0)
    m = re.search(r"[.!?](?:\s|$)", text[end:])
    b = min(end + (m.end() if m else 300), end + 300)
    return text[a:b].strip()


def link_unresolved(doc: Document, client: LLMClient, lang: str = "en") -> dict:
    """Ask the model about each open citation key; returns counts for the audit."""
    d = resolve_detail(doc)
    refs = {r.index: r for r in doc.references}
    jobs = [(pos, label, [k.index for k in cands]) for pos, label, cands in d.open]
    jobs += [(pos, label, hits) for pos, label, hits in d.ties]
    if not jobs:
        return {"asked": 0, "linked": 0}
    pr = prompts.load("citation_link", lang)

    def ask(job):
        pos, label, idx = job
        c = doc.citations[pos]
        system, user = pr.render(citation=f"{c.raw} (the key in question: {label})",
                                 sentence=_sentence(doc, c.paragraph_id, c.start, c.end),
                                 candidates=[re.sub(r"\s+", " ", refs[i].raw)[:350] for i in idx])
        try:
            r = client.chat_json("citation_link", pr.version, system, user, SCHEMA, max_tokens=64)
            n = int(r.get("choice") or 0)
        except Exception:  # noqa: BLE001 - one bad answer leaves the citation as the rules had it
            return None
        return idx[n - 1] if 1 <= n <= len(idx) else None

    with ThreadPoolExecutor(max(1, client.cfg.parallel)) as ex:
        answers = list(ex.map(ask, jobs))
    linked = 0
    for (pos, label, _), ans in zip(jobs, answers):
        if ans is not None:
            doc.citations[pos].ai_links[label] = ans
            linked += 1
    return {"asked": len(jobs), "linked": linked}
