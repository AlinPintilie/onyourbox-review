"""Local app server: auth, host check, a full review through the API, events, files, cancel."""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from review_engine.server import App, Runs, make_handler


@pytest.fixture()
def srv(tmp_path, monkeypatch):
    monkeypatch.setenv("ONYOURBOX_REVIEW_HOME", str(tmp_path / "home"))
    app = App("tok", Runs(tmp_path / "home" / "runs"))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    httpd.daemon_threads = True
    port = httpd.server_address[1]
    app.allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{port}", app
    httpd.shutdown()
    httpd.server_close()


def call(base, path, method="GET", body=None, token="tok", headers=None):
    req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-Token": token, "Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if r.headers.get_content_type() == "application/json" else raw)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def _paper(tmp_path: Path) -> Path:
    from docx import Document as Docx

    d = Docx()
    d.add_heading("Gut bacteria and the brain", 0)
    d.add_heading("Introduction", 1)
    d.add_paragraph("Gut bacteria shape the brain in several ways according to recent studies [1]. " * 3)
    d.add_heading("References", 1)
    d.add_paragraph("1. Doe J: A paper about bacteria. J Test. 2020, 1:1-2.")
    p = tmp_path / "paper.docx"
    d.save(p)
    return p


def test_auth_and_host_check(srv):
    base, _ = srv
    assert call(base, "/api/status", token="wrong")[0] == 401
    assert call(base, "/api/status", headers={"Host": "evil.example:80"})[0] == 403
    code, st = call(base, "/api/status")
    assert code == 200 and {p["id"] for p in st["profiles"]} >= {"generic", "medical-narrative-review"}
    assert call(base, "/ui/app.js", token="")[0] == 200  # static code is public, data is not
    assert call(base, "/", token="")[0] == 401
    assert b"OnYourBox Paper Review" in call(base, "/")[1]
    assert b"<svg" in call(base, "/ui/mark.svg", token="")[1]


def test_review_through_the_api(srv, tmp_path):
    base, app = srv
    assert call(base, "/api/runs", "POST", {"paper": str(tmp_path / "missing.docx")})[0] == 400
    paper = _paper(tmp_path)
    code, r = call(base, "/api/runs", "POST", {"paper": str(paper), "privacy": 0, "ai": False})
    assert code == 201 and r["status"] == "queued"
    for _ in range(300):
        code, full = call(base, f"/api/runs/{r['id']}")
        if full["status"] in ("done", "failed"):
            break
        time.sleep(0.1)
    assert full["status"] == "done", full.get("error")
    s = full["summary"]
    assert s["references"] == 1 and s["annotated"]["file"].endswith(".reviewed.docx")
    assert any(e["kind"] == "log" for e in full["log"])
    # events replay to the end, files are served, traversal is refused
    with urllib.request.urlopen(f"{base}/api/runs/{r['id']}/events?since=0&token=tok", timeout=10) as ev:
        text = ev.read().decode()
    assert text.count("data: ") >= 3 and "event: end" in text
    code, html = call(base, f"/runs/{r['id']}/report.html")
    assert code == 200 and b"<html" in html[:200].lower()
    assert b"OnYourBox Paper Review" in html and b"data:image/svg+xml;base64," in html
    assert call(base, f"/runs/{r['id']}/..%2Fmeta.json")[0] == 404
    # export for sharing: one zip with the report and the annotated copy
    import zipfile
    code, x = call(base, f"/api/runs/{r['id']}/export", "POST", {"sources": False})
    assert code == 200 and x["file"].endswith("-review-no-sources.zip")
    names = zipfile.ZipFile(x["file"]).namelist()
    assert {"README.txt", "report.html", "paper.reviewed.docx"} <= set(names)
    # history survives a restart
    again = Runs(app.runs.root)
    assert again.get(r["id"]).status == "done"
    # delete
    assert call(base, f"/api/runs/{r['id']}", "DELETE")[1] == {"ok": True}
    assert not (app.runs.root / r["id"]).exists()


def test_cancel_queued_run(srv, tmp_path):
    base, app = srv
    paper = _paper(tmp_path)
    gate = threading.Event()
    import review_engine.server as server_mod

    real_review = server_mod.review

    def slow_review(o, out, progress):
        gate.wait(10)
        progress("still working")
        return real_review(o, out, progress)

    server_mod.review = slow_review
    try:
        _, first = call(base, "/api/runs", "POST", {"paper": str(paper), "privacy": 0, "ai": False})
        _, second = call(base, "/api/runs", "POST", {"paper": str(paper), "privacy": 0, "ai": False})
        assert second["id"] != first["id"]
        call(base, f"/api/runs/{second['id']}/cancel", "POST")
        call(base, f"/api/runs/{first['id']}/cancel", "POST")
        gate.set()
        for _ in range(100):
            st = [call(base, f"/api/runs/{x['id']}")[1]["status"] for x in (first, second)]
            if all(s in ("done", "failed", "cancelled") for s in st):
                break
            time.sleep(0.1)
        assert st == ["cancelled", "cancelled"]
    finally:
        server_mod.review = real_review


def test_library_pdf_and_open_url(srv, tmp_path, monkeypatch):
    base, _ = srv
    files = tmp_path / "home" / "library" / "files"
    files.mkdir(parents=True)
    sha = "a" * 64
    (files / f"{sha}.pdf").write_bytes(b"%PDF-1.4 test")
    code, data = call(base, f"/library/{sha}.pdf")
    assert code == 200 and data.startswith(b"%PDF")
    assert call(base, f"/library/{sha}.pdf", token="")[0] == 401
    assert call(base, "/library/..%2F..%2Fllm.yaml")[0] == 404
    opened = []
    import review_engine.server as server_mod

    monkeypatch.setattr(server_mod, "open_url", opened.append)
    assert call(base, "/api/open-url", "POST", {"url": "file:///etc/passwd"})[0] == 400
    assert call(base, "/api/open-url", "POST", {"url": "https://doi.org/10.1/x"})[0] == 200
    assert opened == ["https://doi.org/10.1/x"]


def test_brand_and_existing_installations(tmp_path, monkeypatch):
    from review_engine.config import default_home

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for name in ("ONYOURBOX_REVIEW_HOME", "TANDEM_REVIEW_HOME"):
        monkeypatch.delenv(name, raising=False)
    assert default_home() == tmp_path / ".onyourbox-review"
    old = tmp_path / ".tandem-review"
    old.mkdir()
    assert default_home() == old
    monkeypatch.setenv("TANDEM_REVIEW_HOME", str(tmp_path / "existing"))
    assert default_home() == tmp_path / "existing"
    monkeypatch.setenv("ONYOURBOX_REVIEW_HOME", str(tmp_path / "selected"))
    assert default_home() == tmp_path / "selected"


def test_desktop_update_bridge(srv, monkeypatch, capsys):
    base, app = srv
    monkeypatch.delenv("ONYOURBOX_DESKTOP_VERSION", raising=False)
    assert call(base, "/api/desktop-update", "POST", {})[0] == 404
    monkeypatch.setenv("ONYOURBOX_DESKTOP_VERSION", "0.2.0")
    assert call(base, "/api/status")[1]["auto_update"]
    assert call(base, "/api/desktop-update", "POST", {"automatic": False})[0] == 200
    assert not call(base, "/api/status")[1]["auto_update"]
    assert call(base, "/api/desktop-update", "POST", {"automatic": True})[0] == 200
    assert call(base, "/api/desktop-update", "POST", {"install": True}, token="bad")[0] == 401
    assert call(base, "/api/desktop-update", "POST", {"install": False})[0] == 200
    assert "ONYOURBOX_CHECK_UPDATE" in capsys.readouterr().out
    app.downloads.state = {"status": "running"}
    assert call(base, "/api/desktop-update", "POST", {"install": True})[0] == 409
    assert "ONYOURBOX_INSTALL_UPDATE" not in capsys.readouterr().out
    app.downloads.state = None
    assert call(base, "/api/desktop-update", "POST", {"install": True})[0] == 200
    assert "ONYOURBOX_INSTALL_UPDATE" in capsys.readouterr().out


@pytest.mark.skipif(not os.getenv("REVIEW_BROWSER"), reason="requires Chromium")
def test_active_step_label_sits_next_to_its_spinner(srv):
    from playwright.sync_api import sync_playwright
    base, _ = srv
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ["REVIEW_BROWSER"])
        page = browser.new_page(viewport={"width": 980, "height": 720}, color_scheme="dark")
        page.goto(base + "/?token=tok#settings")
        page.locator("#view-settings").wait_for()  # startup has finished choosing a view
        lefts = page.evaluate("""() => {
            show("run");
            document.querySelector("#run-progress").hidden = false;
            step = 3;
            renderSteps(true);
            return [...document.querySelectorAll("#steps li")].map((li) => {
                const range = document.createRange();
                range.selectNodeContents(li.lastChild);
                return Math.round(range.getBoundingClientRect().left);
            });
        }""")
        browser.close()
    assert len(lefts) == 5 and lefts[0] > 0 and len(set(lefts)) == 1, lefts
