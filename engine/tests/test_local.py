"""Built-in AI (recommendation, finding model files, config source), the AI endpoints and the safe export."""

from __future__ import annotations

import http.client
import json
from pathlib import Path

import pytest

from review_engine.local import catalog, hardware, store
from review_engine.local.catalog import BY_ID, CHAT, EMBED, ModelFile

from test_server import call, srv  # noqa: F401  (fixture)


@pytest.fixture()
def tiny(tmp_path, monkeypatch):
    """A catalog of small fake files, a fake home and no LM Studio / Ollama folders."""
    monkeypatch.setenv("ONYOURBOX_REVIEW_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OLLAMA_MODELS", str(tmp_path / "ollama"))
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "user")
    import hashlib

    data = b"GGUF fake model"
    fake = ModelFile(id="fake-4b", kind="chat", label="Fake 4B", repo="x/y", revision="r", file="Fake-4B-Q4.gguf",
                     size=len(data), sha256=hashlib.sha256(data).hexdigest(), licence="MIT", min_ram_gb=8,
                     ollama=("fake:4b",))
    monkeypatch.setitem(BY_ID, fake.id, fake)
    return fake, data


def test_recommendation_by_memory():
    assert hardware.recommended(4) is None  # no chat AI below 8 GB
    assert hardware.recommended(7.6).id == "qwen3.5-4b"  # an "8 GB" Mac reports a bit less
    assert hardware.recommended(16).id == "qwen3.5-9b"
    assert hardware.recommended(24).id == "qwen3.5-9b"
    assert hardware.recommended(64).id == "gemma-4-26b-a4b"
    assert all(m.licence == "Apache-2.0" for m in CHAT) and EMBED.licence == "MIT"
    assert all(len(m.sha256) == 64 and len(m.revision) == 40 for m in catalog.BY_ID.values())


def test_find_in_own_folder_lmstudio_and_ollama(tiny, tmp_path):
    fake, data = tiny
    assert store.find(fake.id) is None
    # LM Studio: <models>/<publisher>/<repo>/<file>, same size
    lm = tmp_path / "user" / ".lmstudio" / "models" / "pub" / "Fake-GGUF"
    lm.mkdir(parents=True)
    (lm / fake.file).write_bytes(b"short")
    assert store.find(fake.id) is None  # other size: not the same file
    (lm / fake.file).write_bytes(data)
    f = store.find(fake.id)
    assert f and f.where == "LM Studio" and f.exact
    (lm / fake.file).unlink()
    # Ollama: a manifest under one of the model's names
    blob = tmp_path / "ollama" / "blobs" / "sha256-abc"
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"other build")
    mf = tmp_path / "ollama" / "manifests" / "registry.ollama.ai" / "library" / "fake" / "4b"
    mf.parent.mkdir(parents=True)
    mf.write_text(json.dumps({"layers": [{"mediaType": "application/vnd.ollama.image.model", "digest": "sha256:abc"}]}))
    f = store.find(fake.id)
    assert f and f.where == "Ollama" and not f.exact
    # our own folder wins; remove() only touches our folder
    own = store.models_dir() / fake.file
    own.parent.mkdir(parents=True)
    own.write_bytes(data)
    assert store.find(fake.id).where == "OnYourBox Paper Review"
    assert store.remove(fake.id) and not own.exists() and blob.exists()


def test_download_checks_the_hash(tiny, monkeypatch):
    fake, data = tiny

    class Resp:
        status_code = 200

        def __init__(self, body):
            self.body = body

        def iter_bytes(self, _n):
            yield self.body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class Client:
        body = data

        def __init__(self, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def stream(self, _m, _url, headers):
            return Resp(Client.body)

    monkeypatch.setattr(store.httpx, "Client", Client)
    Client.body = b"GGUF fake modeL"  # same size, other content
    with pytest.raises(store.DownloadError):
        store.download(fake.id)
    assert not list(store.models_dir().iterdir())  # nothing half-written is kept
    Client.body = data
    assert store.download(fake.id).read_bytes() == data


def test_builtin_config_is_only_the_default(tiny, monkeypatch):
    from review_engine import service
    from review_engine.config import LLMConfig, save_llm_config

    monkeypatch.setattr("review_engine.local.runtime.server_binary", lambda: Path("/bin/true"))
    monkeypatch.setattr(store, "find", lambda mid: store.Found(Path("/x"), "LM Studio", True)
                        if mid in (EMBED.id, "qwen3.5-4b") else None)
    monkeypatch.setattr(hardware, "total_ram_gb", lambda: 16.0)
    d = service.default_llm_config()
    assert (d.source, d.model, d.embed_model) == ("builtin", "qwen3.5-4b", EMBED.id)  # 9B missing: the 4B found
    save_llm_config(LLMConfig(source="server", base_url="http://localhost:1234/v1", model="m"))
    o = service.ReviewOptions(paper="p.docx", ai=True)
    cfg, _ = service.build_config(o)
    assert cfg.llm.source == "server" and cfg.llm.model == "m"  # a saved choice wins


def test_ai_endpoints_and_body_handling(srv, monkeypatch):  # noqa: F811
    base, app = srv
    monkeypatch.setattr(store, "find", lambda mid: None)
    code, st = call(base, "/api/ai")
    assert code == 200 and {m["id"] for m in st["models"]} == {m.id for m in CHAT} and st["embed"]["found"] is None
    assert call(base, "/api/ai/use", "POST", {"id": "qwen3.5-9b"})[0] == 409  # not downloaded
    assert call(base, "/api/ai/download", "POST", {"id": "nope"})[0] == 400
    code, st = call(base, "/api/ai/use", "POST", {"id": ""})  # no AI
    assert code == 200 and st["source"] == "builtin" and st["model"] == ""
    # a handler that ignores the body must not break the next request on the same connection
    host, port = base.removeprefix("http://").split(":")
    c = http.client.HTTPConnection(host, int(port), timeout=10)
    hdr = {"X-Token": "tok", "Content-Type": "application/json"}
    for method, path, body in (("POST", "/api/ai/cancel", b'{"x": 1}'), ("GET", "/api/ai", None)):
        c.request(method, path, body=body, headers=hdr)
        r = c.getresponse()
        r.read()
        assert r.status == 200
    c.close()


def test_export_includes_only_openly_licensed_pdfs(tmp_path):
    from review_engine.report import export

    assert export.shareable({"origin": "fetched", "license": "cc by-nc-nd"})
    assert export.shareable({"origin": "fetched", "license": "CC0"})
    assert not export.shareable({"origin": "fetched", "license": None})  # licence unknown
    assert not export.shareable({"origin": "user", "license": "cc by"})  # the user's own copy
    assert not export.shareable({"origin": "fetched", "license": "implied-oa"})


def test_left_over_builtin_servers_are_stopped(tmp_path, monkeypatch):
    import shutil
    import subprocess

    from review_engine.local import runtime

    monkeypatch.setenv("ONYOURBOX_REVIEW_HOME", str(tmp_path / "home"))
    # Linux ps reads the executable name, so changing argv[0] alone cannot model a stale server.
    fake_server = shutil.copy("/bin/sleep", tmp_path / "llama-server")
    other = subprocess.Popen(["/bin/sleep", "30"])  # an unrelated process whose pid was reused
    left = subprocess.Popen([fake_server, "30"])  # left by a killed engine
    d = tmp_path / "home" / "run"
    d.mkdir(parents=True)
    for p in (other, left):
        (d / f"llama-{p.pid}.pid").write_text(f"{p.pid} x\n")
    try:
        assert runtime.reap_stale() == 1
        assert left.wait(5) is not None and other.poll() is None
        assert not list(d.iterdir())
    finally:
        other.kill()
        left.kill()
