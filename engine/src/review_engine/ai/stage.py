"""AI layers (L2-L4) on top of the deterministic findings.

L2  triage of similarity findings (never changes the measured overlap, may lower severity)
L3  claim <-> cited source support (incl. numbers), uncited claims, paraphrase / translation detection
L4  editorial review per paragraph, reviewer comments per section, final reviewer report

Every AI finding is anchored to text that was verified to exist (see verify.py); unanchored output is
dropped and counted. Calls run in parallel but results are collected in input order (deterministic).
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from ..config import Profile
from ..detect.similarity import Match
from ..ingest.language import passage_language
from ..library.store import SourceLibrary
from ..model import Document, ParagraphKind
from ..review.findings import SEVERITY_ORDER, Evidence, Finding, Location, Severity
from . import prompts, sentences
from .client import LLMClient
from .index import SourceIndex
from .verify import locate

SIM_KINDS = {"similarity_cited", "similarity_uncited", "similarity_unreferenced", "self_similarity"}
CITE_MARK = re.compile(r"\s?\[[\d,\s–\-]+\]|[¹²³⁰-⁹]+")
NO_UNCITED = re.compile(r"(?i)abstract|rezumat|conclusions?|concluzii|summary|discussion")

TIERS = {
    "small": {"passages": 3, "max_issues": 4, "critique": False, "report": False, "paraphrase_max": 15},
    "medium": {"passages": 4, "max_issues": 6, "critique": True, "report": True, "paraphrase_max": 30},
    "large": {"passages": 6, "max_issues": 8, "critique": True, "report": True, "paraphrase_max": 50},
}
PARAPHRASE_MIN_COSINE = 0.80  # sentence vs best source chunk (bge-m3); calibrated on the eval paper
PARAPHRASE_SENTENCE_COSINE = 0.82  # sentence vs single source sentence
PARAPHRASE_PREFILTER = 0.70
TRANSLATION_PREFILTER = 0.65
EDITS_PER_PARAGRAPH = 3
_EDIT_PRIORITY = ["spelling", "grammar", "punctuation", "terminology", "clarity", "word_choice", "concision", "tone"]
PARAPHRASE_CITED_MIN_COSINE = 0.88  # a cited source: report only very close paraphrase  # chunks this close get the sentence-level comparison
OFF_TOPIC_COSINE = 0.55  # best passage of the cited source this far from the claim: different subject
MIN_SOURCE_WORDS = 1200
MAX_SOURCES_PER_CLAIM = 4
DIGIT = re.compile(r"\d")
NAMED_SOURCE = re.compile(r"\b[A-Z][\w'’\-]+(?:\s(?:and|&)\s[A-Z][\w'’\-]+)?\set al\.?")  # shorter "full texts" are abstracts or supplements: not used to judge claims


@dataclass
class AIContext:
    doc: Document
    lang: str
    profile: Profile
    lib: SourceLibrary
    source_shas: list[str]  # comparison sources of this run
    ref_src: dict[int, str]  # reference index -> source sha
    resolved: list[list[int]]  # reference indices per citation
    matches: list[Match]
    skip: set[str]  # paragraph ids excluded from checks (boilerplate sections)
    src_label: Callable[[str], str]
    quoted: list[tuple[str, int, int]] = field(default_factory=list)


def obj(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or list(props), "additionalProperties": False}


STR = {"type": "string"}


def enum(*v):
    return {"type": "string", "enum": list(v)}


def _closest_passages(queries, embeddings, chunks, client, query_languages=None, source_languages=None):
    """Refine candidate chunks with single sentences, allowing for cross-language dilution."""
    languages = source_languages or {}
    leads = {}
    if query_languages:
        for i, chunk in enumerate(chunks):
            if chunk.i < 5:
                leads.setdefault(chunk.sha, []).append(i)

    best = np.empty(len(queries), dtype=int)
    scores = np.empty(len(queries), dtype=float)
    batch = max(1, min(64, 1_000_000 // len(chunks)))
    for start in range(0, len(queries), batch):
        sims = queries[start:start + batch] @ embeddings.T
        top = np.argsort(-sims, axis=1, kind="stable")[:, :6]
        selected = []
        for i, row in enumerate(top):
            lang = query_languages[start + i] if query_languages else None
            candidates = {}
            for rank, k in enumerate(row):
                sha = chunks[k].sha if languages else None
                cross = bool(lang and languages.get(sha) and languages[sha] != lang)
                if cross and sims[i, k] >= TRANSLATION_PREFILTER:
                    candidates[int(k)] = True
                    # A translated abstract sentence may retrieve a results section first.
                    if rank == 0:
                        candidates.update(dict.fromkeys(leads.get(sha, []), True))
                elif rank < 2 and sims[i, k] >= PARAPHRASE_PREFILTER:
                    candidates[int(k)] = False
            selected.append(candidates)
        texts, ranges = [], {}
        for k in sorted({k for row in selected for k in row}):
            text = chunks[k].text
            first = len(texts)
            texts.extend(text[a:b] for a, b in sentences.split(text) if len(text[a:b].split()) >= 6)
            ranges[k] = slice(first, len(texts))
        # Overlapping windows often contain the same sentence.
        unique = dict.fromkeys(texts)
        vectors = None
        if texts:
            encoded = dict(zip(unique, client.embed(list(unique))))
            vectors = np.stack([encoded[t] for t in texts])
        for i, row in enumerate(selected):
            j = start + i
            best[j], scores[j] = top[i, 0], sims[i, top[i, 0]]
            for k in row:
                if vectors is None or ranges[k].start == ranges[k].stop:
                    continue
                score = float(np.max(vectors[ranges[k]] @ queries[j]))
                # Keep the original same-language calibration. A translation must also
                # pass the unchanged 0.80 candidate threshold and the model review.
                adjusted = score if row[k] else score - (PARAPHRASE_SENTENCE_COSINE - PARAPHRASE_MIN_COSINE)
                if adjusted >= PARAPHRASE_MIN_COSINE and adjusted > scores[j]:
                    best[j], scores[j] = k, adjusted
    return best, scores


class AIStage:
    def __init__(self, ctx: AIContext, client: LLMClient, say: Callable[[str], None]):
        self.ctx, self.client, self._say = ctx, client, say
        self._label = ""
        self.tier = TIERS[client.cfg.tier]
        self.stats: dict[str, dict] = {}
        self.findings: list[Finding] = []
        self.report: dict | None = None
        self.errors: list[str] = []
        self._seen: set[tuple] = set()
        self.claim_rows: list[dict] = []  # every checked claim and its verdict (citation-integrity table)
        doc = ctx.doc
        # sentences + citations per paragraph
        self.sents: dict[str, list[tuple[int, int]]] = {}
        self.cites: dict[str, list[tuple[int, int, list[int]]]] = {}
        for c, t in zip(doc.citations, ctx.resolved):
            self.cites.setdefault(c.paragraph_id, []).append((c.start, c.end, t))
        for p in self.paragraphs():
            self.sents[p.id] = sentences.split(p.text)
        self.cited_in_par = {pid: {ri for _, _, t in cs for ri in t} for pid, cs in self.cites.items()}
        self.sha_ref = {sha: ri for ri, sha in ctx.ref_src.items()}
        self._index: SourceIndex | None = None
        self._src_nums: dict[str, set[str]] = {}
        self._chunk_nums: list[set[str]] | None = None
        # sources too short to be the full article cannot show that a claim is missing from it
        # library reads happen here, on the calling thread (its SQLite connection is not shared with workers)
        self._titles = {sha: ((ctx.lib.get(sha).title or "") if ctx.lib is not None and ctx.lib.get(sha) else "")
                        for sha in set(ctx.source_shas) | set(ctx.ref_src.values())}
        self.usable = {ri: sha for ri, sha in ctx.ref_src.items()
                       if ctx.lib is None or (ctx.lib.get(sha) and ctx.lib.get(sha).n_words >= MIN_SOURCE_WORDS)}

    # ---- helpers ------------------------------------------------------------------------------------
    def paragraphs(self, kinds=(ParagraphKind.body,)):
        return [p for p in self.ctx.doc.paragraphs if p.kind in kinds and p.id not in self.ctx.skip and p.text.strip()]

    def prompt(self, task: str, **kw) -> tuple[str, str, str]:
        pr = prompts.load(task, self.ctx.lang)
        system, user = pr.render(lang=self.ctx.lang, profile=self.ctx.profile.title,
                                 focus=" ".join(self.ctx.profile.reviewer_focus.split()), **kw)
        return system, user, pr.version

    def call(self, task: str, schema: dict, max_tokens: int = 1024, **kw) -> dict | None:
        system, user, version = self.prompt(task, **kw)
        try:
            r = self.client.chat_json(task, version, system, user, schema, max_tokens=max_tokens)
        except Exception as e:  # noqa: BLE001 - one bad call must never stop the review
            self.errors.append(f"{task}: {type(e).__name__}: {str(e)[:200]}")
            return None
        return conform(r, schema)

    def say(self, msg: str):
        self._label = msg
        self._say(msg)

    def pmap(self, fn, items: list) -> list:
        """Parallel map in input order. Reports "label (k/n)" about every 10%; the progress callback may
        raise to cancel, in which case queued items are dropped."""
        if not items:
            return []

        def safe(x):
            try:
                return fn(x)
            except Exception as e:  # noqa: BLE001
                self.errors.append(f"{getattr(fn, '__name__', 'task')}: {type(e).__name__}: {str(e)[:200]}")
                return None

        n, step = len(items), max(1, len(items) // 10)
        ex = ThreadPoolExecutor(max_workers=max(1, self.client.cfg.parallel))
        try:
            futs = [ex.submit(safe, x) for x in items]
            out = []
            for k, f in enumerate(futs, 1):
                out.append(f.result())
                if n >= 8 and k < n and k % step == 0 and self._label:
                    self._say(f"{self._label} ({k}/{n})")
            return out
        finally:
            ex.shutdown(wait=True, cancel_futures=True)

    def stat(self, task: str, **inc):
        d = self.stats.setdefault(task, {})
        for k, v in inc.items():
            d[k] = d.get(k, 0) + v

    def index(self) -> SourceIndex:
        if self._index is None:
            self._index = SourceIndex(self.ctx.lib, self.ctx.source_shas, self.client)
        return self._index

    def title(self, sha: str) -> str:
        return self._titles.get(sha, "")

    def _numbers_index(self) -> list[set[str]]:
        if self._chunk_nums is None:
            self._chunk_nums = [numbers(c.text) for c in self.index().chunks]
        return self._chunk_nums

    def source_numbers(self, sha: str) -> set[str]:
        """Every number in the source body (all chunks), normalised: lets us check the whole text, not only
        the few passages the model saw."""
        if sha not in self._src_nums:
            cn = self._numbers_index()
            self._src_nums[sha] = set().union(*(cn[k] for k, c in enumerate(self.index().chunks) if c.sha == sha))
        return self._src_nums[sha]

    def number_chunks(self, nums: set[str], shas: list[str], k: int = 2) -> list[tuple[int, object]]:
        """(global index, chunk) of the chunks of ``shas`` that contain the most of the claim's numbers."""
        if not nums:
            return []
        cn, chunks = self._numbers_index(), self.index().chunks
        scored = [(len(nums & cn[j]), -j, j) for j, c in enumerate(chunks) if c.sha in shas and nums & cn[j]]
        scored.sort(reverse=True)
        return [(j, chunks[j]) for _, _, j in scored[:k]]

    def sentence_has_cite(self, pid: str, a: int, b: int) -> bool:
        return any(a <= cs < b for cs, _, _ in self.cites.get(pid, []))

    def add(self, f: Finding) -> bool:
        key = (f.kind, f.location.paragraph_id, f.location.start, f.location.end) if f.location else (f.kind, id(f))
        if key in self._seen:
            return False
        self._seen.add(key)
        self.findings.append(f)
        return True

    # ---- L2: similarity triage ---------------------------------------------------------------------
    def triage(self, findings: list[Finding]):
        todo = [f for f in findings if f.kind in SIM_KINDS and f.location and f.evidence]
        if not todo:
            return
        self.say(f"AI: assessing {len(todo)} similarity findings")
        status = {
            "similarity_cited": "the source IS cited in this paragraph, but the passage is not in quotation marks",
            "similarity_uncited": "the source is in the bibliography but NOT cited in this paragraph",
            "similarity_unreferenced": "the source is NOT in the bibliography",
            "self_similarity": "the source is an earlier work by the same author",
        }
        schema = obj({"verdict": enum("needs_quotation", "missing_citation", "standard_wording", "acceptable", "uncertain"),
                      "explanation": {"type": "string", "maxLength": 300}})

        def one(f: Finding):
            p = self.ctx.doc.paragraph(f.location.paragraph_id)
            s, e = f.location.start, f.location.end
            context = p.text[:s] + ">>>" + p.text[s:e] + "<<<" + p.text[e:]
            return self.call("similarity_triage", schema, 300, status=status[f.kind], words=f.data.get("words"),
                             cls=f.data.get("class"), context=context[:4000], source_label=f.evidence[0].label,
                             source_text=f.evidence[0].text[:2000])

        for f, r in zip(todo, self.pmap(one, todo)):
            if not r or r.get("verdict") not in schema["properties"]["verdict"]["enum"]:
                self.stat("similarity_triage", failed=1)
                continue
            self.stat("similarity_triage", **{r["verdict"]: 1})
            f.ai = {"task": "similarity_triage", "verdict": r["verdict"], "explanation": r.get("explanation", ""),
                    "confidence": _conf(r.get("confidence"))}
            if r["verdict"] in ("standard_wording", "acceptable") and SEVERITY_ORDER[f.severity] < SEVERITY_ORDER[Severity.info]:
                f.ai["severity_before"] = f.severity.value
                f.severity = Severity.info

    # ---- L3: claim support -------------------------------------------------------------------------
    def claims(self):
        """Cited sentences whose cited references have a source text in the library."""
        out = []
        for p in self.paragraphs():
            sp = self.sents[p.id]
            for k, (a, b) in enumerate(sp):
                refs = sorted({ri for cs, _, t in self.cites.get(p.id, []) if a <= cs < b for ri in t})
                if not refs:
                    continue
                with_src, seen = [], set()
                for ri in refs:  # one entry per distinct source, at most MAX_SOURCES_PER_CLAIM
                    if ri in self.usable and self.usable[ri] not in seen and len(with_src) < MAX_SOURCES_PER_CLAIM:
                        seen.add(self.usable[ri])
                        with_src.append(ri)
                if not with_src:
                    self.stat("claim_support", **({"incomplete_source": 1} if any(ri in self.ctx.ref_src for ri in refs)
                                                  else {"no_source": 1}))
                    continue
                if any(pid == p.id and qs <= a and b <= qe for pid, qs, qe in self.ctx.quoted):
                    continue
                prev = p.text[sp[k - 1][0]:sp[k - 1][1]] if k > 0 else ""
                out.append((p, a, b, refs, with_src, prev))
        return out

    def claim_support(self):
        claims = self.claims()
        if not claims:
            return
        ix = self.index()
        self.say(f"AI: checking {len(claims)} cited statements against their sources")
        queries = [CITE_MARK.sub("", p.text[a:b]) for p, a, b, *_ in claims]
        # numbers worth looking up: skip lone small integers (counts like "two studies" written as digits)
        claim_nums = [{n for n in numbers(q) if "." in n or len(n) >= 2} for q in queries]
        for *_, with_src_, _ in claims:  # build the number sets here, before the worker threads start
            for ri in with_src_:
                self.source_numbers(self.ctx.ref_src[ri])
        qv = self.client.embed(queries) if self.client.cfg.embed_model else [None] * len(claims)
        if self.client.cfg.embed_model:
            ix.embeddings()
        k_per = self.tier["passages"]
        # field order matters for small models: quote the evidence and judge the topic before the verdict
        schema = obj({
            "evidence_quote": {"type": "string", "maxLength": 400}, "same_topic": {"type": "boolean"},
            "verdict": enum("supported", "partially_supported", "not_supported", "contradicted", "not_found", "author_appraisal"),
            "numbers": enum("consistent", "mismatch", "not_applicable"), "number_issue": {"type": "string", "maxLength": 200},
            "explanation": {"type": "string", "maxLength": 300},
            "proposed_wording": {"type": "string", "maxLength": 1000},
        })

        def one(i: int):
            p, a, b, refs, with_src, prev = claims[i]
            shas = [self.ctx.ref_src[ri] for ri in with_src]
            per = max(2, k_per if len(shas) == 1 else k_per * 2 // len(shas))
            passages = []
            for sha in shas:
                for h in ix.search(queries[i], [sha], k=per, qvec=qv[i], lang=self.ctx.lang):
                    passages.append({"id": f"P{len(passages) + 1}", "label": self.ctx.src_label(sha),
                                     "title": self.title(sha),
                                     "page": h.chunk.page, "text": h.chunk.text, "chunk": h.chunk, "cos": h.cosine})
            # passages that contain the claim's own numbers (tables, results) even if they rank low semantically
            have = {(x["chunk"].sha, x["chunk"].i) for x in passages}
            for j, c in self.number_chunks(claim_nums[i], shas):
                if (c.sha, c.i) not in have:
                    passages.append({"id": f"P{len(passages) + 1}", "label": self.ctx.src_label(c.sha),
                                     "title": self.title(c.sha), "page": c.page, "text": c.text, "chunk": c,
                                     "cos": float(qv[i] @ ix.embeddings()[j]) if qv[i] is not None else 0.0})
            r = self.call("claim_support", schema, 900, claim=p.text[a:b], context=prev,
                          passages=[{k: v for k, v in x.items() if k not in ("chunk", "cos")} for x in passages])
            return r, passages

        results = self.pmap(one, list(range(len(claims))))
        for (p, a, b, refs, with_src, prev), qvec, res, cnums in zip(claims, qv, results, claim_nums):
            r, passages = res if res else (None, [])
            if not r or r.get("verdict") not in schema["properties"]["verdict"]["enum"]:
                self.stat("claim_support", failed=1)
                continue
            v = r["verdict"]
            self.stat("claim_support", **{v: 1})
            ev_pass, quote_span = _find_quote(r.get("evidence_quote", ""), "", passages)
            # whole-text checks: numbers of the claim that appear nowhere in the cited sources
            src_nums = set().union(*(self.source_numbers(self.ctx.ref_src[ri]) for ri in with_src))
            absent = cnums - src_nums
            numbers_found = bool(cnums) and not absent
            appraisal = v == "author_appraisal" or bool(APPRAISAL.search(CITE_MARK.sub("", p.text[a:b])))
            self.claim_rows.append({
                "paragraph_id": p.id, "start": a, "end": b, "text": p.text[a:b], "page": p.page,
                "refs": [self.ctx.src_label(self.ctx.ref_src[ri]) if ri in self.ctx.ref_src else f"#{ri}" for ri in refs],
                "checked": len(with_src), "verdict": v, "numbers": r.get("numbers"), "same_topic": r.get("same_topic"),
                "max_cosine": round(max((x["cos"] for x in passages), default=0.0), 3),
                "evidence_verified": bool(quote_span), "explanation": r.get("explanation", ""),
                "evidence": (ev_pass["chunk"].text[quote_span[0]:quote_span[1]] if quote_span else ""),
            })
            if r.get("evidence_quote") and not quote_span:
                self.stat("claim_support", unverified_quote=1)
            loc = Location(paragraph_id=p.id, start=a, end=b, text=p.text[a:b], page=p.page)
            labels = ", ".join(self.ctx.src_label(self.ctx.ref_src[ri]) for ri in with_src)
            evidence = []
            if ev_pass and quote_span:
                c = ev_pass["chunk"]
                evidence.append(Evidence(source_id=c.sha, label=ev_pass["label"], page=c.page,
                                         text=c.text[quote_span[0]:quote_span[1]]))
            elif passages:
                best = max(passages, key=lambda x: x["cos"])
                evidence.append(Evidence(source_id=best["chunk"].sha, label=best["label"] + " (closest passage)",
                                         page=best["chunk"].page, text=best["text"]))
            checked_shas = {self.ctx.ref_src[ri] for ri in with_src}
            missing = [ri for ri in refs if ri not in with_src and self.ctx.ref_src.get(ri) not in checked_shas]
            bh = ix.best(qvec, list(checked_shas)) if qvec is not None else None
            max_cos = bh.cosine if bh else max((x["cos"] for x in passages), default=0.0)
            caveat = (f" Only {len(with_src)} of the {len(refs)} cited references could be checked (no source text for the others)."
                      if missing else "")
            ai = {"task": "claim_support", "verdict": v, "same_topic": r.get("same_topic"), "explanation": r.get("explanation", ""),
                  "evidence_verified": bool(quote_span), "passages": len(passages), "max_cosine": round(max_cos, 3)}
            expl = r.get("explanation", "").strip()
            if (quote_span and len(refs) == 1 and not missing and r.get("same_topic") is True
                    and not appraisal and (v in ("contradicted", "partially_supported") or r.get("numbers") == "mismatch")):
                proposal = claim_proposal(loc.text, r.get("proposed_wording"), evidence[0].text)
                if proposal:
                    ai["proposal"] = proposal
            if v == "author_appraisal":
                pass  # the author evaluates the cited work (limitations, what it did not show): not a support question
            elif v in ("not_supported", "not_found", "contradicted") and not missing:
                closer = self._closer_source(qvec, with_src) if qvec is not None else None
                sugg = "Check that the statement matches what the cited source says, or cite the right source."
                if closer:
                    sugg += f" A passage in {closer[0]} looks closer (page {closer[1]}): “{closer[2][:220]}…”"
                if v == "contradicted":
                    sev = Severity.major if quote_span else Severity.minor
                    kind, title = "claim_contradicted", "The cited source appears to contradict this statement"
                    conf = 0.75 if quote_span else 0.5
                elif v == "not_supported":
                    sev, kind, title, conf = Severity.minor, "claim_not_supported", "The cited source does not seem to support this statement", 0.6
                else:
                    sev, kind, title, conf = Severity.minor, "claim_not_found_in_source", "This statement was not found in the cited source", 0.5
                    if max_cos and max_cos < OFF_TOPIC_COSINE:
                        sev, title, conf = Severity.major, "The cited source is about a different topic (likely wrong citation)", 0.7
                if r.get("same_topic") is False and max_cos < OFF_TOPIC_COSINE + 0.1:
                    sev, title, conf = Severity.major, "The cited source is about a different topic (likely wrong citation)", 0.7
                if v == "contradicted" and r.get("same_topic") is not True:
                    sev = Severity.minor
                if numbers_found or appraisal:
                    # the model saw only a few passages: its numbers are in the full text, or the sentence is the
                    # author's own appraisal of the study. Keep it as a hint, not as an error.
                    sev, conf = Severity.suggestion, 0.35
                    title = ("Check: " + title[0].lower() + title[1:]) if not title.startswith("Check") else title
                    expl += (" The numbers in this statement do appear in the cited source." if numbers_found
                             else " The sentence evaluates the cited work; check that the assessment is fair.")
                self.add(Finding(layer="L3", kind=kind, origin="ai", severity=sev, confidence=conf, title=title,
                                 message=f"{expl} (Checked against {labels}: {len(passages)} most relevant passages.)",
                                 suggestion=sugg, location=loc, evidence=evidence, reference_index=with_src[0],
                                 ai=ai, data={"verdict": v, "refs": refs}))
            elif (v == "partially_supported" and not missing and r.get("same_topic") is False
                  and max_cos < OFF_TOPIC_COSINE + 0.1):
                # the model hedged, but says the source is about something else: a likely wrong citation
                self.add(Finding(layer="L3", kind="claim_not_found_in_source", origin="ai", severity=Severity.major,
                                 confidence=0.65, title="The cited source is about a different topic (likely wrong citation)",
                                 message=f"{expl} (Checked against {labels}: {len(passages)} most relevant passages.)",
                                 suggestion="Check that this is the right reference for the statement.",
                                 location=loc, evidence=evidence, reference_index=with_src[0], ai=ai,
                                 data={"verdict": v, "refs": refs, "same_topic": False}))
            elif v == "partially_supported" and not missing and (quote_span or self.client.cfg.tier != "small"):
                self.add(Finding(layer="L3", kind="claim_overstated", origin="ai", severity=Severity.suggestion,
                                 confidence=0.6 if quote_span else 0.45,
                                 title="Statement goes further than the cited source",
                                 message=f"{expl} (Checked against {labels}.)",
                                 suggestion="Qualify the statement so it matches the evidence (population, strength, certainty).",
                                 location=loc, evidence=evidence, reference_index=with_src[0], ai=ai,
                                 data={"verdict": v, "refs": refs}))
            ev_text = evidence[0].text if evidence else ""
            issue = r.get("number_issue", "").strip()
            if r.get("numbers") == "mismatch" and issue and (numbers_found or NOT_MENTIONED.search(issue)):
                # every number of the claim is in the cited text, or the model only says it did not see it
                self.stat("claim_support", number_mismatch_dropped=1)
            elif (r.get("numbers") == "mismatch" and issue and v not in ("not_found", "author_appraisal")
                    and DIGIT.search(CITE_MARK.sub("", p.text[a:b]))):
                strong = bool(quote_span) and not missing and bool(DIGIT.search(ev_text)) and bool(absent)
                self.add(Finding(layer="L3", kind="claim_number_mismatch", origin="ai",
                                 severity=Severity.major if strong else Severity.minor,
                                 confidence=0.8 if strong else 0.5,
                                 title="A number differs from the cited source",
                                 message=f"{issue} (Source: {labels}.){caveat}"
                                 + (f" Not found anywhere in the cited text: {', '.join(sorted(absent, key=len)[:6])}." if absent else ""),
                                 suggestion="Check the value against the source and correct it.",
                                 location=loc, evidence=evidence, reference_index=with_src[0], ai=ai,
                                 data={"refs": refs}))

    def _closer_source(self, qvec, cited: list[int]):
        ix = self.index()
        others = [sha for ri, sha in self.ctx.ref_src.items() if ri not in cited]
        if not others or not self.client.cfg.embed_model:
            return None
        cited_shas = {self.ctx.ref_src[ri] for ri in cited if ri in self.ctx.ref_src}
        h = ix.best(qvec, [s for s in dict.fromkeys(others) if s not in cited_shas])
        own = ix.best(qvec, list(cited_shas))
        if h and h.cosine >= 0.75 and (own is None or h.cosine > own.cosine + 0.05):
            c = h.chunk
            return self.ctx.src_label(c.sha), c.page, c.text
        return None

    # ---- L3: uncited claims ------------------------------------------------------------------------
    def covered(self, p, k: int) -> bool:
        """A sentence counts as cited when it, or a later sentence of the same paragraph, carries a citation
        (authors often cite once at the end of a paragraph), or when it names the authors ("Smith et al.")."""
        sp = self.sents[p.id]
        a, b = sp[k]
        if NAMED_SOURCE.search(p.text[a:b]):
            return True
        return any(self.sentence_has_cite(p.id, x, y) for x, y in sp[k:])

    def _has_uncited_sentence(self, p) -> bool:
        sp = self.sents[p.id]
        return any(len(p.text[a:b].split()) >= 3 and not self.covered(p, k) for k, (a, b) in enumerate(sp))

    def uncited_claims(self):
        pars = [p for p in self.paragraphs() if not NO_UNCITED.search(p.section or "") and len(p.text.split()) >= 25
                and self._has_uncited_sentence(p)]
        if not pars:
            return
        self.say(f"AI: looking for uncited claims in {len(pars)} paragraphs")
        schema = obj({"claims": {"type": "array", "maxItems": 3, "items": obj({
            "sentence": {"type": "string", "maxLength": 600}, "reason": {"type": "string", "maxLength": 160}})}})
        res = self.pmap(lambda p: self.call("uncited_claims", schema, 700, section=p.section or "-", paragraph=p.text), pars)
        for p, r in zip(pars, res):
            if r is None:
                self.stat("uncited_claims", failed=1)
                continue
            sp = self.sents[p.id]
            for c in r.get("claims", [])[:5]:
                hit = locate(c.get("sentence", ""), p.text, min_score=95)
                if not hit:
                    self.stat("uncited_claims", unverified=1)
                    continue
                k = next((i for i, (a, b) in enumerate(sp) if a <= hit[0] < b), None)
                if k is None:
                    continue
                a, b = sp[k]
                if self.covered(p, k):
                    self.stat("uncited_claims", dropped_cited=1)
                    continue
                self.stat("uncited_claims", reported=1) if self.add(Finding(layer="L3", kind="claim_needs_citation", origin="ai", severity=Severity.minor,
                                 confidence=0.6, title="Factual statement without a citation",
                                 message=c.get("reason", "").strip() or "This statement needs a source.",
                                 suggestion="Add a citation for this statement, or present it as your own conclusion.",
                                 location=Location(paragraph_id=p.id, start=a, end=b, text=p.text[a:b], page=p.page),
                                 ai={"task": "uncited_claims", "reason": c.get("reason", "")})) else None

    # ---- L3: paraphrase / translation ----------------------------------------------------------------
    def paraphrase(self):
        if not self.client.cfg.embed_model or not self.ctx.source_shas:
            return
        ix = self.index()
        matched = {}
        for m in self.ctx.matches:
            matched.setdefault(m.paragraph_id, []).append((m.p_start, m.p_end))
        for pid, start, end in self.ctx.quoted:
            matched.setdefault(pid, []).append((start, end))
        for pid, spans in matched.items():
            merged = []
            for start, end in sorted(spans):
                if merged and start <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], end))
                else:
                    merged.append((start, end))
            matched[pid] = merged
        cands = []  # (pid, a, b)
        for p in self.paragraphs():
            for a, b in self.sents[p.id]:
                if len(p.text[a:b].split()) < 10:
                    continue
                cov = sum(max(0, min(b, me) - max(a, ms)) for ms, me in matched.get(p.id, []))
                if cov > 0.5 * (b - a):
                    continue  # copied wording, boilerplate or quoted text
                cands.append((p, a, b))
        if not cands:
            return
        self.say(f"AI: searching {len(cands)} sentences for paraphrased or translated source text")
        if not ix.chunks:
            return
        sv = self.client.embed([CITE_MARK.sub("", p.text[a:b]) for p, a, b in cands])
        E = ix.embeddings()
        # Bound working memory for large archives. Refine a sentence only against its own
        # nearest chunks, never against chunks nominated solely by other sentences.
        langs = [passage_language(p.text[a:b], self.ctx.lang) for p, a, b in cands]
        best, bscore = _closest_passages(sv, E, ix.chunks, self.client, langs, ix.lang)
        # merge consecutive sentences of a paragraph that hit the same source
        groups: list[dict] = []
        for i in np.argsort(-bscore, kind="stable"):
            if bscore[i] < PARAPHRASE_MIN_COSINE:
                break
            p, a, b = cands[i]
            ch = ix.chunks[best[i]]
            g = next((g for g in groups if g["p"].id == p.id and g["sha"] == ch.sha
                      and (abs(a - g["b"]) <= 2 or abs(g["a"] - b) <= 2)), None)
            if g:
                g["a"], g["b"] = min(g["a"], a), max(g["b"], b)
                if ch.i not in [c.i for c in g["chunks"]]:
                    g["chunks"].append(ch)
                continue
            groups.append({"p": p, "a": a, "b": b, "sha": ch.sha, "chunks": [ch], "cos": float(bscore[i])})
        groups = groups[: self.tier["paraphrase_max"]]
        self.stat("paraphrase", candidates=len(groups))
        if not groups:
            return
        schema = obj({"verdict": enum("close_paraphrase", "translation", "common_knowledge", "independent"),
                      "explanation": {"type": "string", "maxLength": 300}})

        def one(g):
            src = " … ".join(c.text for c in g["chunks"])
            paper = g["p"].text[g["a"]:g["b"]]
            g["src_lang"] = passage_language(src, ix.lang.get(g["sha"], ""))
            g["paper_lang"] = passage_language(paper, self.ctx.lang)
            return self.call("paraphrase", schema, 300, paper=paper, source=src, source_label=self.ctx.src_label(g["sha"]),
                             paper_lang=prompts.LANGUAGE_NAMES.get(g["paper_lang"], "unknown"),
                             source_lang=prompts.LANGUAGE_NAMES.get(g["src_lang"], "unknown"))

        for g in groups:
            g["chunks"] = sorted(g["chunks"], key=lambda c: c.i)[:2]  # same order in prompt and evidence
        for g, r in zip(groups, self.pmap(one, groups)):
            if not r or r.get("verdict") not in ("close_paraphrase", "translation", "common_knowledge", "independent"):
                self.stat("paraphrase", failed=1)
                continue
            v = r["verdict"]
            if v in ("independent", "common_knowledge"):
                self.stat("paraphrase", **{v: 1})
                continue
            p, a, b = g["p"], g["a"], g["b"]
            src_lang, par_lang = g["src_lang"], g["paper_lang"]
            if v == "translation" and not (src_lang and par_lang and src_lang != par_lang):
                v = "close_paraphrase"  # a translation needs two different, detected languages
            self.stat("paraphrase", **{v: 1})
            ref = self.sha_ref.get(g["sha"])
            cited = ref is not None and ref in self.cited_in_par.get(p.id, set())
            label = self.ctx.src_label(g["sha"])
            if cited and g["cos"] < PARAPHRASE_CITED_MIN_COSINE:
                # restating a cited study's design and results is normal in a review: only very close wording counts
                self.stat("paraphrase", cited_below_threshold=1)
                continue
            # other citations in the sentence / paragraph: the passage may report the same study from its
            # primary source (the match is then a secondary report of it)
            sent_cited = self.sentence_has_cite(p.id, a, b)
            par_cites = sorted(self.cited_in_par.get(p.id, set()))
            if v == "translation":
                kind = "translation_cited" if cited else "translation_uncited"
                sev = Severity.minor if cited else (Severity.minor if sent_cited else Severity.major)
                title = "Possible translation of a cited passage" if cited else "Possible translation without a matching citation"
                sugg = ("Rewrite the passage in your own words, or quote it as a translation with the citation."
                        if cited else "Check both passages. If this is a translation, cite the source and identify the translated wording.")
            else:
                kind = "paraphrase_cited" if cited else "paraphrase_uncited"
                sev = (Severity.suggestion if cited or sent_cited else Severity.minor if par_cites else Severity.major)
                title = ("Close paraphrase of a cited source" if cited
                         else "Close paraphrase of a source not cited in this paragraph" if par_cites
                         else "Close paraphrase of a source without citation")
                sugg = ("Rewrite more independently (summarise and synthesise instead of following the source sentence by sentence)."
                        if cited else "Cite the source here and rewrite the passage in your own words.")
            self.add(Finding(
                layer="L3", kind=kind, origin="ai", severity=sev, confidence=round(min(0.95, g["cos"]), 2), title=title,
                message=f"{r.get('explanation', '').strip()} (Semantic similarity {g['cos']:.2f} with {label}.)"
                        + (" The paragraph cites other references; if one of them reports the same study, cite it "
                           "here or check that this is not a secondary report of it." if not cited and par_cites else ""),
                suggestion=sugg, location=Location(paragraph_id=p.id, start=a, end=b, text=p.text[a:b], page=p.page),
                evidence=[Evidence(source_id=c.sha, label=label, page=c.page, text=c.text) for c in g["chunks"][:2]],
                reference_index=ref, ai={"task": "paraphrase", "verdict": v, "cosine": round(g["cos"], 3),
                                         "explanation": r.get("explanation", "")},
                data={"cosine": round(g["cos"], 3), "source_language": src_lang},
            ))

    # ---- L4: editorial -------------------------------------------------------------------------------
    def editorial(self):
        pars = [p for p in self.paragraphs((ParagraphKind.body, ParagraphKind.caption)) if len(p.text.split()) >= 8]
        if not pars:
            return
        self.say(f"AI: editorial review of {len(pars)} paragraphs")
        cats = ("grammar", "spelling", "punctuation", "word_choice", "clarity", "concision", "terminology", "tone")
        schema = obj({"issues": {"type": "array", "items": obj({
            "span": {"type": "string", "maxLength": 200}, "replacement": {"type": "string", "maxLength": 200},
            "category": enum(*cats), "explanation": {"type": "string", "maxLength": 160}}), "maxItems": self.tier["max_issues"]}})
        mx = self.tier["max_issues"]
        res = self.pmap(lambda p: self.call("editorial", schema, 900, paragraph=p.text, max_issues=mx), pars)
        for p, r in zip(pars, res):
            if r is None:
                self.stat("editorial", failed=1)
                continue
            seen = set()
            kept: list[Finding] = []
            for it in r.get("issues", [])[:mx]:
                span, repl = it.get("span", ""), (it.get("replacement") or "").strip()
                hit = locate(span, p.text, min_score=97)
                if not hit:
                    self.stat("editorial", unverified=1)
                    continue
                a, b, _ = hit
                if not repl or repl == p.text[a:b].strip():
                    self.stat("editorial", no_change=1)
                    continue
                if (a, b) in seen or any(cs < b and a < ce for cs, ce, _ in self.cites.get(p.id, [])) and not repl:
                    continue
                seen.add((a, b))
                cat = it.get("category") or "clarity"
                self.stat("editorial", reported=1)
                sev = Severity.minor if cat in ("grammar", "spelling") else Severity.suggestion
                kept.append(Finding(layer="L4", kind="editorial", origin="ai", severity=sev, confidence=0.7,
                                 title=f"{cat.replace('_', ' ').capitalize()}: {_short(p.text[a:b])}",
                                 message=it.get("explanation", "").strip()
                                 or (f"Suggested correction: “{repl}”." if repl else cat.replace("_", " ").capitalize() + " issue."),
                                 suggestion=f"“{p.text[a:b]}” → “{repl}”" if repl else None,
                                 location=Location(paragraph_id=p.id, start=a, end=b, text=p.text[a:b], page=p.page),
                                 ai={"task": "editorial", "category": cat, "replacement": repl},
                                 data={"category": cat, "replacement": repl}))
            # at most a few language edits per paragraph, the clear errors first: they are easy to fix but
            # many of them bury the substantive findings
            kept.sort(key=lambda f: _EDIT_PRIORITY.index(f.data["category"]) if f.data["category"] in _EDIT_PRIORITY else 99)
            for f in kept[:EDITS_PER_PARAGRAPH]:
                self.add(f)
            if len(kept) > EDITS_PER_PARAGRAPH:
                self.stat("editorial", capped=len(kept) - EDITS_PER_PARAGRAPH)

    # ---- L4: section critique ----------------------------------------------------------------------
    def section_critique(self):
        if not self.tier["critique"]:
            return
        budget = max(4000, int(self.client.cfg.context_tokens * 2.5))  # ~chars that fit with the instructions
        parts: list[tuple[str, list]] = []
        cur_sec, cur, size = None, [], 0
        for p in self.paragraphs():
            if p.section != cur_sec or size + len(p.text) > budget:
                if cur:
                    parts.append((cur_sec or "-", cur))
                cur_sec, cur, size = p.section, [], 0
            cur.append(p)
            size += len(p.text)
        if cur:
            parts.append((cur_sec or "-", cur))
        self.say(f"AI: reviewer comments on {len(parts)} section parts")
        cats = ("overstatement", "unsupported", "missing_evidence", "logic", "contradiction", "definition",
                "coverage", "structure", "other")
        schema = obj({"comments": {"type": "array", "items": obj({
            "quote": STR, "comment": STR, "category": enum(*cats), "importance": enum("major", "minor")})}})
        res = self.pmap(lambda part: self.call("section_critique", schema, 1500, title=self.ctx.doc.title or "-",
                                               section=part[0], text="\n\n".join(p.text for p in part[1]),
                                               max_comments=3), parts)
        for (sec, pars), r in zip(parts, res):
            if r is None:
                self.stat("section_critique", failed=1)
                continue
            for c in r.get("comments", [])[:3]:
                hit = next(((p, h) for p in pars if (h := locate(c.get("quote", ""), p.text, min_score=95))), None)
                if not hit:
                    self.stat("section_critique", unverified=1)
                    continue
                p, (a, b, _) = hit
                self.stat("section_critique", reported=1)
                cat = c.get("category") or "other"
                # reviewer comments are judgement, not verified errors: one step below the model's own rating
                self.add(Finding(layer="L4", kind="reviewer_comment", origin="ai",
                                 severity=Severity.suggestion,
                                 confidence=0.6, title=f"Reviewer{' (important)' if c.get('importance') == 'major' else ''}: {cat.replace('_', ' ')}",
                                 message=c.get("comment", "").strip(),
                                 location=Location(paragraph_id=p.id, start=a, end=b, text=p.text[a:b], page=p.page),
                                 ai={"task": "section_critique", "category": cat, "importance": c.get("importance")},
                                 data={"category": cat, "section": sec}))

    # ---- L4: reviewer report -----------------------------------------------------------------------
    def reviewer_report(self, all_findings: list[Finding], scores: dict, recommend: bool = False):
        if not self.tier["report"]:
            return
        doc = self.ctx.doc
        abstract = " ".join(p.text for p in doc.paragraphs if p.kind == ParagraphKind.body and re.search(r"(?i)abstract|rezumat", p.section or ""))
        outline = " · ".join(p.text for p in doc.paragraphs if p.kind == ParagraphKind.heading)
        ranked = sorted((f for f in all_findings if f.severity in (Severity.critical, Severity.major, Severity.minor)
                         and f.kind not in ("editorial", "reviewer_comment")
                         and (f.origin != "ai" or f.confidence >= 0.6)), key=lambda f: (SEVERITY_ORDER[f.severity], -f.confidence))[:40]
        issues = [{"severity": f.severity.value, "section": (doc.paragraph(f.location.paragraph_id).section if f.location else "References") or "-",
                   "title": f.title, "detail": _short(f.message, 220)} for f in ranked]
        n_ed = sum(1 for f in all_findings if f.kind == "editorial")
        if n_ed:
            issues.append({"severity": "minor", "section": "whole manuscript", "title": f"{n_ed} language and style corrections suggested", "detail": ""})
        self.say("AI: writing the reviewer report")
        schema = obj({"summary": STR, "strengths": {"type": "array", "items": STR},
                      "major_concerns": {"type": "array", "items": STR}, "minor_concerns": {"type": "array", "items": STR},
                      "recommendation": enum("accept", "minor_revision", "major_revision", "reject", "none")})
        sc = {k: scores[k] for k in ("similarity_percent", "references", "references_with_source", "citations") if k in scores}
        r = self.call("reviewer_report", schema, 2000, title=doc.title or "-", abstract=abstract[:4000] or "-",
                      outline=outline[:1500], scores=sc, issues=issues, recommend=recommend)
        if r:
            if not recommend:
                r["recommendation"] = "none"
            self.report = r
            self.stat("reviewer_report", ok=1)
        else:
            self.stat("reviewer_report", failed=1)


def conform(value, schema: dict):
    """Coerce a parsed answer to ``schema``: wrong types become None/defaults, unknown enum values None.

    Returns None when the top level is not an object (the call counts as failed)."""
    t = schema.get("type")
    if t == "object":
        if not isinstance(value, dict):
            return None
        out = {}
        for k, sub in schema.get("properties", {}).items():
            v = conform(value.get(k), sub) if k in value else None
            if v is None:
                v = {"string": "", "array": [], "number": None, "boolean": None}.get(sub.get("type"))
                if sub.get("enum"):
                    v = None
            out[k] = v
        return out
    if t == "array":
        if not isinstance(value, list):
            return []
        items = [conform(x, schema.get("items", {})) for x in value]
        return [x for x in items if x is not None]
    if t == "string":
        if value is None:
            return None
        v = value if isinstance(value, str) else str(value)
        return v if not schema.get("enum") or v in schema["enum"] else None
    if t == "number":
        try:
            return float(value)
        except (TypeError, ValueError):
            return None
    if t == "boolean":
        return value if isinstance(value, bool) else None
    return value


NUM_RX = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)*")
NOT_MENTIONED = re.compile(r"(?i)\b(?:do(?:es)?|did) not (?:mention|provide|report|state|include|contain|specify|give)"
                           r"|not (?:mentioned|provided|reported|stated|found|specified|given)|no (?:mention|data|information)")
APPRAISAL = re.compile(r"(?i)\b(?:did|does|do) not (?:establish|validate|prove|demonstrate|address|assess|examine|evaluate|test)"
                       r"|\blimitations?\b|\blimited by\b|\bremains? (?:unclear|unknown|uncertain|to be)\b|\bwas not (?:designed|powered)")


def _norm_num(n: str) -> str:
    """'1,100' -> '1100', '0,45' -> '0.45', '16.80' -> '16.8'."""
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+", n):
        n = n.replace(",", "")
    n = n.replace(",", ".")
    if "." in n:
        n = n.rstrip("0").rstrip(".")
    return n


def numbers(text: str) -> set[str]:
    return {_norm_num(m.group()) for m in NUM_RX.finditer(text)}


def claim_proposal(original: str, candidate, evidence: str) -> str:
    """A draft for human review, never a verified interpretation of the quote."""
    text = candidate.strip() if isinstance(candidate, str) else ""
    if not text or len(text) > 1000 or text == original.strip() or not evidence.strip():
        return ""
    if [m.strip() for m in CITE_MARK.findall(text)] != [m.strip() for m in CITE_MARK.findall(original)]:
        return ""
    if numbers(CITE_MARK.sub("", text)) - numbers(CITE_MARK.sub("", original)) - numbers(evidence):
        return ""
    return text


def _conf(v) -> float:
    try:
        return max(0.0, min(1.0, float(v)))
    except (TypeError, ValueError):
        return 0.5


def _short(s: str, n: int = 60) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _find_quote(quote: str, pid: str, passages: list[dict]):
    if not quote or not passages:
        return None, None
    order = sorted(passages, key=lambda x: x["id"] != pid)
    for ps in order:
        h = locate(quote, ps["text"], min_score=92)
        if h:
            return ps, (h[0], h[1])
    return None, None


def merge_claim_findings(findings: list[Finding]) -> list[Finding]:
    """One citation finding per sentence: the most severe one, with the others folded into its message."""
    groups: dict[tuple, list[Finding]] = {}
    for f in findings:
        if f.kind.startswith("claim_") and f.location:
            groups.setdefault((f.location.paragraph_id, f.location.start, f.location.end), []).append(f)
    drop = set()
    for g in groups.values():
        if len(g) < 2:
            continue
        g.sort(key=lambda f: (SEVERITY_ORDER[f.severity], -f.confidence))
        keep = g[0]
        for o in g[1:]:
            keep.message += f" Also: {o.title.rstrip('.')} — {o.message}"
            drop.add(id(o))
        keep.data = {**(keep.data or {}), "merged": [o.kind for o in g[1:]]}
    return [f for f in findings if id(f) not in drop]


def run_ai(ctx: AIContext, client: LLMClient, findings: list[Finding], say: Callable[[str], None],
           tasks: set[str] | None = None) -> AIStage:
    """Run the AI layers. ``findings`` (deterministic) are triaged in place; new findings are on the stage."""
    st = AIStage(ctx, client, say)
    client.fingerprint(client.cfg.model)
    if client.cfg.embed_model:
        client.fingerprint(client.cfg.embed_model)
    want = tasks or {"triage", "claims", "uncited", "paraphrase", "editorial", "critique"}
    if "triage" in want:
        st.triage(findings)
    if "claims" in want:
        st.claim_support()
    if "uncited" in want:
        st.uncited_claims()
    st.findings = merge_claim_findings(st.findings)
    if "paraphrase" in want:
        st.paraphrase()
    if "editorial" in want:
        st.editorial()
    if "critique" in want:
        st.section_critique()
    return st
