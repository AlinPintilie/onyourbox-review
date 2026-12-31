"""One review, end to end: options -> run -> report.html + run.json + annotated copy + summary.

Shared by the CLI (`onyourbox-review check`) and the local server used by the desktop app.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

import yaml
from pydantic import BaseModel, Field

from .config import LLMConfig, RunConfig, SimilarityConfig, default_home, load_llm_config

AI_TASKS = {"citations", "triage", "claims", "uncited", "paraphrase", "editorial", "critique", "report"}


class ReviewOptions(BaseModel):
    paper: str
    sources: str | None = None
    prior: str | None = None
    profile: str = "generic"
    privacy: int = 1
    fetch_missing: bool = False
    all_library: bool = False
    library_ids: list[str] = Field(default_factory=list)
    search_terms: str = ""
    library: str | None = None
    min_words: int = 8
    contact_email: str | None = None
    ai: bool = True
    llm_url: str | None = None
    model: str | None = None
    embed_model: str | None = None
    tier: str | None = None
    parallel: int | None = None
    no_cache: bool = False
    ai_tasks: list[str] | None = None


class OptionsError(ValueError):
    pass


def build_config(o: ReviewOptions, warn: Callable[[str], None] = lambda _m: None) -> tuple[RunConfig, set[str] | None]:
    if o.min_words < 8:
        raise OptionsError("Use a minimum passage length of at least eight words.")
    if o.library_ids and o.all_library:
        raise OptionsError("Choose individual library sources or the whole library.")
    if any(not re.fullmatch(r"[a-f0-9]{12,64}", key) for key in o.library_ids):
        raise OptionsError("Use source IDs from the local library list.")
    terms = o.search_terms.strip()
    if terms and o.privacy != 2:
        raise OptionsError("Searching Europe PMC with your own keywords requires privacy level 2.")
    if terms and not 3 <= len(terms) <= 160:
        raise OptionsError("Enter 3 to 160 characters for the Europe PMC search.")
    if o.fetch_missing and o.privacy < 1:
        raise OptionsError("Downloading missing sources needs privacy level 1 or higher.")
    if o.tier and o.tier not in ("small", "medium", "large"):
        raise OptionsError("tier must be small, medium or large.")
    cfg = RunConfig(privacy_level=o.privacy, fetch_missing_sources=o.fetch_missing, profile=o.profile,
                    library_ids=sorted(set(o.library_ids)), search_terms=terms,
                    similarity=SimilarityConfig(min_words=o.min_words), contact_email=o.contact_email or None)
    if o.library:
        cfg.library_dir = Path(o.library)
    tasks = None
    if o.ai:
        llm = load_llm_config() or default_llm_config()
        upd = {k: v for k, v in {"base_url": o.llm_url, "model": o.model, "embed_model": o.embed_model,
                                 "tier": o.tier}.items() if v}
        if o.llm_url:
            upd["source"] = "server"  # an explicit server address always means that server
        if o.no_cache:
            upd["use_cache"] = False
        if o.parallel:
            upd["parallel"] = o.parallel
        llm = llm.model_copy(update=upd)
        if llm.model:
            cfg.llm = LLMConfig.model_validate(llm.model_dump())
        else:
            warn("No LLM configured; running deterministic checks only.")
        if o.ai_tasks:
            tasks = set(o.ai_tasks)
            bad = tasks - AI_TASKS
            if bad:
                raise OptionsError(f"Unknown AI task(s): {', '.join(sorted(bad))}")
    return cfg, tasks


def review(o: ReviewOptions, out: Path, progress: Callable[[str], None] = lambda _m: None) -> dict:
    """Run the review and write its outputs to ``out``; returns a JSON-friendly summary."""
    from .output.annotate import write_annotated
    from .report.html import write_report
    from .report.labels import group_counts
    from .review.pipeline import run

    warnings: list[str] = []
    cfg, tasks = build_config(o, warnings.append)
    for w in warnings:
        progress(w)
    paper = _paper_file(o, cfg, out, progress)
    with _ai_runtime(cfg, progress) as cfg:
        result = run(paper, Path(o.sources) if o.sources else None, cfg, prior_dir=Path(o.prior) if o.prior else None,
                     progress=progress, all_library=o.all_library, ai_tasks=tasks)
    out.mkdir(parents=True, exist_ok=True)
    (out / "run.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
    report = write_report(result, out / "report.html", cfg.library_dir)
    from .review.researcher import researcher_view
    result, _ = researcher_view(result, cfg.library_dir)
    progress("Writing the annotated copy")
    try:
        ann = write_annotated(result.document, result.findings, out)
    except Exception as e:  # noqa: BLE001 - the report is still useful without the annotated copy
        ann = {"file": None, "comments": 0, "not_anchored": 0, "error": str(e)}
    s = result.scores
    ai = None
    if result.ai:
        a = result.ai
        errs = (a.get("errors") or []) + ([a["error"]] if a.get("error") else [])
        ai = {"model": a.get("model"), "tier": a.get("tier"), "calls": a.get("calls"), "cached": a.get("cached"),
              "failed": a.get("failed"), "seconds": a.get("seconds"), "errors": errs}
    return {
        "paper": str(paper), "title": result.document.title, "format": result.document.format,
        "report": str(report.resolve()), "run_json": str((out / "run.json").resolve()),
        "source_count": s["source_count"], "prior_count": s["prior_count"],
        "discovery": result.manifest["discovery"],
        "annotated": ann, "similarity_percent": s["similarity_percent"],
        "prior_similarity_percent": s["prior_similarity_percent"], "matched_words": s["matched_words"],
        "body_words": s["body_words"], "references": s["references"],
        "references_with_source": s["references_with_source"], "citations": s["citations"],
        "findings_by_severity": s["findings_by_severity"], "groups": group_counts(result.findings), "ai": ai,
        "warnings": [f.message for f in result.findings if f.kind == "parse_warning"],
        "duration_seconds": result.manifest.get("duration_seconds"),
    }


def _paper_file(o: ReviewOptions, cfg: RunConfig, out: Path, progress: Callable[[str], None]) -> Path:
    """The paper as a local file: a pasted link is downloaded into the run folder first. Opening the link the
    user gave is always allowed; only the article itself (and its DOI, to find an open-access copy) is used."""
    from .fetch.http import Net
    from .fetch.paper import fetch_paper, is_link

    if not is_link(o.paper):
        return Path(o.paper)
    progress("Downloading the paper from the link")
    net = Net(max(cfg.privacy_level, 1), cfg.library_dir / "http_cache.sqlite3", cfg.contact_email)
    try:
        return fetch_paper(o.paper, out / "paper", net, progress)
    finally:
        net.close()


def default_llm_config() -> LLMConfig:
    """Before anything is set up: the built-in AI if its models are already on this computer (downloaded by the
    app, or found in LM Studio / Ollama), the recommended one first; otherwise no AI."""
    from .local import store
    from .local.catalog import CHAT, EMBED
    from .local.hardware import recommended
    from .local.runtime import server_binary

    if server_binary() is None or store.find(EMBED.id) is None:
        return LLMConfig()
    rec = recommended()
    order = ([rec] if rec else []) + [m for m in reversed(CHAT) if m is not rec and (not rec or m.min_ram_gb <= rec.min_ram_gb)]
    chat = next((m.id for m in order if store.find(m.id)), "")
    return LLMConfig(source="builtin", model=chat, embed_model=EMBED.id)


@contextmanager
def _ai_runtime(cfg: RunConfig, progress: Callable[[str], None]) -> Iterator[RunConfig]:
    """Built-in models: start llama-server for this review only (the memory is freed again afterwards)."""
    if not (cfg.llm and cfg.llm.source == "builtin"):
        yield cfg
        return
    from .local.runtime import serving

    with serving(cfg.llm, progress) as live:
        yield cfg.model_copy(update={"llm": live})


def list_profiles() -> list[dict]:
    """Built-in and user profiles: [{id, title}]."""
    out: dict[str, dict] = {}
    dirs = [Path(__file__).parent / "profiles", default_home() / "profiles"]
    for d in dirs:
        for p in sorted(d.glob("*.yaml")) if d.exists() else []:
            try:
                data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            except (OSError, yaml.YAMLError):
                continue
            out[p.stem] = {"id": p.stem, "title": data.get("title") or p.stem,
                           "description": " ".join(str(data.get("description") or "").split())}
    # the generic profile first, then by title
    return sorted(out.values(), key=lambda p: (p["id"] != "generic", p["title"].lower()))
