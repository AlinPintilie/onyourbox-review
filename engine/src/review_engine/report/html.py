"""Self-contained HTML report."""

from __future__ import annotations

import base64
import datetime as dt
import json
from collections import Counter
import re
from importlib import resources
from pathlib import Path

from jinja2 import Environment, select_autoescape
from markupsafe import Markup, escape

from ..model import ParagraphKind
from ..review.findings import Severity
from .editorial import editorial_context
from .labels import GROUP_HELP, GROUPS, category_of, finding_filters, group_counts, group_of, review_filters

PALETTE = ["#e8590c", "#1c7ed6", "#2f9e44", "#ae3ec9", "#f08c00", "#0c8599", "#e03131", "#5c7cfa",
           "#66a80f", "#d6336c"]
OTHER = "#868e96"


def _segments(text: str, spans: list[tuple[int, int, str, str]]) -> list[dict]:
    """Split text at span boundaries. spans: (start, end, kind 'm'|'f', id)."""
    points = {0, len(text)}
    for s, e, _, _ in spans:
        points.add(max(0, min(s, len(text))))
        points.add(max(0, min(e, len(text))))
    cuts = sorted(points)
    segs = []
    for a, b in zip(cuts, cuts[1:]):
        if a == b:
            continue
        covering = [(k, i) for s, e, k, i in spans if s <= a and e >= b]
        segs.append({"text": text[a:b], "m": [i for k, i in covering if k == "m"], "f": [i for k, i in covering if k == "f"]})
    return segs


def md(text: str) -> Markup:
    """Minimal, safe Markdown for model-written text: **bold**, and "- " items as a nested list."""
    lines, items, out = str(text or "").splitlines(), [], []
    for line in lines:
        s = escape(line.strip())
        s = Markup(re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", str(s)))
        if re.match(r"^[-*•]\s+", line.strip()):
            items.append(Markup(re.sub(r"^[-*•]\s+", "", str(s))))
            continue
        if items:
            out.append(Markup("<ul>") + Markup("").join(Markup("<li>") + i + Markup("</li>") for i in items) + Markup("</ul>"))
            items = []
        if s:
            out.append(s)
    if items:
        out.append(Markup("<ul>") + Markup("").join(Markup("<li>") + i + Markup("</li>") for i in items) + Markup("</ul>"))
    return Markup(" ").join(out)


# Notes the claim checks append after the model's explanation (ai/stage.py). They stay under "Details".
_NOTES = re.compile(r"\s*(?:\((?:Source|Checked against)[: ]| Also: )")
_CAVEAT = re.compile(r"Only \d+ of the \d+ cited references could be checked \([^)]*\)\.")
_CUT_OFF = re.compile(r"^(.*[.!?])\s+(?=[A-Z]).*\b(?:a|an|and|are|at|but|by|for|in|is|of|or|the|to|was|were|with)$", re.S)


def lead(message: str) -> str:
    """The explanation to show first: without the appended notes or a last sentence the model left unfinished.

    A limit on what was checked is always kept. The full message is still shown under "Details"."""
    text = _NOTES.split(message, maxsplit=1)[0].strip()
    cut = _CUT_OFF.match(text)
    if cut:
        text = cut.group(1)
    caveat = _CAVEAT.search(message)
    if caveat and caveat.group() not in text:
        text = f"{text} {caveat.group()}".strip()
    return text or message


def build_context(result, library_dir: Path | None = None, pdf_base: str | None = None,
                  source_links: bool | set[str] = True, accepted=()) -> dict:
    """``source_links``: link the sources' PDFs (True), none (False), or only these shas (an export)."""
    doc = result.document
    from ..config import default_home
    from ..review.researcher import researcher_view

    result, audit = researcher_view(result, library_dir, accepted)

    files = Path(library_dir or default_home() / "library") / "files"
    pdfs = {s["sha"] for s in result.sources if (files / f"{s['sha']}.pdf").is_file()} if source_links else set()
    if isinstance(source_links, set):
        pdfs &= source_links
    # web pages: link the address itself, or the archived copy that was compared
    weburl = {s["sha"]: (f"https://web.archive.org/web/{s['archived']}/{s['url']}" if s.get("archived") else s["url"])
              for s in result.sources if s.get("url") and s["sha"] not in pdfs
              and str(s["url"]).lower().startswith(("http://", "https://"))}
    colors: dict[str, str] = {}
    for n, s in enumerate(x for x in result.sources if x["matched_words"] > 0):
        colors[s["sha"]] = PALETTE[n] if n < len(PALETTE) else OTHER

    matches = {}
    by_par: dict[str, list[tuple[int, int, str, str]]] = {}
    for n, m in enumerate(result.matches):
        mid = f"m{n}"
        matches[mid] = {
            "label": m["label"], "page": m["page"], "words": m["words"], "ratio": m["ratio"], "cls": m["cls"],
            "source_text": m["source_text"], "excluded": m["excluded"], "corpus": m["corpus"],
            "color": OTHER if m["excluded"] else colors.get(m["source_sha"], OTHER), "paragraph": m["paragraph_id"],
            "sha": m["source_sha"] if m["source_sha"] in pdfs else None, "web": weburl.get(m["source_sha"]),
        }
        by_par.setdefault(m["paragraph_id"], []).append((m["p_start"], m["p_end"], "m", mid))

    ptext = {p.id: p.text for p in doc.paragraphs}
    ref_span: dict[int, tuple[str, int, int]] = {}
    for ref in doc.references:
        t = ptext.get(ref.paragraph_id or "")
        if t is None:
            continue
        a = t.find(ref.raw[:60]) if ref.raw else -1
        ref_span[ref.index] = (ref.paragraph_id, a, min(len(t), a + len(ref.raw))) if a >= 0 else (ref.paragraph_id, 0, len(t))

    findings_js = {}
    for f in result.findings:
        findings_js[f.id] = {"title": f.title, "severity": f.severity.value, "kind": f.kind.split(":")[0],
                             "group": group_of(f.kind, f.severity.value), "category": category_of(f.kind),
                             "filters": finding_filters(f)}
        if not f.location:
            # bibliography problems (wrong DOI, duplicate, retracted...) are underlined on the reference entry
            if f.reference_index in ref_span:
                pid, a, b = ref_span[f.reference_index]
                by_par.setdefault(pid, []).append((a, b, "f", f.id))
            continue
        if f.kind.startswith("similarity") or f.kind == "self_similarity":
            # similarity findings are shown through their highlighted matches: link them for filtering
            lo = f.location
            for mid, m in matches.items():
                rm = result.matches[int(mid[1:])]
                if m["paragraph"] == lo.paragraph_id and rm["p_start"] < lo.end and lo.start < rm["p_end"]:
                    m.setdefault("fids", []).append(f.id)
        else:
            by_par.setdefault(f.location.paragraph_id, []).append((f.location.start, f.location.end, "f", f.id))

    paragraphs = []
    for p in doc.paragraphs:
        segs = _segments(p.text, by_par.get(p.id, []))
        for s in segs:
            if s["m"]:
                ms = sorted((matches[i] for i in s["m"]), key=lambda x: (x["excluded"] is not None, -x["words"]))
                s["color"] = ms[0]["color"]
                s["excluded"] = all(matches[i]["excluded"] for i in s["m"])
            if s["f"]:
                sev = min((findings_js[i]["severity"] for i in s["f"]), key=lambda v: list(Severity).index(Severity(v)))
                s["fsev"] = sev
                order = ["fix", "check", "optional", "language"]
                s["fg"] = min((findings_js[i]["group"] or "optional" for i in s["f"]), key=order.index)
        paragraphs.append({"id": p.id, "kind": p.kind.value, "level": p.level or 2, "page": p.page, "segs": segs})

    findings_by_par: dict[str, int] = {}
    for f in result.findings:
        if f.location:
            findings_by_par[f.location.paragraph_id] = findings_by_par.get(f.location.paragraph_id, 0) + 1

    kinds = sorted({f.kind.split(":")[0] for f in result.findings})
    ref_findings: dict[int, list[str]] = {}
    for f in result.findings:
        if f.reference_index is not None and f.kind not in ("reference_uncited",):
            ref_findings.setdefault(f.reference_index, []).append(f.title)
    # one line per kind of problem, with a count, instead of the same title repeated
    ref_findings = {i: [t + (f" ({n}×)" if n > 1 else "") for t, n in Counter(ts).items()] for i, ts in ref_findings.items()}
    by_sha = {s["sha"]: s for s in result.sources}
    ref_shas = {x.get("source_sha") for x in result.references}
    groups = group_counts(result.findings)
    shown = [f for f in result.findings if group_of(f.kind, f.severity.value)]
    created = dt.datetime.fromtimestamp(result.manifest["created"]).strftime("%Y-%m-%d %H:%M")
    return {
        "brand_font": base64.b64encode(resources.files("review_engine").joinpath("ui/geist-latin.woff2").read_bytes()).decode(),
        "font_license": resources.files("review_engine").joinpath("ui/Geist-LICENSE.txt").read_text("utf-8"),
        "brand_mark": base64.b64encode(resources.files("review_engine").joinpath("ui/mark.svg").read_bytes()).decode(),
        "r": result, "audit": audit if source_links is True else [], "doc": doc, "editorial_refs": editorial_context(result), "paragraphs": paragraphs, "colors": colors, "other": OTHER,
        "severities": [s.value for s in Severity], "ref_para": {i: v[0] for i, v in ref_span.items()},
        "filters": review_filters(shown),
        "copied_open": sum(category_of(f.kind) == "Copied text" and group_of(f.kind, f.severity.value) in ("fix", "check") for f in shown), "groups": groups, "group_names": GROUPS, "group_help": GROUP_HELP,
        "group_of": group_of, "category_of": category_of, "shown": shown, "ref_findings": ref_findings,
        "by_sha": by_sha, "other_sources": [s for s in result.sources if s["sha"] not in ref_shas],
        "file_name": Path(result.manifest.get("paper") or doc.path).name,
        "pdfs": pdfs, "weburl": weburl, "pdf_base": pdf_base or files.resolve().as_uri(), "kinds": kinds, "created": created,
        "data_json": json.dumps({"matches": matches, "findings": findings_js, "pdf_base": pdf_base or files.resolve().as_uri()}, ensure_ascii=False).replace("</", "<\\/"),
        "manifest_json": json.dumps(result.manifest, indent=2, ensure_ascii=False),
        "ParagraphKind": ParagraphKind,
    }


def write_report(result, path: Path, library_dir: Path | None = None, pdf_base: str | None = None,
                 source_links: bool | set[str] = True, accepted=()) -> Path:
    """``pdf_base``: where the report links source PDFs (default: the local library; "sources" for an export)."""
    env = Environment(autoescape=select_autoescape(default=True), trim_blocks=True, lstrip_blocks=True)
    env.filters["md"] = md
    env.filters["lead"] = lead
    tpl = env.from_string(resources.files("review_engine.report").joinpath("templates/report.html.j2").read_text("utf-8"))
    path.write_text(tpl.render(**build_context(result, library_dir, pdf_base, source_links, accepted)), encoding="utf-8")
    return path
