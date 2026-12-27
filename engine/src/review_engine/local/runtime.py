"""Run the built-in models with llama.cpp's ``llama-server`` for the duration of a review.

Two servers on free 127.0.0.1 ports: one for the chat model, one for the embedding model (bge-m3). They start
when a review needs them and stop when it ends, so the memory is free again while the app is idle.
The engine talks to them through the same OpenAI-compatible client as to any other server.
"""

from __future__ import annotations

import os
import shutil
import socket
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

import httpx

from ..config import LLMConfig, default_home
from . import store
from .catalog import BY_ID, EMBED

CTX_PER_SLOT = 8192  # matches LLMConfig.context_tokens


class RuntimeMissing(RuntimeError):
    pass


def server_binary() -> Path | None:
    """llama-server: ONYOURBOX_REVIEW_LLAMA_SERVER, next to the frozen engine (app bundle), or on PATH (development)."""
    exe = "llama-server.exe" if sys.platform == "win32" else "llama-server"
    env = (os.environ.get("ONYOURBOX_REVIEW_LLAMA_SERVER") or os.environ.get("TANDEM_REVIEW_LLAMA_SERVER"))
    candidates = [Path(env)] if env else []
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
        candidates += [base / "llama" / exe, base.parent / "llama" / exe]
    which = shutil.which(exe)
    if which:
        candidates.append(Path(which))
    return next((p for p in candidates if p.is_file() and os.access(p, os.X_OK)), None)


_LIVE: set["Server"] = set()
_LOCK = threading.Lock()


def _pid_dir() -> Path:
    return default_home() / "run"


def stop_all() -> None:
    """Stop every built-in server this process started (app quitting, engine shutting down)."""
    with _LOCK:
        live = list(_LIVE)
    for s in live:
        s.stop()


def reap_stale() -> int:
    """Stop built-in servers left behind by an engine that was killed or crashed (their memory stays taken
    otherwise). Only processes we started and that are still llama-server are touched. Returns how many."""
    n = 0
    d = _pid_dir()
    for f in d.glob("llama-*.pid") if d.is_dir() else []:
        try:
            pid = int(f.read_text().split()[0])
        except (OSError, ValueError, IndexError):
            f.unlink(missing_ok=True)
            continue
        if pid != os.getpid() and _is_llama(pid):
            try:
                os.kill(pid, signal.SIGTERM)
                n += 1
            except OSError:
                pass
        f.unlink(missing_ok=True)
    return n


def _is_llama(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                             creationflags=subprocess.CREATE_NO_WINDOW).stdout  # type: ignore[attr-defined]
    else:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True).stdout
    return "llama-server" in out


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, model_path: Path, alias: str, embed: bool, parallel: int = 1):
        binary = server_binary()
        if binary is None:
            raise RuntimeMissing("The built-in AI runtime (llama-server) was not found.")
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}/v1"
        args = [str(binary), "-m", str(model_path), "--host", "127.0.0.1", "--port", str(self.port), "-a", alias,
                "-ngl", "99", "--no-webui"]
        if embed:
            args += ["--embeddings", "-c", str(CTX_PER_SLOT), "-b", str(CTX_PER_SLOT), "-ub", str(CTX_PER_SLOT)]
        else:
            args += ["-c", str(CTX_PER_SLOT * parallel), "-np", str(parallel), "--reasoning", "off"]
        log_dir = default_home() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        self.log = log_dir / f"llama-{alias}.log"
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0  # type: ignore[attr-defined]
        with self.log.open("wb") as log:
            self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                         creationflags=flags)
        _pid_dir().mkdir(parents=True, exist_ok=True)
        self.pidfile = _pid_dir() / f"llama-{self.proc.pid}.pid"
        self.pidfile.write_text(f"{self.proc.pid} {binary}\n")
        with _LOCK:
            _LIVE.add(self)

    def wait_ready(self, timeout: float = 180) -> None:
        end = time.time() + timeout
        while time.time() < end:
            if self.proc.poll() is not None:
                tail = self.log.read_text(errors="replace")[-600:] if self.log.exists() else ""
                raise RuntimeError(f"The built-in AI stopped while loading the model.\n{tail}")
            try:
                if httpx.get(self.url.removesuffix("/v1") + "/health", timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        self.stop()
        raise RuntimeError("The built-in AI did not start in time.")

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.pidfile.unlink(missing_ok=True)
        with _LOCK:
            _LIVE.discard(self)


def resolve(model_id: str) -> Path:
    found = store.find(model_id)
    if not found:
        raise RuntimeMissing(f"{BY_ID[model_id].label} is not downloaded yet. Open Settings to download it.")
    return found.path


@contextmanager
def serving(cfg: LLMConfig, progress: Callable[[str], None] = lambda _m: None) -> Iterator[LLMConfig]:
    """Start the built-in servers for ``cfg`` (source "builtin") and yield a config that points at them."""
    servers: list[Server] = []
    try:
        upd: dict = {"embed_model": EMBED.id}
        progress("Starting the built-in AI")
        emb = Server(resolve(EMBED.id), EMBED.id, embed=True)
        servers.append(emb)
        upd["embed_base_url"] = emb.url
        if cfg.model:
            m = BY_ID[cfg.model]
            chat = Server(resolve(m.id), m.id, embed=False, parallel=m.parallel)
            servers.append(chat)
            upd.update(base_url=chat.url, parallel=m.parallel, tier=m.tier)
        else:
            upd["base_url"] = emb.url
        for s in servers:
            s.wait_ready()
        yield cfg.model_copy(update=upd)
    finally:
        for s in servers:
            s.stop()
