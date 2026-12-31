"""Command-line interface."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import typer

from .config import LLMConfig, default_home, load_llm_config, save_llm_config

app = typer.Typer(add_completion=False, help="Local, evidence-first review of scientific papers.")
library_app = typer.Typer(help="Manage the local source library.")
app.add_typer(library_app, name="library")
llm_app = typer.Typer(help="Connect your local LLM server (LM Studio, Ollama, llama.cpp, vLLM...).")
app.add_typer(llm_app, name="llm")

from .service import AI_TASKS  # noqa: E402
EMBED_HINTS = ("embed", "bge", "e5-", "gte", "nomic", "minilm", "mpnet", "arctic")


def _is_embed(model_id: str) -> bool:
    return any(h in model_id.lower() for h in EMBED_HINTS)


def _progress(msg: str):
    typer.echo(f"  · {msg}", err=True)


@app.command()
def check(
    paper: str = typer.Argument(..., help="Paper to review (.docx or .pdf), or a link / DOI to download it from."),
    sources: Optional[Path] = typer.Option(None, "--sources", "-s", exists=True, file_okay=False,
                                           help="Folder with the PDFs of the cited sources."),
    prior: Optional[Path] = typer.Option(None, "--prior", exists=True, file_okay=False,
                                         help="Folder with the author's earlier works (self-similarity)."),
    out: Path = typer.Option(Path("review-output"), "--out", "-o", help="Output folder."),
    profile: str = typer.Option("generic", "--profile", "-p", help="Profile id or path to a profile YAML."),
    privacy: int = typer.Option(1, "--privacy", min=0, max=2,
                                help="0 offline; 1 bibliography lookups (default); 2 also permit a manual Europe PMC keyword search."),
    fetch_missing: bool = typer.Option(False, "--fetch-missing", help="Download open-access PDFs of cited sources that are missing (privacy >= 1)."),
    search_terms: str = typer.Option("", "--search-terms", help="Send these keywords to Europe PMC and try up to three open PDFs (privacy 2)."),
    library_ids: Optional[list[str]] = typer.Option(None, "--library-id", help="Additional article ID from library list. Repeat to select several."),
    all_library: bool = typer.Option(False, "--all-library", help="Compare against all library articles except earlier works."),
    library: Optional[Path] = typer.Option(None, "--library", help="Library folder (default ~/.onyourbox-review/library)."),
    min_words: int = typer.Option(8, "--min-words", min=8, help="Ignore matches shorter than this many words."),
    contact_email: Optional[str] = typer.Option(None, "--contact-email", help="Optional e-mail for Crossref's polite pool."),
    no_ai: bool = typer.Option(False, "--no-ai", help="Deterministic checks only (no LLM)."),
    llm_url: Optional[str] = typer.Option(None, "--llm-url", help="OpenAI-compatible base URL (overrides llm.yaml)."),
    model: Optional[str] = typer.Option(None, "--model", help="Chat model id (overrides llm.yaml)."),
    embed_model: Optional[str] = typer.Option(None, "--embed-model", help="Embedding model id (overrides llm.yaml)."),
    tier: Optional[str] = typer.Option(None, "--tier", help="small | medium | large (model size class)."),
    parallel: Optional[int] = typer.Option(None, "--parallel", min=1, max=32,
                                           help="Concurrent LLM requests; match the server's parallel slots (overrides llm.yaml)."),
    no_cache: bool = typer.Option(False, "--no-cache", help="Ask the LLM again instead of reusing cached answers."),
    ai_tasks: Optional[str] = typer.Option(None, "--ai-tasks", help=f"Comma-separated subset of: {', '.join(sorted(AI_TASKS))}."),
):
    """Review a paper and write report.html + run.json to the output folder."""
    from .fetch.paper import is_link
    from .service import OptionsError, ReviewOptions, build_config, review

    if not is_link(paper) and not Path(paper).is_file():
        raise typer.BadParameter(f"file not found: {paper}", param_hint="PAPER")
    o = ReviewOptions(paper=paper, sources=str(sources) if sources else None, prior=str(prior) if prior else None,
                      profile=profile, privacy=privacy, fetch_missing=fetch_missing, all_library=all_library,
                      library_ids=library_ids or [], search_terms=search_terms,
                      library=str(library) if library else None, min_words=min_words, contact_email=contact_email,
                      ai=not no_ai, llm_url=llm_url, model=model, embed_model=embed_model, tier=tier,
                      parallel=parallel, no_cache=no_cache,
                      ai_tasks=[t.strip() for t in ai_tasks.split(",") if t.strip()] if ai_tasks else None)
    try:
        cfg, _ = build_config(o)
    except OptionsError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2)
    ai_note = f", AI {cfg.llm.model} [{cfg.llm.tier}]" if cfg.llm else ""
    typer.echo(f"Reviewing {Path(paper).name if not is_link(paper) else paper} (profile {profile}, privacy level {privacy}{ai_note})", err=True)
    try:
        s = review(o, out, progress=_progress)
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2)
    ann = s["annotated"]
    if ann.get("file"):
        annotated = f"{ann['file']} ({ann['comments']} comments" + (f", {ann['not_anchored']} not anchored)" if ann["not_anchored"] else ")")
    else:
        annotated = f"failed: {ann.get('error')}"
    typer.echo("")
    if s["source_count"] and s["body_words"]:
        typer.echo(f"Similarity: {s['similarity_percent']}%  ({s['matched_words']}/{s['body_words']} words, {s['source_count']} sources)")
    else:
        typer.echo("Similarity unavailable: no usable comparison sources or manuscript text.")
    if s["discovery"]:
        d = s["discovery"]
        typer.echo(f"Europe PMC: {d['status']}, {d['compared']} articles compared.")
    if s["prior_similarity_percent"]:
        typer.echo(f"Self-similarity: {s['prior_similarity_percent']}%")
    typer.echo(f"References: {s['references']} · with source PDF: {s['references_with_source']} · citations: {s['citations']}")
    typer.echo("Findings: " + ", ".join(f"{k} {v}" for k, v in s["findings_by_severity"].items() if v))
    if s["ai"]:
        a = s["ai"]
        typer.echo(f"AI: {a['calls']} calls ({a['cached']} cached, {a['failed']} failed), {a['seconds']} s")
        if a["errors"]:
            typer.echo(f"WARNING: {len(a['errors'])} AI error(s); some checks are incomplete. First: {a['errors'][0][:200]}", err=True)
    for w in s.get("warnings") or []:
        typer.echo(f"WARNING: {w}", err=True)
    typer.echo(f"Report: {s['report']}")
    typer.echo(f"Annotated copy: {annotated}")


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", "--host", help="Interface to listen on (keep 127.0.0.1)."),
    port: int = typer.Option(0, "--port", help="Port (0 = a free one)."),
    token: Optional[str] = typer.Option(None, "--token", help="Access token (default: random per session)."),
    open_browser: bool = typer.Option(False, "--open", help="Open the app in the default browser."),
):
    """Run the local app server (used by the desktop app; also works in a browser)."""
    from .server import serve as run_server

    run_server(host=host, port=port, token=token, open_browser=open_browser)


@llm_app.command("setup")
def llm_setup(
    url: str = typer.Option("http://localhost:1234/v1", "--url", help="Base URL of the OpenAI-compatible server."),
    model: Optional[str] = typer.Option(None, "--model", help="Chat model id (default: first chat model listed)."),
    embed_model: Optional[str] = typer.Option(None, "--embed-model", help="Embedding model id (default: auto-detect)."),
    tier: str = typer.Option("medium", "--tier", help="small (<=8B) | medium (<=30B) | large."),
    embed_url: str = typer.Option("", "--embed-url", help="Separate server for embeddings (optional)."),
):
    """Detect the models on your server, test them and save ~/.onyourbox-review/llm.yaml."""
    from .ai.client import LLMClient

    cfg = LLMConfig(base_url=url, tier=tier, embed_base_url=embed_url)
    client = LLMClient(cfg, default_home() / "llm_cache.sqlite3")
    try:
        ids = client.models()
    except Exception as e:  # noqa: BLE001
        typer.echo(f"Cannot reach {url}: {e}", err=True)
        raise typer.Exit(1)
    chat = [m for m in ids if not _is_embed(m) and "whisper" not in m]
    emb = [m for m in ids if _is_embed(m)]
    typer.echo(f"Server {url}: {len(ids)} models")
    cfg.model = model or (chat[0] if chat else "")
    cfg.embed_model = embed_model if embed_model is not None else next((m for m in emb if "bge-m3" in m), emb[0] if emb else "")
    if not cfg.model:
        typer.echo("No chat model found; load one in your server and retry.", err=True)
        raise typer.Exit(1)
    client.cfg = cfg
    _llm_test(client)
    path = save_llm_config(cfg)
    typer.echo(f"Saved {path}")
    client.close()


@llm_app.command("test")
def llm_test():
    """Test the saved LLM configuration."""
    from .ai.client import LLMClient

    cfg = load_llm_config()
    if not cfg:
        typer.echo("No LLM configured; run `onyourbox-review llm setup`.", err=True)
        raise typer.Exit(1)
    client = LLMClient(cfg, default_home() / "llm_cache.sqlite3")
    _llm_test(client)
    client.close()


def _llm_test(client) -> None:
    import time

    cfg = client.cfg
    info = client.model_info(cfg.model)
    typer.echo(f"Chat model: {cfg.model}  " + " ".join(f"{k}={v}" for k, v in info.items() if k != "id" and v))
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}, "word": {"type": "string"}},
              "required": ["ok", "word"], "additionalProperties": False}
    t0 = time.time()
    r = client.chat_json("llm_test", f"probe-{time.time()}", "Reply in JSON.", 'Set ok to true and word to "ready".', schema, 50)
    typer.echo(f"  structured output: {'ok' if r.get('ok') is True else r}  ({time.time() - t0:.1f} s)")
    if cfg.embed_model:
        v = client.embed(["The gut microbiome influences cognition.", "Microbiomul intestinal influențează cogniția.",
                          "Interest rates rose last quarter."])
        typer.echo(f"Embedding model: {cfg.embed_model}  dims={v.shape[1]}  "
                   f"EN-RO same meaning {float(v[0] @ v[1]):.2f} vs unrelated {float(v[0] @ v[2]):.2f}")
    else:
        typer.echo("Embedding model: none (paraphrase/translation detection off, source search lexical only)")


@llm_app.command("show")
def llm_show():
    """Show the saved LLM configuration."""
    cfg = load_llm_config()
    typer.echo(cfg.model_dump_json(indent=2, exclude={"api_key"}) if cfg else "No LLM configured.")


@library_app.command("list")
def library_list(library: Optional[Path] = typer.Option(None, "--library")):
    """List indexed sources."""
    from .library.store import SourceLibrary

    lib = SourceLibrary(library or default_home() / "library")
    try:
        for s in lib.all():
            origin = "prior" if s.is_prior else s.origin
            typer.echo(f"{s.sha[:12]}  {origin:8} {s.n_pages:>3}p  {(lib.primary_doi(s) or ''):40.40}  {s.original_name}")
    finally:
        lib.close()


@library_app.command("add")
def library_add(folder: Path = typer.Argument(..., exists=True), library: Optional[Path] = typer.Option(None, "--library")):
    """Index the sources in a folder (PDF, Word, saved web pages, text) into the library."""
    from .library.store import SourceLibrary
    from .review.pipeline import _source_files

    lib = SourceLibrary(library or default_home() / "library")
    for p in [folder] if folder.is_file() else _source_files(folder):
        rec = lib.add_file(p)
        typer.echo(f"{rec.sha[:12]}  {rec.n_pages:>3}p  {p.name}")


def main():  # pragma: no cover
    app()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
