"""Local app server: JSON API + Server-Sent Events + the web UI.

Listens on 127.0.0.1 only, on a free port, and every API/file request needs the per-session token
(header ``X-Token`` or ``?token=``). The Host header is checked against the bound address, which
blocks DNS-rebinding pages. Reviews run one at a time in a worker thread; progress is streamed to
the UI. Results live in ``~/.onyourbox-review/runs/<id>/`` (report.html, run.json, annotated copy).

Only the standard library is used, so the engine keeps its small dependency set.
"""

from __future__ import annotations

import json
import mimetypes
import os
import platform
import queue
import re
import secrets
import signal
import shutil
import tempfile
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import __version__
from .config import LLMConfig, default_home, load_llm_config, save_llm_config
from .fetch.paper import PaperLinkError, is_link, label as link_label, normalise
from .local import store
from .local.catalog import BY_ID, CHAT, EMBED
from .service import AI_TASKS, OptionsError, ReviewOptions, build_config, list_profiles, review

EMBED_HINTS = ("embed", "bge", "e5-", "gte", "nomic", "minilm", "mpnet", "arctic")
NOT_CHAT = ("whisper", "tts", "phonon")


class Cancelled(BaseException):
    """Raised from the progress callback; BaseException so that no ``except Exception`` swallows it."""


def paper_name(paper: str) -> str:
    return link_label(paper) if is_link(paper) else Path(paper).name


# ---- runs -----------------------------------------------------------------------------------------
class Run:
    def __init__(self, rid: str, folder: Path, options: ReviewOptions, meta: dict | None = None):
        self.id, self.dir, self.options = rid, folder, options
        m = meta or {}
        self.status: str = m.get("status", "queued")
        self.created: float = m.get("created", time.time())
        self.started: float | None = m.get("started")
        self.finished: float | None = m.get("finished")
        self.summary: dict | None = m.get("summary")
        self.error: str | None = m.get("error")
        self.events: list[dict] = m.get("log", [])
        self.cancel = threading.Event()
        self.cond = threading.Condition()

    def emit(self, kind: str, **data):
        with self.cond:
            self.events.append({"i": len(self.events), "t": round(time.time(), 2), "kind": kind, **data})
            self.cond.notify_all()

    def to_dict(self, log: bool = False) -> dict:
        d = {"id": self.id, "status": self.status, "created": self.created, "started": self.started,
             "finished": self.finished, "paper": self.options.paper, "paper_name": paper_name(self.options.paper),
             "options": self.options.model_dump(), "summary": self.summary, "error": self.error, "dir": str(self.dir)}
        if log:
            d["log"] = self.events
        return d

    def save(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "meta.json").write_text(json.dumps(self.to_dict(log=True), indent=2), encoding="utf-8")


class Runs:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.runs: dict[str, Run] = {}
        self.q: queue.Queue[Run] = queue.Queue()
        self.lock = threading.Lock()
        for meta in sorted(root.glob("*/meta.json")):
            try:
                m = json.loads(meta.read_text(encoding="utf-8"))
                r = Run(m["id"], meta.parent, ReviewOptions.model_validate(m["options"]), m)
            except Exception:  # noqa: BLE001 - a damaged entry must not stop the app
                continue
            if r.status in ("queued", "running"):  # the app was closed during the run
                r.status, r.error = "failed", "Interrupted (the app was closed during the review)."
            view = r.dir / "author-view" / "summary.json"
            if r.summary and view.is_file():
                r.summary.update(json.loads(view.read_bytes()))
            if r.summary and "groups" not in r.summary and (r.dir / "run.json").is_file():
                try:  # checks made before the Fix / Check / Optional grouping: count once from run.json
                    from .report.labels import group_counts

                    data = json.loads((r.dir / "run.json").read_text(encoding="utf-8"))
                    r.summary["groups"] = group_counts(data.get("findings") or [])
                except Exception:  # noqa: BLE001
                    pass
            self.runs[r.id] = r
        threading.Thread(target=self._worker, daemon=True, name="review-worker").start()

    def import_review(self, data: bytes) -> Run:
        from .report.portable import restore

        folder = Path(tempfile.mkdtemp(prefix=time.strftime("%Y%m%d-%H%M%S-import-"), dir=self.root)).resolve()
        try:
            summary, profile = restore(data, folder)
            if profile not in {p["id"] for p in list_profiles()}:
                profile = "generic"
            options = ReviewOptions(paper=summary["paper"], profile=profile, privacy=0, ai=False)
            run = Run(folder.name, folder, options)
            run.status, run.finished, run.summary = "done", time.time(), summary
            run.save()
            with self.lock:
                self.runs[run.id] = run
            return run
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise

    def submit(self, o: ReviewOptions) -> Run:
        build_config(o)  # validate options now: errors go back to the UI immediately
        stem = re.sub(r"[^\w.-]+", "-", Path(paper_name(o.paper)).stem)[:40].strip("-") or "paper"
        rid = time.strftime("%Y%m%d-%H%M%S") + "-" + stem
        with self.lock:
            n = 2
            base = rid
            while rid in self.runs or (self.root / rid).exists():
                rid, n = f"{base}-{n}", n + 1
            r = Run(rid, self.root / rid, o)
            self.runs[rid] = r
        r.save()
        r.emit("status", status="queued")
        self.q.put(r)
        return r

    def get(self, rid: str) -> Run | None:
        return self.runs.get(rid)

    def all(self) -> list[Run]:
        return sorted(self.runs.values(), key=lambda r: r.created, reverse=True)

    def delete(self, rid: str) -> bool:
        r = self.runs.get(rid)
        if not r or r.status in ("queued", "running"):
            return False
        import shutil

        shutil.rmtree(r.dir, ignore_errors=True)
        del self.runs[rid]
        return True

    def _worker(self):
        while True:
            r = self.q.get()
            if r.cancel.is_set():
                r.status, r.finished = "cancelled", time.time()
                r.emit("status", status=r.status)
                r.save()
                continue
            r.status, r.started = "running", time.time()
            r.emit("status", status="running")
            r.save()

            def progress(msg: str, r=r):
                if r.cancel.is_set():
                    raise Cancelled()
                r.emit("log", message=msg)

            try:
                r.summary = review(r.options, r.dir, progress=progress)
                r.status = "done"
            except Cancelled:
                r.status = "cancelled"
            except Exception as e:  # noqa: BLE001
                r.status, r.error = "failed", f"{type(e).__name__}: {e}"
                r.emit("log", message="Error: " + r.error, detail=traceback.format_exc()[-2000:])
            r.finished = time.time()
            r.emit("status", status=r.status, summary=r.summary, error=r.error)
            r.save()


# ---- helpers ----------------------------------------------------------------------------------------
def _is_embed(model_id: str) -> bool:
    return any(h in model_id.lower() for h in EMBED_HINTS)


# files the app may open with their default application; anything else (apps, scripts) is only revealed in Finder
_OPENABLE = {".pdf", ".docx", ".doc", ".html", ".htm", ".json", ".md", ".txt", ".csv", ".xlsx"}


def open_path(path: str, reveal: bool = False):
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(path)
    if not reveal and not p.is_dir() and p.suffix.lower() not in _OPENABLE:
        reveal = True
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(p)] if reveal else ["open", str(p)])
    elif sys.platform.startswith("win"):
        if reveal:
            subprocess.Popen(["explorer", "/select,", str(p)])
        else:
            os.startfile(str(p))  # type: ignore[attr-defined]  # noqa: S606
    else:
        subprocess.Popen(["xdg-open", str(p.parent if reveal else p)])


def open_url(url: str):
    """Open a link in the default browser (the desktop window cannot open new tabs)."""
    if sys.platform == "darwin":
        subprocess.Popen(["open", url])  # noqa: S603,S607
    else:
        import webbrowser

        webbrowser.open(url)


_UTI = {"docx": "org.openxmlformats.wordprocessingml.document", "pdf": "com.adobe.pdf"}


def pick(kind: str, prompt: str, types: list[str] | None = None) -> str | None:
    """Native file/folder dialog. macOS via AppleScript; elsewhere returns None (the UI asks for a path)."""
    if sys.platform != "darwin":
        return None
    # the prompt is passed as an argument, never spliced into the script; only known file types are allowed
    if kind == "folder":
        script = "on run argv\nreturn POSIX path of (choose folder with prompt (item 1 of argv))\nend run"
    else:
        utis = ", ".join(f'"{_UTI[t]}"' for t in (types or []) if t in _UTI)
        script = ("on run argv\nreturn POSIX path of (choose file with prompt (item 1 of argv)"
                  + (f" of type {{{utis}}}" if utis else "") + ")\nend run")
    r = subprocess.run(["osascript", "-e", script, str(prompt)[:200]], capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        return None  # cancelled
    out = r.stdout.strip()
    return out.rstrip("/") if kind == "folder" and len(out) > 1 else out


def llm_models(cfg: LLMConfig) -> dict:
    from .ai.client import LLMClient

    client = LLMClient(cfg, default_home() / "llm_cache.sqlite3")
    try:
        ids = client.models()
    finally:
        client.close()
    chat = [m for m in ids if not _is_embed(m) and not any(x in m.lower() for x in NOT_CHAT)]
    emb = [m for m in ids if _is_embed(m)]
    return {"models": ids, "chat": chat, "embed": emb,
            "suggested_embed": next((m for m in emb if "bge-m3" in m), emb[0] if emb else "")}


def llm_test(cfg: LLMConfig) -> dict:
    from .ai.client import LLMClient

    client = LLMClient(cfg, default_home() / "llm_cache.sqlite3", use_cache=False)
    out: dict = {"chat": None, "embed": None}
    try:
        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}, "word": {"type": "string"}},
                  "required": ["ok", "word"], "additionalProperties": False}
        t0 = time.time()
        try:
            r = client.chat_json("llm_test", "app-test", "Reply in JSON.", 'Set ok to true and word to "ready".', schema, 50)
            out["chat"] = {"ok": r.get("ok") is True, "seconds": round(time.time() - t0, 1), "info": client.model_info(cfg.model)}
        except Exception as e:  # noqa: BLE001
            out["chat"] = {"ok": False, "error": str(e)[:300]}
        if cfg.embed_model:
            try:
                v = client.embed(["The gut microbiome influences cognition.", "Microbiomul intestinal influențează cogniția.",
                                  "Interest rates rose last quarter."])
                out["embed"] = {"ok": True, "dims": int(v.shape[1]), "same_meaning": round(float(v[0] @ v[1]), 2),
                                "unrelated": round(float(v[0] @ v[2]), 2)}
            except Exception as e:  # noqa: BLE001
                out["embed"] = {"ok": False, "error": str(e)[:300]}
    finally:
        client.close()
    return out


def _ui_file(name: str) -> bytes | None:
    if not re.fullmatch(r"[\w.-]+", name):
        return None
    f = resources.files("review_engine").joinpath("ui").joinpath(name)
    return f.read_bytes() if f.is_file() else None


# ---- HTTP -----------------------------------------------------------------------------------------
class App:
    def __init__(self, token: str, runs: Runs):
        self.token, self.runs = token, runs
        self.allowed_hosts: set[str] = set()
        self.downloads = Downloads()


def make_handler(app: App):
    class H(BaseHTTPRequestHandler):
        server_version = "onyourbox-review"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # quiet
            pass

        # -- plumbing
        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def json(self, data, code: int = 200):
            self._send(code, json.dumps(data, default=str).encode(), "application/json; charset=utf-8")

        def err(self, code: int, msg: str):
            self.json({"error": msg}, code)

        def body(self) -> dict:
            raw = getattr(self, "_raw", b"")
            return json.loads(raw.decode("utf-8")) if raw else {}

        def authorized(self, qs: dict) -> bool:
            tok = self.headers.get("X-Token") or (qs.get("token") or [""])[0]
            return secrets.compare_digest(tok, app.token)

        def host_ok(self) -> bool:
            return (self.headers.get("Host") or "") in app.allowed_hosts

        def route(self, method: str):
            # always consume the request body, so a handler that ignores it can't break a kept-alive connection
            n = int(self.headers.get("Content-Length") or 0)
            limit = 1 << 20
            if method == "POST" and self.path == "/api/import" and self.host_ok() and self.authorized({}):
                from .report.portable import LIMIT
                limit = LIMIT
            if n > limit:
                self.close_connection = True
                return self.err(413, "request too large")
            self._raw = self.rfile.read(n) if n > 0 else b""
            u = urlparse(self.path)
            qs = parse_qs(u.query)
            path = u.path
            if not self.host_ok():
                return self.err(403, "bad host")
            if method == "GET" and path.startswith("/ui/"):
                data = _ui_file(path[4:])
                if data is None:
                    return self.err(404, "not found")
                ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
                if ctype.startswith("text/") or ctype.endswith("javascript"):
                    ctype += "; charset=utf-8"
                return self._send(200, data, ctype)
            if not self.authorized(qs):
                return self.err(401, "missing or wrong token")
            try:
                if method == "GET" and path in ("/", "/index.html"):
                    return self._send(200, _ui_file("index.html") or b"", "text/html; charset=utf-8",
                                      {"Content-Security-Policy": "default-src 'self'; img-src 'self' data:; "
                                       "style-src 'self' 'unsafe-inline'; frame-src 'self'; connect-src 'self'"})
                if path.startswith("/runs/") and method == "GET":
                    return self.run_file(path)
                if path.startswith("/library/") and method == "GET":
                    return self.library_file(path)
                if path.startswith("/api/"):
                    return self.api(method, path[5:], qs)
                return self.err(404, "not found")
            except OptionsError as e:
                return self.err(400, str(e))
            except (json.JSONDecodeError, ValueError) as e:
                return self.err(400, str(e))
            except FileNotFoundError as e:
                return self.err(404, f"not found: {e}")
            except BrokenPipeError:
                return None
            except Exception as e:  # noqa: BLE001
                return self.err(500, f"{type(e).__name__}: {e}")

        def do_GET(self):  # noqa: N802
            self.route("GET")

        def do_POST(self):  # noqa: N802
            self.route("POST")

        def do_PUT(self):  # noqa: N802
            self.route("PUT")

        def do_DELETE(self):  # noqa: N802
            self.route("DELETE")

        # -- files of a run
        def run_file(self, path: str):
            parts = path.split("/")
            if len(parts) != 4:
                return self.err(404, "not found")
            r = app.runs.get(parts[2])
            name = parts[3]
            if not r or not re.fullmatch(r"[\w .()+-]+\.(html|json|docx|pdf)", name):
                return self.err(404, "not found")
            f = r.dir / name
            if name == "report.html":
                _refresh_report(r.dir, Path(r.options.library) if r.options.library else None)
            if not f.is_file():
                return self.err(404, "not found")
            ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
            if name.endswith((".html", ".json")):
                ctype += "; charset=utf-8"
            return self._send(200, f.read_bytes(), ctype)

        def library_file(self, path: str):
            m = re.fullmatch(r"/library/([0-9a-f]{64})\.pdf", path)
            f = default_home() / "library" / "files" / f"{m.group(1)}.pdf" if m else None
            if not f or not f.is_file():
                return self.err(404, "not found")
            return self._send(200, f.read_bytes(), "application/pdf")

        # -- API
        def api(self, method: str, path: str, qs: dict):
            seg = path.strip("/").split("/")
            if method == "GET" and seg == ["status"]:
                return self.json({"version": __version__, "home": str(default_home()), "platform": sys.platform,
                                  "python": platform.python_version(), "profiles": list_profiles(),
                                  "llm": _llm_public(effective_llm()), "ai_tasks": sorted(AI_TASKS),
                                  "auto_update": not (app.runs.root.parent / "no-update-check").exists(),
                                  "desktop_version": os.getenv("ONYOURBOX_DESKTOP_VERSION"),
                                  "native_dialogs": sys.platform == "darwin"})
            if method == "GET" and seg == ["library"]:
                from .library.store import SourceLibrary

                library = SourceLibrary(default_home() / "library")
                try:
                    return self.json([{"id": s.sha, "name": s.original_name, "title": s.title, "words": s.n_words}
                                      for s in reversed(library.all()) if not s.is_prior])
                finally:
                    library.close()
            if method == "POST" and seg == ["desktop-update"]:
                if not os.getenv("ONYOURBOX_DESKTOP_VERSION"):
                    return self.err(404, "Updates require the desktop app.")
                body = self.body()
                if "automatic" in body:
                    flag = app.runs.root.parent / "no-update-check"
                    if body["automatic"]:
                        flag.unlink(missing_ok=True)
                    else:
                        flag.touch()
                    return self.json({"ok": True})
                install = body.get("install") is True
                if install and (any(r.status in ("running", "queued") for r in app.runs.all())
                                or (app.downloads.state or {}).get("status") == "running"):
                    return self.err(409, "Wait for reviews and downloads to finish before updating.")
                print("ONYOURBOX_INSTALL_UPDATE" if install else "ONYOURBOX_CHECK_UPDATE", flush=True)
                return self.json({"ok": True})
            if method == "POST" and seg == ["import"]:
                return self.json(app.runs.import_review(self._raw).to_dict(), 201)
            if seg[0] == "llm":
                return self.api_llm(method, seg[1:])
            if seg[0] == "ai":
                return self.api_ai(method, seg[1:])
            if method == "POST" and seg == ["pick"]:
                b = self.body()
                return self.json({"path": pick(b.get("kind", "file"), b.get("prompt", "Choose"), b.get("types"))})
            if method == "POST" and seg == ["open"]:
                b = self.body()
                open_path(b["path"], bool(b.get("reveal")))
                return self.json({"ok": True})
            if method == "POST" and seg == ["open-url"]:
                url = str(self.body().get("url") or "")
                if not re.match(r"https?://", url):
                    return self.err(400, "only http(s) links can be opened")
                open_url(url)
                return self.json({"ok": True})
            if seg[0] == "runs":
                return self.api_runs(method, seg[1:], qs)
            return self.err(404, "unknown endpoint")

        def api_llm(self, method: str, seg: list[str]):
            if method == "GET" and not seg:
                return self.json(_llm_public(effective_llm()))
            if method == "PUT" and not seg:
                cfg = _llm_from(self.body())
                save_llm_config(cfg)
                return self.json(_llm_public(cfg))
            if method == "POST" and seg == ["models"]:
                cfg = _llm_from(self.body())
                try:
                    return self.json(llm_models(cfg))
                except Exception as e:  # noqa: BLE001
                    return self.err(502, f"Cannot reach {cfg.base_url}: {e}")
            if method == "POST" and seg == ["test"]:
                return self.json(llm_test(_llm_from(self.body())))
            return self.err(404, "unknown endpoint")

        def api_ai(self, method: str, seg: list[str]):
            """Built-in models: what this computer has and needs, downloads, choosing one."""
            if method == "GET" and not seg:
                return self.json(ai_status(app.downloads))
            if method == "POST" and seg == ["download"]:
                mid = str(self.body().get("id") or "")
                if mid not in BY_ID or BY_ID[mid].kind != "chat":
                    return self.err(400, "unknown model")
                app.downloads.start(mid)
                return self.json(ai_status(app.downloads))
            if method == "POST" and seg == ["cancel"]:
                app.downloads.cancel.set()
                return self.json({"ok": True})
            if method == "POST" and seg == ["use"]:
                mid = str(self.body().get("id") or "")
                if mid and (mid not in BY_ID or BY_ID[mid].kind != "chat"):
                    return self.err(400, "unknown model")
                if mid and not (store.find(mid) and store.find(EMBED.id)):
                    return self.err(409, "download the model first")
                save_llm_config(LLMConfig(source="builtin", model=mid, embed_model=EMBED.id))
                return self.json(ai_status(app.downloads))
            if method == "POST" and seg == ["remove"]:
                mid = str(self.body().get("id") or "")
                if mid not in BY_ID:
                    return self.err(400, "unknown model")
                dl = app.downloads.state
                if dl and dl["status"] == "running":
                    return self.err(409, "wait for the download to finish or cancel it")
                cur = effective_llm()
                if cur.source == "builtin" and cur.model == mid:
                    save_llm_config(LLMConfig(source="builtin", model="", embed_model=EMBED.id))
                store.remove(mid)
                return self.json(ai_status(app.downloads))
            return self.err(404, "unknown endpoint")

        def api_runs(self, method: str, seg: list[str], qs: dict):
            if not seg:
                if method == "GET":
                    return self.json([r.to_dict() for r in app.runs.all()])
                if method == "POST":
                    o = ReviewOptions.model_validate(self.body())
                    if is_link(o.paper):
                        try:
                            normalise(o.paper)
                        except PaperLinkError as e:
                            return self.err(400, str(e))
                    elif not Path(o.paper).is_file():
                        return self.err(400, f"Paper not found: {o.paper}")
                    elif Path(o.paper).suffix.lower() not in (".docx", ".pdf"):
                        return self.err(400, "The paper must be a .docx or .pdf file.")
                    for label, d in (("Sources folder", o.sources), ("Earlier works folder", o.prior)):
                        if d and not Path(d).is_dir():
                            return self.err(400, f"{label} not found: {d}")
                    r = app.runs.submit(o)
                    return self.json(r.to_dict(), 201)
            r = app.runs.get(seg[0])
            if not r:
                return self.err(404, "no such run")
            if len(seg) == 1:
                if method == "GET":
                    return self.json(r.to_dict(log=True))
                if method == "DELETE":
                    return self.json({"ok": app.runs.delete(r.id)})
            if len(seg) == 2 and seg[1] == "manuscript" and method == "GET":
                if r.status != "done":
                    return self.err(400, "The review is not finished.")
                from .report.editorial import editorial_context
                from .report.labels import finding_filters, review_filters
                from .review.researcher import saved_view

                result = saved_view(r.dir)
                findings = [dict(f.model_dump(mode="json"), filters=keys)
                            for f in result.findings if (keys := finding_filters(f))]
                return self.json({"document": result.document.model_dump(mode="json"),
                                  "findings": findings, "filters": review_filters(result.findings),
                                  "references": result.references, "context": editorial_context(result)})
            if len(seg) == 2 and seg[1] == "revisions" and method in ("GET", "POST"):
                if r.status != "done":
                    return self.err(400, "The review is not finished.")
                from .output.revisions import revisions

                request = self.body() if method == "POST" else None
                if request and request.get("action") in ("accept", "answer", "approve"):
                    from .review.researcher import saved_view

                    if not any(f.id == request.get("id") for f in saved_view(r.dir).findings):
                        return self.err(400, "This suggestion has been withdrawn.")
                return self.json(revisions(r.dir, request))
            if len(seg) == 2 and seg[1] == "portable" and method == "POST":
                if r.status != "done":
                    return self.err(400, "The review is not finished.")
                from .report.portable import export_portable
                return self.json(export_portable(r.dir, r.options.library))
            if len(seg) == 2 and seg[1] == "export" and method in ("GET", "POST"):
                if r.status != "done" or not (r.dir / "run.json").is_file():
                    return self.err(400, "The review is not finished.")
                from .report.export import export_run, share_counts
                if method == "GET":  # what a shared archive would contain
                    return self.json(share_counts(r.dir))
                return self.json(export_run(r.dir, include_sources=bool(self.body().get("sources", True))))
            if len(seg) == 2 and seg[1] == "cancel" and method == "POST":
                r.cancel.set()
                return self.json({"ok": True})
            if len(seg) == 2 and seg[1] == "events" and method == "GET":
                return self.events(r, int((qs.get("since") or ["0"])[0]))
            return self.err(404, "unknown endpoint")

        def events(self, r: Run, since: int):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            i = since
            try:
                while True:
                    with r.cond:
                        if i >= len(r.events):
                            r.cond.wait(timeout=15)
                        batch = r.events[i:]
                    for ev in batch:
                        self.wfile.write(f"data: {json.dumps(ev, default=str)}\n\n".encode())
                    i += len(batch)
                    if not batch:
                        self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
                    if r.status in ("done", "failed", "cancelled") and i >= len(r.events):
                        self.wfile.write(b"event: end\ndata: {}\n\n")
                        self.wfile.flush()
                        return
            except (BrokenPipeError, ConnectionResetError):
                return

    return H


# ---- built-in models ---------------------------------------------------------------------------------
class Downloads:
    """One download at a time (the chat model plus bge-m3 when missing), in a background thread."""

    def __init__(self):
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        self.state: dict | None = None  # {id, label, done, total, status: running|done|failed|cancelled, error}

    def start(self, model_id: str) -> None:
        with self.lock:
            if self.state and self.state["status"] == "running":
                return
            ids = [i for i in (EMBED.id, model_id) if not store.find(i)]
            total = sum(BY_ID[i].size for i in ids)
            self.state = {"id": model_id, "label": BY_ID[model_id].label, "done": 0, "total": total,
                          "status": "running", "error": None}
            self.cancel.clear()
        threading.Thread(target=self._run, args=(model_id, ids), daemon=True, name="model-download").start()

    def _run(self, model_id: str, ids: list[str]) -> None:
        st = self.state
        assert st is not None
        base = 0
        try:
            for i in ids:
                def prog(done: int, _total: int, base=base):
                    st["done"] = base + done
                store.download(i, prog, self.cancel)
                base += BY_ID[i].size
            st["done"], st["status"] = st["total"], "done"
            cur = load_llm_config()
            if cur is None or cur.source == "builtin":  # first setup: use the model right away
                save_llm_config(LLMConfig(source="builtin", model=model_id, embed_model=EMBED.id))
        except Exception as e:  # noqa: BLE001
            st["status"] = "cancelled" if self.cancel.is_set() else "failed"
            st["error"] = None if self.cancel.is_set() else str(e)[:300]


def effective_llm() -> LLMConfig:
    from .service import default_llm_config

    return load_llm_config() or default_llm_config()


def ai_status(downloads: Downloads) -> dict:
    from .local.hardware import info, recommended
    from .local.runtime import server_binary

    hw = info()
    rec = recommended()
    cur = effective_llm()
    models = []
    for m in CHAT:
        f = store.find(m.id)
        models.append({"id": m.id, "label": m.label, "size": m.size, "min_ram_gb": m.min_ram_gb, "ram_gb": m.ram_gb,
                       "note": m.note, "licence": m.licence, "found": f.where if f else None,
                       "removable": bool(f and f.where == "OnYourBox Paper Review"), "fits": hw["ram_gb"] >= m.min_ram_gb})
    emb = store.find(EMBED.id)
    return {"hardware": hw, "recommended": rec.id if rec else None, "runtime": server_binary() is not None,
            "source": cur.source, "model": cur.model if cur.source == "builtin" else None,
            "server_model": cur.model if cur.source == "server" else None,
            "embed": {"found": emb.where if emb else None, "size": EMBED.size}, "models": models,
            "download": downloads.state}


def _llm_public(cfg: LLMConfig | None) -> dict | None:
    return cfg.model_dump(exclude={"api_key", "use_cache"}) | {"has_api_key": cfg.api_key not in ("", "local")} if cfg else None


def _llm_from(b: dict) -> LLMConfig:
    cur = load_llm_config() or LLMConfig()
    data = cur.model_dump()
    data["source"] = "server"  # this form is the "own server" settings
    for k, v in b.items():
        if k in data and k != "use_cache" and v is not None:
            data[k] = v
    if not b.get("api_key"):
        data["api_key"] = cur.api_key  # the UI never receives the key; empty means "keep"
    return LLMConfig.model_validate(data)


def _refresh_report(run_dir: Path, library_dir: Path | None = None) -> None:
    """Re-render a stored report when the report code is newer, so past checks get the current layout."""
    from .report import html as report_html

    report, data = run_dir / "report.html", run_dir / "run.json"
    if not (report.is_file() and data.is_file()):
        return
    code = Path(report_html.__file__).parent
    newest = max(p.stat().st_mtime for p in [*code.glob("*.py"), *code.glob("templates/*")])
    if report.stat().st_mtime >= newest:
        return
    try:
        from .review.pipeline import RunResult

        result = RunResult.model_validate_json(data.read_text(encoding="utf-8"))
        tmp = run_dir / "report.html.part"
        state = run_dir / "accepted.json"
        report_html.write_report(result, tmp, library_dir, accepted=json.loads(state.read_bytes()) if state.exists() else [])
        tmp.replace(report)
    except Exception:  # noqa: BLE001 - an old run that no longer parses keeps its original report
        return


def serve(host: str = "127.0.0.1", port: int = 0, token: str | None = None, open_browser: bool = False,
          runs_dir: Path | None = None) -> None:
    from .local import runtime

    runtime.reap_stale()  # built-in AI left running by an engine that was killed
    token = token or secrets.token_urlsafe(24)
    app = App(token, Runs(runs_dir or default_home() / "runs"))
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    httpd.daemon_threads = True
    real_port = httpd.server_address[1]
    app.allowed_hosts = {f"{h}:{real_port}" for h in (host, "127.0.0.1", "localhost")}
    url = f"http://127.0.0.1:{real_port}/?token={token}"
    print(f"ONYOURBOX_REVIEW_READY {url}", flush=True)
    if open_browser:
        import webbrowser

        webbrowser.open(url)
    # the desktop shell keeps our stdin open; when it goes away (crash, force quit), stop too
    if (os.environ.get("ONYOURBOX_REVIEW_PARENT_STDIN") or os.environ.get("TANDEM_REVIEW_PARENT_STDIN")) == "1":
        def watch():
            try:
                while sys.stdin.read(1):
                    pass
            finally:
                runtime.stop_all()
                os._exit(0)
        threading.Thread(target=watch, daemon=True).start()

    def on_term(_sig, _frame):
        runtime.stop_all()
        os._exit(0)

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, on_term)
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        runtime.stop_all()
        httpd.server_close()
