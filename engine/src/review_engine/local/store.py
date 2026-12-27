"""Model files: where they are, and downloading them.

A model the user already has is used in place, never copied: our own folder (``~/.onyourbox-review/models``),
LM Studio's model folders (same file name and size as the catalog entry) and Ollama's blob store (same
sha256, or a model Ollama lists under one of the catalog entry's names).

Downloads are the only network access outside the review's network module: one GET per file, from
huggingface.co, started by the user. Nothing about the user or their papers is sent. Files are written to
``<name>.part`` (resumed after an interruption) and only renamed once their sha256 matches the catalog.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

from .. import __version__
from ..config import default_home
from .catalog import BY_ID, ModelFile

CHUNK = 1 << 20


class DownloadError(RuntimeError):
    pass


@dataclass
class Found:
    path: Path
    where: str  # "OnYourBox Paper Review" | "LM Studio" | "Ollama"
    exact: bool  # the very file the catalog pins (sha256 / name+size); else the same model in another build


def models_dir() -> Path:
    return default_home() / "models"


def _lmstudio_dirs() -> list[Path]:
    home = Path.home()
    dirs = [home / ".lmstudio" / "models", home / ".cache" / "lm-studio" / "models"]
    try:  # a custom models folder chosen in LM Studio's settings
        s = json.loads((home / ".lmstudio" / "settings.json").read_text(encoding="utf-8"))
        for key in ("downloadsFolder", "modelsFolder"):
            if isinstance(s.get(key), str):
                dirs.insert(0, Path(s[key]).expanduser())
    except (OSError, ValueError):
        pass
    return [d for d in dict.fromkeys(dirs) if d.is_dir()]


def _ollama_dir() -> Path:
    return Path(os.environ.get("OLLAMA_MODELS") or Path.home() / ".ollama" / "models")


def _in_lmstudio(m: ModelFile) -> Found | None:
    for d in _lmstudio_dirs():
        for p in d.glob(f"*/*/{m.file}"):
            try:
                if p.stat().st_size == m.size:
                    return Found(p, "LM Studio", True)
            except OSError:
                continue
    return None


def _in_ollama(m: ModelFile) -> Found | None:
    root = _ollama_dir()
    blob = root / "blobs" / f"sha256-{m.sha256}"
    if blob.is_file():
        return Found(blob, "Ollama", True)
    lib = root / "manifests" / "registry.ollama.ai" / "library"
    for name in m.ollama:
        repo, _, tag = name.partition(":")
        mf = lib / repo / (tag or "latest")
        try:
            layers = json.loads(mf.read_text(encoding="utf-8")).get("layers", [])
        except (OSError, ValueError):
            continue
        for layer in layers:
            if layer.get("mediaType") == "application/vnd.ollama.image.model":
                p = root / "blobs" / str(layer.get("digest", "")).replace(":", "-")
                if p.is_file():
                    return Found(p, "Ollama", False)
    return None


def find(model_id: str) -> Found | None:
    m = BY_ID[model_id]
    own = models_dir() / m.file
    if own.is_file() and own.stat().st_size == m.size:
        return Found(own, "OnYourBox Paper Review", True)
    return _in_lmstudio(m) or _in_ollama(m)


def _sha256(path: Path, h=None):
    h = h or hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h


def download(model_id: str, progress: Callable[[int, int], None] = lambda _d, _t: None,
             cancel: threading.Event | None = None) -> Path:
    """Download one catalog file into ``models_dir()``; returns its path. Resumes a partial download."""
    m = BY_ID[model_id]
    dest_dir = models_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest, part = dest_dir / m.file, dest_dir / (m.file + ".part")
    if dest.is_file() and dest.stat().st_size == m.size:
        return dest
    have = part.stat().st_size if part.is_file() else 0
    if have > m.size:
        part.unlink()
        have = 0
    free = shutil.disk_usage(dest_dir).free
    if free < (m.size - have) + 512 * 2**20:
        raise DownloadError(f"Not enough disk space: {m.label} needs {(m.size - have) / 2**30:.1f} GB, "
                            f"{free / 2**30:.1f} GB free.")
    h = _sha256(part) if have else hashlib.sha256()
    headers = {"User-Agent": f"onyourbox-review/{__version__} (open-source local paper checker)"}
    if have:
        headers["Range"] = f"bytes={have}-"
    progress(have, m.size)
    with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(60, read=120)) as c:
        with c.stream("GET", m.url, headers=headers) as r:
            if r.status_code == 200 and have:  # server ignored the range: start over
                have, h = 0, hashlib.sha256()
                part.unlink(missing_ok=True)
            elif r.status_code not in (200, 206):
                raise DownloadError(f"Download failed ({r.status_code}) for {m.file}.")
            with part.open("ab") as f:
                for chunk in r.iter_bytes(CHUNK):
                    if cancel is not None and cancel.is_set():
                        raise DownloadError("cancelled")
                    f.write(chunk)
                    h.update(chunk)
                    have += len(chunk)
                    if have > m.size:
                        raise DownloadError(f"{m.file} is larger than expected; download stopped.")
                    progress(have, m.size)
    if have != m.size or h.hexdigest() != m.sha256:
        part.unlink(missing_ok=True)
        raise DownloadError(f"{m.file} did not match its checksum and was discarded. Please try again.")
    part.replace(dest)
    return dest


def remove(model_id: str) -> bool:
    """Delete a model from our own folder (never from LM Studio's or Ollama's)."""
    m = BY_ID[model_id]
    removed = False
    for p in (models_dir() / m.file, models_dir() / (m.file + ".part")):
        if p.is_file():
            p.unlink()
            removed = True
    return removed
