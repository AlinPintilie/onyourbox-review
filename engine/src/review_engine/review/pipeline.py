"""Review pipeline: ingest, source selection, deterministic checks and optional AI."""

from __future__ import annotations

import platform
import re
import time
from dataclasses import asdict
from pathlib import Path
from typing import Callable

from pydantic import BaseModel

from .. import __version__
from ..config import RunConfig, load_profile
from ..detect import numbers, quotes, references, rules
from ..detect.similarity import Match, SimilarityEngine, coverage
from ..fetch.http import Net
from ..fetch.web import fetch_web, norm_url
from ..ingest.bibliography import DOI_RE, clean_doi, header_doi
from ..ingest.loader import file_sha256, load_document
from ..library.matching import match_sources
from ..library.store import SourceLibrary, SourceRecord
from ..model import Document, ParagraphKind
from .corpus import discover, explicit_source, select_library, separate_corpora
from .findings import SEVERITY_ORDER, Evidence, Finding, Location, Severity

Progress = Callable[[str], None]


class RunResult(BaseModel):
    manifest: dict
    document: Document
    scores: dict
    sources: list[dict]
    references: list[dict]
    matches: list[dict]
    findings: list[Finding]
    network_log: list[dict]
    ai: dict | None = None  # audit: model, fingerprint, calls, per-task statistics
    reviewer_report: dict | None = None


def _paper_doi(doc: Document) -> str | None:
    cited = {r.doi for r in doc.references if r.doi}
    if doc.doi and doc.doi not in cited:
        return doc.doi
    for p in doc.paragraphs[:12]:
        # A DOI in the introduction is usually a citation, not the paper's identifier.
        if p.kind == ParagraphKind.body:
            doi = header_doi(p.text)
        elif p.kind in (ParagraphKind.front, ParagraphKind.heading):
            match = DOI_RE.search(p.text)
            doi = clean_doi(match.group(1)) if match else None
        else:
            continue
        if doi and doi not in cited:
            return doi
    return None


def _ref_label(r) -> str:
    who = f"{r.first_author or ''} {r.year or ''}".strip()
    return f"[{r.number}] {who}".strip() if r.number else (who or f"#{r.index}")


def _ts(ts: str | None) -> str:
    return f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}" if ts and len(ts) >= 8 else ""


def _dead_link(r, wf) -> Finding:
    why = f"HTTP {wf.status}" if isinstance(wf.status, int) else "the site could not be reached"
    if wf.path and wf.archived:
        tail = (f"The Internet Archive's copy from {_ts(wf.archived)} was used for the comparison; consider citing "
                "that copy, or a current address.")
    else:
        tail = "No archived copy was found either, so this source could not be compared."
    return Finding(kind="reference_url_dead", severity=Severity.minor,
                   title=f"The link in reference {_ref_label(r)} no longer works",
                   message=f"{r.url} answers: {why}. {tail}",
                   suggestion="Update the address, or cite an archived copy (web.archive.org) with its date.",
                   reference_index=r.index,
                   evidence=[Evidence(source_id=f"ref:{r.index}", label=_ref_label(r), text=r.raw)],
                   data={"url": r.url, "status": str(wf.status), "archived": wf.archived})


def _source_files(folder: Path | None) -> list[Path]:
    """PDFs, Word files, saved web pages and text files in a folder (and its subfolders)."""
    if not folder:
        return []
    from ..library.store import SOURCE_TYPES

    return sorted(p for p in Path(folder).rglob("*") if p.suffix.lower() in SOURCE_TYPES and p.is_file()
                  and not p.name.startswith((".", "~$")))


def run(paper: str | Path, sources_dir: str | Path | None, cfg: RunConfig, prior_dir: str | Path | None = None,
        progress: Progress | None = None, all_library: bool = False, ai_tasks: set[str] | None = None) -> RunResult:
    if cfg.search_terms and cfg.privacy_level != 2:
        raise ValueError("Manual keyword search requires privacy level 2.")
    say = progress or (lambda _m: None)
    t0 = time.time()
    profile = load_profile(cfg.profile)

    say("Reading the paper")
    doc = load_document(paper, profile)
    lang = doc.language or cfg.language

    lib = SourceLibrary(cfg.library_dir, cfg.similarity.k, cfg.similarity.window)
    findings: list[Finding] = []
    net: Net | None = None
    client = None
    try:
        user_sources: list[SourceRecord] = []
        for i, f in enumerate(_source_files(Path(sources_dir) if sources_dir else None), start=1):
            say(f"Indexing source {i}: {f.name}")
            try:
                if file_sha256(f) == doc.sha256:
                    continue
                rec = lib.add_file(f, origin="user")
            except Exception as e:  # noqa: BLE001 - one unreadable file must not stop the check
                say(f"Skipped {f.name}: {type(e).__name__}: {e}")
                continue
            user_sources.append(explicit_source(rec))
        prior_sources = []
        for f in _source_files(Path(prior_dir) if prior_dir else None):
            try:
                if file_sha256(f) != doc.sha256:
                    prior_sources.append(lib.add_file(f, origin="prior"))
            except Exception as e:  # noqa: BLE001
                say(f"Skipped {f.name}: {type(e).__name__}: {e}")

        # ---- reference metadata (privacy level >= 1) ------------------------------------------
        infos = {}
        records = lib.all()
        extra = select_library(records, cfg.library_ids, all_library, {s.sha for s in prior_sources})
        search = None
        discovered = []
        if cfg.privacy_level >= 1 and (doc.references or cfg.search_terms):
            net = Net(cfg.privacy_level, cfg.library_dir / "http_cache.sqlite3", cfg.contact_email)
        if net is not None and cfg.search_terms:
            discovered, search = discover(net, cfg.search_terms, lib, records, say)
        if net is not None and doc.references:
            from ..detect.refcheck import lookup
            infos, ref_findings = lookup(doc, net, say)
            findings += ref_findings

        # library sources previously fetched for these DOIs are reused without network access
        ref_dois = {r.doi for r in doc.references if r.doi} | {i.doi for i in infos.values()}
        known = {s.sha for s in user_sources}
        discovered_pmcids = {s.meta["pmcid"] for s in discovered if s.meta.get("pmcid")}
        # A verified main PDF supersedes any older download with that PMCID.
        if discovered_pmcids:
            extra = [s for s in extra if s.origin != "fetched" or s.meta.get("pmcid") not in discovered_pmcids]
        ref_urls = {norm_url(r.url) for r in doc.references if r.url}
        reused = [s for s in records if not s.is_prior and s.sha not in known and (
            (s.origin == "fetched" and s.meta.get("doi") in ref_dois and s.meta.get("pmcid") not in discovered_pmcids) or
            (s.origin == "web" and s.meta.get("url") and norm_url(s.meta["url"]) in ref_urls))]
        lic = {i.doi: i.license for i in infos.values() if i.license}
        for s in reused:  # fetched before licences were recorded
            if "license" not in s.meta and s.meta.get("doi") in lic:
                lib.update_meta(s, {"license": lic[s.meta["doi"]]})
            elif not s.meta.get("license") and s.meta.get("pmcid") and net is not None:
                from ..fetch.scholarly import pmc_oa_license
                if found := pmc_oa_license(net, s.meta["pmcid"]):
                    lib.update_meta(s, {"license": found})
        paper_doi = _paper_doi(doc)
        run_sources, prior_sources = separate_corpora(
            user_sources + reused + extra + discovered, prior_sources, doc.sha256, paper_doi, lib)

        say("Matching sources to references")
        # Archive articles may mention many unrelated DOIs. Only use their own metadata
        # for citation links, never a DOI buried in the text of an arbitrary library item.
        supplemental = {r.sha for r in extra + discovered} - {r.sha for r in user_sources + reused}
        ref_src, how = match_sources(doc.references, run_sources, lib, metadata_only=supplemental)

        if cfg.fetch_missing_sources and net is not None:
            missing = [r for r in doc.references if r.index not in ref_src and r.index in infos]
            for n, r in enumerate(missing, start=1):
                info = infos[r.index]
                if not (info.pmcid and info.open_access):
                    continue
                say(f"Fetching open-access source {n}/{len(missing)}: {info.pmcid}")
                from ..fetch.scholarly import pmc_oa_pdf
                path = pmc_oa_pdf(net, info.pmcid, cfg.library_dir / "downloads", info)
                if path:
                    rec = lib.add_pdf(path, origin="fetched", meta={"doi": info.doi, "pmcid": info.pmcid,
                                                                     "title": info.title, "via": "PMC OA", "pmc_main_pdf": True,
                                                                     "license": info.license})
                    run_sources.append(rec)
                    ref_src[r.index] = rec.sha
                    how[r.index] = "fetched (PMC OA)"

            # web pages cited by address (reports, fact sheets, news, blogs), or their archived copies
            web = [r for r in doc.references if r.index not in ref_src and r.url and not
                   (r.index in infos and infos[r.index].found)]
            for n, r in enumerate(web, start=1):
                say(f"Fetching cited web page {n}/{len(web)}")
                wf = fetch_web(net, r.url, cfg.library_dir / "downloads" / "web", r.accessed or r.year)
                if wf.path:
                    try:
                        rec = lib.add_file(wf.path, origin="web", meta={
                            "url": r.url, "title": wf.title, "via": "Internet Archive" if wf.archived else "web",
                            "archived": wf.archived, "license": None})
                    except Exception as e:  # noqa: BLE001
                        say(f"Could not read the page of reference {r.index}: {type(e).__name__}")
                        rec = None
                    if rec:
                        run_sources.append(rec)
                        ref_src[r.index] = rec.sha
                        how[r.index] = (f"web archive ({_ts(wf.archived)})" if wf.archived else "web page")
                if wf.dead:
                    findings.append(_dead_link(r, wf))

        # Recheck after downloads, including links to the paper itself.
        comparison, prior_sources = separate_corpora(run_sources, prior_sources, doc.sha256, paper_doi, lib)
        compared = {s.sha for s in comparison}
        ref_src = {ri: sha for ri, sha in ref_src.items() if sha in compared}
        how = {ri: method for ri, method in how.items() if ri in ref_src}
        discovered_ids = {s.sha for s in discovered if s.n_words >= cfg.similarity.min_words}
        if search is not None:
            search["compared"] = len(compared & discovered_ids)
        say(f"Comparing text with {len(comparison)} sources and {len(prior_sources)} earlier works")
        # ---- similarity ------------------------------------------------------------------------
        # a boilerplate heading may carry a suffix: "Ethics statement", "Funding information", "Conflict of interest"
        excluded_rx = [re.compile(rf"^(?:{x})\b", re.I) for x in profile.excluded_sections]
        skip = {p.id for p in doc.paragraphs
                if p.section and any(rx.match(re.sub(r"^(?:\d+(?:\.\d+)*\.?|[IVXLC]+\.)\s+", "", p.section.strip()).rstrip(":"))
                                         for rx in excluded_rx)}
        engine = SimilarityEngine(lib, cfg.similarity, lang)
        matches = engine.find(doc, {s.sha for s in comparison}, corpus="sources", skip=skip)
        if prior_sources:
            matches += engine.find(doc, {s.sha for s in prior_sources}, corpus="prior", skip=skip)
        _mark_common_phrases(matches, cfg.similarity)
        _mark_statistics(matches, doc)

        # ---- AI: citations the rules could not link (before every check that uses the links) ------------
        client = None
        if cfg.llm and cfg.llm.model and (ai_tasks is None or "citations" in ai_tasks):
            from ..ai.citelink import link_unresolved
            from ..ai.client import LLMClient
            client = LLMClient(cfg.llm, cfg.library_dir.parent / "llm_cache.sqlite3", use_cache=cfg.llm.use_cache)
            try:
                cl = link_unresolved(doc, client, lang)
                if cl["asked"]:
                    say(f"AI matched {cl['linked']} of {cl['asked']} unclear citations to references")
            except Exception as e:  # noqa: BLE001 - the rules' links stay
                say(f"AI citation matching failed ({type(e).__name__}: {e})")

        resolved, _ = references.resolve(doc)
        qs = quotes.find_quotes(doc, resolved)
        quoted_cited = [(q.paragraph_id, q.start, q.end) for q in qs if q.refs]
        for m in matches:
            for pid, s, e in quoted_cited:
                if pid == m.paragraph_id:
                    overlap = max(0, min(e, m.p_end) - max(s, m.p_start))
                    if overlap >= 0.8 * (m.p_end - m.p_start):
                        m.excluded = "quoted_and_cited"

        # which references are cited in each paragraph
        cited_in_par: dict[str, set[int]] = {}
        for c, targets in zip(doc.citations, resolved):
            cited_in_par.setdefault(c.paragraph_id, set()).update(targets)
        src_ref = {sha: ri for ri, sha in ref_src.items()}
        refs_by_index = {r.index: r for r in doc.references}
        # a source PDF with matches but no reference: often a duplicate file of a cited source, or a reference
        # whose title we could not match. Link it when the text or the title says so.
        unref = {m.source_sha for m in matches if m.corpus == "sources" and not m.excluded and m.source_sha not in src_ref}
        src_ref.update(_alias_sources(unref, src_ref, doc, lib))
        records = {s.sha: s for s in comparison + prior_sources}

        def src_label(sha: str) -> str:
            if sha in src_ref:
                return _ref_label(refs_by_index[src_ref[sha]])
            rec = records.get(sha)
            return (rec.original_name if rec else sha[:8])

        findings += _similarity_findings(doc, matches, cited_in_par, src_ref, src_label, cfg.similarity.finding_min_words)

        # ---- other deterministic checks ----------------------------------------------------------
        say("Checking citations, quotations and numbers")
        findings += references.check(doc, profile.citation_order)
        findings += quotes.verify(doc, qs, ref_src, lib)
        findings += numbers.check_abstract_numbers(doc)
        findings += rules.check(doc, profile)
        findings = _parse_health(doc, findings)

        # ---- AI layers (L2-L4) ----------------------------------------------------------------------
        stage = None
        ai_error = None
        if cfg.llm and cfg.llm.model:
            from ..ai.client import LLMClient
            from ..ai.stage import AIContext, run_ai
            if client is None:
                client = LLMClient(cfg.llm, cfg.library_dir.parent / "llm_cache.sqlite3", use_cache=cfg.llm.use_cache)
            ctx = AIContext(doc=doc, lang=lang, profile=profile, lib=lib, source_shas=[s.sha for s in comparison],
                            ref_src=ref_src, resolved=resolved, matches=matches, skip=skip, src_label=src_label,
                            quoted=[(q.paragraph_id, q.start, q.end) for q in qs])
            try:
                stage = run_ai(ctx, client, findings, say, ai_tasks)
                findings += stage.findings
            except Exception as e:  # noqa: BLE001 - the deterministic review is still delivered
                ai_error = f"{type(e).__name__}: {e}"
                say(f"AI layers failed ({ai_error}); the report contains the deterministic checks only")

        # ---- scores --------------------------------------------------------------------------------
        ptoks = engine.paper_tokens(doc, skip)
        src_matches = [m for m in matches if m.corpus == "sources"]
        covered, total, per_source = coverage(doc, ptoks, src_matches)
        prior_cov, _, per_prior = coverage(doc, ptoks, [m for m in matches if m.corpus == "prior"])

        for f in findings:
            if f.kind in profile.severity_overrides:
                f.severity = profile.severity_overrides[f.kind]
            f.finalize()
        findings.sort(key=lambda f: (SEVERITY_ORDER[f.severity], f.kind, f.location.paragraph_id if f.location else "",
                                     f.location.start if f.location else 0))

        sources_out = []
        for s in comparison + prior_sources:
            words = per_source.get(s.sha, 0) if s.origin != "prior" else per_prior.get(s.sha, 0)
            sources_out.append({
                "sha": s.sha, "label": src_label(s.sha), "title": s.title, "file": s.original_name,
                "discovered": s.sha in discovered_ids, "origin": s.origin, "reference_index": src_ref.get(s.sha), "pages": s.n_pages, "words": s.n_words,
                "matched_words": words, "percent": round(100 * words / total, 2) if total else 0.0,
                "doi": lib.primary_doi(s), "license": s.meta.get("license"),
                "url": s.meta.get("url"), "archived": s.meta.get("archived"),
            })
        sources_out.sort(key=lambda x: -x["matched_words"])

        refs_out = []
        for r in doc.references:
            info = infos.get(r.index)
            refs_out.append({
                "index": r.index, "number": r.number, "label": _ref_label(r), "raw": r.raw, "doi": r.doi or (info.doi if info else None),
                "title": r.title, "source_sha": ref_src.get(r.index), "match_method": how.get(r.index),
                "registered_title": info.title if info else None, "pmcid": info.pmcid if info else None,
                "open_access": info.open_access if info else None, "retracted": info.retracted if info else None,
            })

        matches_out = []
        for m in matches:
            d = asdict(m)
            d["label"] = src_label(m.source_sha)
            matches_out.append(d)

        sev_counts = {s.value: sum(1 for f in findings if f.severity == s) for s in Severity}
        scores = {
            "source_count": sum(s.n_words >= cfg.similarity.min_words for s in comparison),
            "prior_count": sum(s.n_words >= cfg.similarity.min_words for s in prior_sources),
            "similarity_percent": round(100 * covered / total, 2) if total else 0.0,
            "prior_similarity_percent": round(100 * prior_cov / total, 2) if total else 0.0,
            "body_words": total, "matched_words": covered,
            "references": len(doc.references),
            "references_with_source": len(ref_src),
            "citations": len(doc.citations),
            "findings_by_severity": sev_counts,
            "excluded_matches": sum(1 for m in matches if m.excluded),
            "excluded_by_reason": {r: sum(1 for m in matches if m.excluded == r) for r in sorted({m.excluded for m in matches if m.excluded})},
            "excluded_sections": sorted({doc.paragraph(pid).section for pid in skip}),
        }
        manifest = {
            "engine_version": __version__, "python": platform.python_version(), "created": time.time(),
            "duration_seconds": round(time.time() - t0, 1), "paper": str(paper), "paper_sha256": doc.sha256,
            "paper_doi": paper_doi, "profile": profile.id, "privacy_level": cfg.privacy_level,
            "fetch_missing_sources": cfg.fetch_missing_sources, "config_hash": cfg.hash(profile),
            "language": lang, "similarity": cfg.similarity.model_dump(),
            "corpus": [{"sha": s.sha, "file": s.original_name, "origin": s.origin} for s in comparison + prior_sources],
            "compared_against": ("run sources + whole library" if all_library else
                                 "run sources + selected library articles" if cfg.library_ids else "sources of this run"),
            "library_count": len(compared & {s.sha for s in extra}),
            "discovery": search,
        }
        report = None
        ai_audit = None
        if client is not None:
            if stage is not None and (ai_tasks is None or "report" in ai_tasks):
                try:
                    stage.reviewer_report(findings, scores)
                except Exception as e:  # noqa: BLE001
                    stage.errors.append(f"reviewer_report: {type(e).__name__}: {e}")
            report = stage.report if stage else None
            ai_audit = client.audit()
            ai_audit["error"] = ai_error
            ai_audit["errors"] = stage.errors if stage else []
            ai_audit["tasks"] = stage.stats if stage else {}
            ai_audit["claims"] = stage.claim_rows if stage else []
            ai_audit["prompts"] = _prompt_versions(lang)
            manifest["llm"] = {k: ai_audit[k] for k in ("model", "model_fingerprint", "embed_model", "embed_fingerprint",
                                                        "tier", "temperature", "seed")}
        result = RunResult(
            ai=ai_audit, reviewer_report=report,
            manifest=manifest, document=doc, scores=scores, sources=sources_out, references=refs_out,
            matches=matches_out, findings=findings,
            network_log=[{"purpose": e.purpose, "url": e.url, "status": e.status, "cached": e.cached}
                         for e in (net.log if net else [])],
        )
        if any(f.kind == "editorial" for f in findings):
            from .verification import verify_edits

            say("Checking language suggestions against rules and cited sources")
            verify_edits(result, lib, profile.editorial_preferences)
        return result
    finally:
        lib.close()
        if net:
            net.close()
        if client is not None:
            client.close()


def _prompt_versions(lang: str) -> dict:
    from ..ai import prompts
    out = {}
    for task in ("similarity_triage", "claim_support", "uncited_claims", "paraphrase", "editorial",
                 "section_critique", "reviewer_report"):
        try:
            pr = prompts.load(task, lang)
            out[task] = f"{pr.origin}@{pr.version}"
        except FileNotFoundError:
            pass
    return out


def _overlaps(a: Match, b: Match, frac: float = 0.8) -> bool:
    if a.paragraph_id != b.paragraph_id:
        return False
    inter = min(a.p_word_end, b.p_word_end) - max(a.p_word_start, b.p_word_start)
    return inter >= frac * min(a.words, b.words)


def _mark_common_phrases(matches: list[Match], cfg) -> None:
    """Short passages found in many different sources are common phrasing (exclude from the score)."""
    src = [m for m in matches if m.corpus == "sources" and not m.excluded]
    for m in src:
        if m.meta.get("split_words", m.words) > cfg.common_phrase_max_words:
            continue
        others = {o.source_sha for o in src if _overlaps(m, o)}
        if len(others) >= cfg.common_phrase_sources:
            m.excluded = "common_phrase"


STAT_WORDS = {"hr", "or", "rr", "ci", "aor", "ahr", "irr", "smd", "md", "wmd", "auc", "vs", "versus", "and", "the", "of",
              "in", "with", "for", "to", "a", "an", "p", "n", "mean", "median", "sd", "iqr", "range", "adjusted",
              "95", "confidence", "interval", "ratio", "hazard", "odds", "risk", "relative", "difference"}
# Require a list structure. Capitalized transitions such as "However," are frequent
# in long paragraphs and by themselves convey nothing about abbreviations.
ABBR_ITEM = re.compile(r"(?:^|[;\n])\s*(?:Abbreviations:\s*)?[A-Z][A-Za-z0-9\-]{1,12},\s+[a-z]")
PUBLISHER_TEXT = re.compile(
    r"(?:all authors have read and agreed to the published version of the manuscript"
    r"|(?:conflicts? of interest:\s*)?the authors declare no conflicts? of interest"
    r"|(?:funding:\s*)?this research received no external funding"
    r"|(?:funding:\s*)?the author\(s\) received no specific funding for this work"
    r"|no use, distribution or reproduction is permitted which does not comply with these terms"
    r"|springer nature remains neutral with regard to jurisdictional claims in published maps and institutional affiliations"
    r"|(?:the supporting information is available free of charge at|complete contact information is available at:)"
    r" https?://\S+"
    r"|(?:ACS [\w ]{1,60} )?https?://pubs\.acs\.org/journal/\w+"
    r"(?: © \d{4} The Authors\. Published by American Chemical Society)?"
    r"|access metrics & more article recommendations \S* supporting information"
    r"|https?://\S+(?:\s+https?://\S+)*)[.]?", re.I)

# Only recognize standard rights notices with both their opening and closing
# formulas. A paper discussing open licences can mention Creative Commons freely.
RIGHTS_OPEN = re.compile(
    r"(?:this (?:article is licensed under a|is an open[- ]access article (?:distributed )?under the terms of the)"
    r" creative commons attribution|all claims expressed in this article are solely those of the authors)", re.I)
RIGHTS_END = re.compile(
    r"(?:original author and source are credited|original work is properly cited|accepted academic practice"
    r"|does not comply with these terms|credit line to the data|guaranteed or endorsed by the publisher"
    r"|creativecommons\.org/licenses/[\w./-]+)[.)]*$", re.I)


def _publisher_match(text: str, start: int, end: int) -> bool:
    if PUBLISHER_TEXT.fullmatch(" ".join(text[start:end].split())):
        return True
    if len(text) > 1800:
        return False
    paragraph = " ".join(text.replace("\u200b", "").split())
    opening = RIGHTS_OPEN.search(paragraph)
    if not opening:
        return False
    paragraph = re.sub(r"creati\s*vecommo\s*ns\.org", "creativecommons.org", paragraph, flags=re.I)
    if not RIGHTS_END.search(paragraph):
        return False
    # Publisher names and copyright lines can precede the notice in a PDF block.
    # Do not suppress a substantive sentence before it.
    prefix = " ".join(text[:end].replace("\u200b", "").split())
    if len(prefix) < opening.end():
        return False
    before = len(" ".join(text[:start].replace("\u200b", "").split()))
    lead = paragraph[before:opening.start()].strip()
    return not lead or bool(re.fullmatch(
        r"(?:(?:© )?(?:The Authors?(\(s\))? )?\d{4}\. )?Open Access|et al\.|"
        r"(?:under https?://\S+ )?(?:© )?\d{4} The Author\(s\)\. [\w -]+ published by Wiley-VCH GmbH\.",
        lead, re.I))


def _is_statistics_or_abbreviations(text: str) -> bool:
    """Shared runs made of statistics ("HR 1.23; 95% CI 1.05–1.44") or abbreviation lists
    ("HF, heart failure; LV, left ventricle") are not evidence of copied prose."""
    toks = re.findall(r"[^\W_]+", text)
    if not toks:
        return True
    digits = sum(1 for t in toks if any(ch.isdigit() for ch in t))
    content = [t for t in toks if t.isalpha() and len(t) >= 3 and t.lower() not in STAT_WORDS]
    # Short prose can have several prepositions. Keep the stricter filter for numeric runs.
    minimum = 6 if digits else min(6, max(4, (len(toks) + 1) // 2))
    items = len(ABBR_ITEM.findall(text))
    return digits / len(toks) >= 0.3 or len(content) < minimum or (items >= 3 and len(toks) <= 12 * items)


_REF_DEPENDENT = {"citation_unresolved", "reference_uncited", "citation_out_of_order", "citation_mismatch"}


def _parse_health(doc: Document, findings: list[Finding]) -> list[Finding]:
    """When the reference list or the in-text citations were clearly not read correctly, the citation checks
    would report noise: replace them with one notice that says what could not be read."""
    words = sum(len(p.text.split()) for p in doc.paragraphs if p.kind == ParagraphKind.body)
    n_refs, n_cits = len(doc.references), len(doc.citations)
    unresolved = sum(1 for f in findings if f.kind == "citation_unresolved")
    uncited = sum(1 for f in findings if f.kind == "reference_uncited")
    problem = None
    if words > 1500 and n_refs == 0:
        problem = ("No reference list was recognised in this file, so citations could not be checked. "
                   "Check that the list has a heading such as “References”.")
    elif n_refs >= 5 and n_cits == 0:
        problem = "A reference list was found but no in-text citations were recognised, so they could not be checked."
    elif n_cits >= 10 and unresolved > 0.3 * n_cits:
        problem = (f"{unresolved} of {n_cits} in-text citations did not match the reference list. The list or the "
                   "citations were probably not read correctly, so these checks were left out.")
    elif n_refs >= 10 and uncited > 0.5 * n_refs:
        problem = (f"{uncited} of {n_refs} references appear uncited. The citations were probably not read "
                   "correctly, so these checks were left out.")
    if not problem:
        return findings
    kept = [f for f in findings if f.kind not in _REF_DEPENDENT]
    kept.append(Finding(kind="parse_warning", severity=Severity.info, title="Citation checks incomplete",
                        message=problem, data={"references": n_refs, "citations": n_cits,
                                               "suppressed": len(findings) - len(kept)}))
    return kept


def _mark_statistics(matches: list[Match], doc: Document) -> None:
    for m in matches:
        if not m.excluded:
            spans = m.meta.get("split_spans", [(m.paragraph_id, m.p_start, m.p_end)])
            passage = " ".join(doc.paragraph(pid).text[start:end] for pid, start, end in spans)
            text = doc.paragraph(m.paragraph_id).text
            if _publisher_match(text, m.p_start, m.p_end) or PUBLISHER_TEXT.fullmatch(" ".join(passage.split())):
                m.excluded = "publisher_boilerplate"
            elif _is_statistics_or_abbreviations(passage):
                m.excluded = "statistics_or_abbreviations"


def _alias_sources(shas: set[str], src_ref: dict[str, int], doc: Document, lib) -> dict[str, int]:
    """Unmatched sources that are the same document as a matched one (duplicate file, other version), or whose
    title appears in a reference entry."""
    from rapidfuzz import fuzz

    if not shas:
        return {}
    def head(sha: str) -> str:
        return " ".join(lib.text(sha).text[:6000].split()).lower()
    out: dict[str, int] = {}
    known = {sha: head(sha) for sha in src_ref}
    for sha in shas:
        h = head(sha)
        best = max(((fuzz.ratio(h[:3000], kh[:3000]), sha2) for sha2, kh in known.items()), default=(0, None))
        if best[0] >= 85:
            out[sha] = src_ref[best[1]]
            continue
        rec = lib.get(sha)
        title = (rec.title or "").lower() if rec else ""
        if len(title) >= 25:
            ref = max(((fuzz.partial_ratio(title, r.raw.lower()), r.index) for r in doc.references), default=(0, None))
            if ref[0] >= 90:
                out[sha] = ref[1]
    return out


def _groups(matches: list[Match]) -> list[list[Match]]:
    """Group matches that cover (roughly) the same paper passage."""
    groups: list[list[Match]] = []
    for m in sorted(matches, key=lambda x: (x.paragraph_id, x.p_word_start, -x.words)):
        for g in groups:
            if g[0].corpus == m.corpus and any(_overlaps(m, o) for o in g):
                g.append(m)
                break
        else:
            groups.append([m])
    return groups


def _similarity_findings(doc: Document, matches: list[Match], cited_in_par: dict[str, set[int]],
                         src_ref: dict[str, int], src_label, min_words: int) -> list[Finding]:
    out = []
    for g in _groups([m for m in matches if not m.excluded]):
        cited = [m for m in g if src_ref.get(m.source_sha) in cited_in_par.get(m.paragraph_id, set())]
        m = max(cited or g, key=lambda x: x.words)
        p = doc.paragraph(m.paragraph_id)
        loc = Location(paragraph_id=p.id, start=m.p_start, end=m.p_end, text=p.text[m.p_start:m.p_end], page=p.page)
        ordered = [m] + [o for o in sorted(g, key=lambda x: -x.words) if o is not m]
        ev = [Evidence(source_id=o.source_sha, label=src_label(o.source_sha), page=o.page, text=o.source_text)
              for o in ordered[:5]]
        what = "identical to" if m.cls == "identical" else "nearly identical to"
        also = f" The same passage also matches {len(g) - 1} other source(s)." if len(g) > 1 else ""
        data = {"words": m.words, "ratio": m.ratio, "class": m.cls, "sources": len(g)}
        if "split_words" in m.meta:
            data["split_words"] = m.meta["split_words"]
            also += f" Part of a continuous {m.meta['split_words']}-word match across two paragraphs."
        if m.corpus == "prior":
            out.append(Finding(
                kind="self_similarity", severity=Severity.major if m.words >= 40 else Severity.minor,
                title=f"{m.words} words match your earlier work",
                message=f"This passage ({m.words} words) is {what} text in your earlier work {src_label(m.source_sha)}.{also}",
                suggestion="Cite the earlier work or rewrite the passage (text recycling).",
                location=loc, evidence=ev, data=data,
            ))
            continue
        ref_index = src_ref.get(m.source_sha)
        if cited:
            if m.meta.get("split_words", m.words) < min_words:
                continue  # short shared wording next to a citation of the same source
            sev = Severity.major if m.words >= 30 else Severity.minor
            title = f"{m.words} words match a cited source without quotation marks"
            msg = (f"This passage ({m.words} words) is {what} the cited source {src_label(m.source_sha)}, "
                   f"but it is not marked as a quotation.{also}")
            sugg = "Put the passage in quotation marks or paraphrase it in your own words."
            kind = "similarity_cited"
        elif ref_index is not None:
            sev = Severity.major if m.words >= 20 else (Severity.minor if m.words >= min_words else Severity.info)
            title = f"{m.words} words match a source not cited here"
            msg = (f"This passage ({m.words} words) is {what} {src_label(m.source_sha)}, which is in the bibliography "
                   f"but is not cited in this paragraph.{also}")
            sugg = "Cite the source here and quote or paraphrase the passage."
            kind = "similarity_uncited"
        else:
            # "not matched" is a heuristic outcome (title/DOI matching), not proof that the source is uncited
            sev = Severity.major if m.words >= min_words else Severity.minor
            title = f"{m.words} words match a source not found in the bibliography"
            msg = (f"This passage ({m.words} words) is {what} {src_label(m.source_sha)}, which could not be matched "
                   f"to any entry of the bibliography (check whether it is listed under another form).{also}")
            sugg = ("Check whether the wording is distinctive or a common expression before adding a citation."
                    if m.meta.get("split_words", m.words) < min_words else
                    "Check the source. If you used it, cite it and quote or paraphrase the passage.")
            kind = "similarity_unreferenced"
        out.append(Finding(kind=kind, severity=sev, title=title, message=msg, suggestion=sugg,
                           location=loc, evidence=ev, data=data))
    return out
