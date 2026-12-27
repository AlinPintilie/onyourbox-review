"""Measure how well in-text citations are linked to reference entries, against the publisher's own markup.

Each test article is an open-access PMC paper: its JATS XML says exactly which reference every citation points
to (<xref ref-type="bibr" rid=...>). The engine reads the PDF (and a DOCX rebuilt from the XML in the journal's
own citation style) and its links are compared with the XML's.

Usage:
  python citations.py fetch                 # download XML + PDF into eval/data/citations/ (network)
  python citations.py score [--ai] [--docx] [--only PMC..]   # print the table (no network)

Metrics per paper:
  links    citation->reference links in the XML (one per reference per citation group)
  found    links the engine made, correct   links that match the XML
  recall = correct / links, precision = correct / found, unres = citation markers the engine could not link
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data" / "citations"
BUCKET = "https://pmc-oa-opendata.s3.amazonaws.com"

# two CC BY 2023 papers per journal, chosen for the variety of citation styles (Europe PMC search, 2026-12-02)
PAPERS = {
    "PLoS One": ["PMC10756509", "PMC10756552"],
    "BMC Public Health": ["PMC10734155", "PMC10734160"],
    "Sensors (Basel)": ["PMC10781348", "PMC10781271"],
    "Sci Rep": ["PMC10756878", "PMC10756882"],
    "Nat Commun": ["PMC10756881", "PMC10752886"],
    "BMJ Open": ["PMC10759075", "PMC10759062"],
    "Cureus": ["PMC10828526", "PMC10828544"],
    "eLife": ["PMC10754500", "PMC10752589"],
    "PeerJ": ["PMC10749086", "PMC10748532"],
    "Front Psychol": ["PMC11447965", "PMC11414409"],
    "Ecol Evol": ["PMC10667604", "PMC10753639"],
    "R Soc Open Sci": ["PMC10731323", "PMC10731325"],
    "J Clin Med": ["PMC10779905", "PMC10779743"],
    "Medicine (Baltimore)": ["PMC10754612", "PMC10754577"],
    "Front Immunol": ["PMC11208704", "PMC10925646"],
    "Heliyon": ["PMC10805771", "PMC10805914"],
    "Front Public Health": ["PMC11173582", "PMC10995387"],
}


# ---------------------------------------------------------------- download

def fetch():
    import httpx

    with httpx.Client(timeout=120, follow_redirects=True) as c:
        for journal, ids in PAPERS.items():
            for pmcid in ids:
                d = DATA / pmcid
                if (d / "paper.xml").exists() and (d / "paper.pdf").exists():
                    continue
                d.mkdir(parents=True, exist_ok=True)
                ok = False
                for v in (1, 2, 3):
                    rx = c.get(f"{BUCKET}/{pmcid}.{v}/{pmcid}.{v}.xml")
                    if rx.status_code != 200:
                        continue
                    rp = c.get(f"{BUCKET}/{pmcid}.{v}/{pmcid}.{v}.pdf")
                    if rp.status_code != 200 or not rp.content.startswith(b"%PDF"):
                        continue
                    (d / "paper.xml").write_bytes(rx.content)
                    (d / "paper.pdf").write_bytes(rp.content)
                    (d / "journal.txt").write_text(journal)
                    ok = True
                    break
                print(f"{journal:22} {pmcid} {'ok' if ok else 'MISSING'}", flush=True)
                time.sleep(0.3)


# ---------------------------------------------------------------- ground truth from JATS

def _text(el) -> str:
    return re.sub(r"\s+", " ", "".join(el.itertext())).strip() if el is not None else ""


def truth(xml_path: Path, tables: bool = False) -> dict:
    root = ET.parse(xml_path).getroot()
    back = root.find("back")
    refs = [r for r in back.iter("ref")] if back is not None else []
    order = {r.get("id"): i for i, r in enumerate(refs)}
    ref_text = {r.get("id"): _text(next((c for c in r if c.tag != "label"), r)) for r in refs}
    ref_label = {r.get("id"): _text(r.find("label")) for r in refs}
    by_label = {re.sub(r"\W", "", _text(r.find("label"))): r.get("id") for r in refs}
    links: Counter = Counter()
    groups = 0
    units = list(paragraphs(root))
    if tables:  # a PDF also shows the tables: cells and table notes count
        body = root.find("body")
        for tw in body.iter("table-wrap") if body is not None else []:
            units += list(tw.iter("td")) + list(tw.iter("th")) + [p for f in tw.iter("table-wrap-foot") for p in f.iter("p")]
    for p in units:
        if p.tag == "title":
            continue
        # serialise the paragraph with a marker per bibliography xref, then group adjacent markers
        parts: list[str] = []

        def walk(el):
            if el.tag in SKIP:
                parts.append(el.tail or "")
                return
            if el.tag == "xref" and el.get("ref-type") == "bibr":
                rid = (el.get("rid") or "").split()[0] if el.get("rid") else ""
                txt = _text(el)
                nums = re.findall(r"\d+|[–-]", txt) if re.fullmatch(r"\[?[\d,\s–-]+\]?", txt) else []
                if rid and len(nums) > 1 and by_label.get(nums[0]) == rid and all(n in "–-" or n in by_label for n in nums):
                    # one xref for "1–3" or "12 13" (BMJ): every reference it names
                    parts.append("".join("–" if n in "–-" else "\x00" + by_label[n] + "\x00" for n in nums))
                else:
                    parts.append("\x00" + rid + "\x00" if rid else "")
                parts.append(el.tail or "")
                return
            parts.append(el.text or "")
            for ch in el:
                walk(ch)
            parts.append(el.tail or "")

        walk(p)
        parts[-1] = ""  # the paragraph's own tail
        s = "".join(parts)
        for m in re.finditer(r"\x00[^\x00]+\x00(?:[\s,;\-–—\]\[()^]*\x00[^\x00]+\x00)*", s):
            items = re.split(r"(\x00[^\x00]+\x00)", m.group())
            rids: list[str] = []
            sep = ""
            for it in items:
                if it.startswith("\x00"):
                    rid = it.strip("\x00")
                    if rids and re.search(r"[-–—]", sep) and "," not in sep and rid in order and rids[-1] in order:
                        a, b = order[rids[-1]], order[rid]
                        rids += [refs[i].get("id") for i in range(a + 1, b)] if a < b else []
                    rids.append(rid)
                    sep = ""
                else:
                    sep += it
            groups += 1
            for rid in dict.fromkeys(r for r in rids if r in order):
                links[rid] += 1
    numeric = sum(1 for r in refs if re.fullmatch(r"\[?\d+[.\]]?", _text(r.find("label")))) > len(refs) / 2
    typed = {r.get("id"): ref_string(r, numeric) for r in refs}
    return {"refs": [r.get("id") for r in refs], "text": ref_text, "typed": typed, "label": ref_label, "links": links,
            "groups": groups}


# ---------------------------------------------------------------- DOCX in the journal's own style

SKIP = ("table-wrap", "disp-formula", "list", "supplementary-material", "boxed-text")


def paragraphs(root):
    """Body paragraphs in reading order, the same ones for the truth and for the DOCX: section text and figure
    captions (tables, lists and boxes are left out)."""
    def sec(el):
        for ch in el:
            if ch.tag == "p":
                yield ch
            elif ch.tag == "sec":
                yield ch.find("title") if ch.find("title") is not None else None
                yield from sec(ch)
            elif ch.tag == "fig":
                for p in ch.iter("p"):
                    yield p
    body = root.find("body")
    yield from (p for p in (sec(body) if body is not None else []) if p is not None)


def _names(group) -> list[tuple[str, str]]:
    out = []
    for n in group:
        if n.tag in ("name", "string-name") and n.find("surname") is not None:
            out.append((_text(n.find("surname")), _text(n.find("given-names"))))
        elif n.tag == "collab":
            out.append((_text(n), ""))
    return out


def ref_string(ref, numeric: bool) -> str:
    """The entry as an author would type it: Vancouver for numbered lists, APA for author-year."""
    cit = next((c for c in ref if c.tag in ("mixed-citation", "element-citation", "citation")), None)
    if cit is None:
        return _text(ref)
    groups = cit.findall("person-group")
    g = next((x for x in groups if x.get("person-group-type") == "author"), groups[0] if groups else None)
    names = _names(g if g is not None else [])
    if not names:
        names = _names(cit)
    year = _text(cit.find("year"))
    title = _text(cit.find("article-title")) or _text(cit.find("chapter-title"))
    source = _text(cit.find("source"))
    vol, fp, lp = _text(cit.find("volume")), _text(cit.find("fpage")), _text(cit.find("lpage"))
    doi = next((_text(p) for p in cit.iter("pub-id") if p.get("pub-id-type") == "doi"), "")
    pages = fp + (f"-{lp}" if lp else "")
    if not title and not source:  # unstructured
        return _text(cit)
    if numeric:
        au = ", ".join(f"{s} {re.sub(r'[^A-Z]', '', gv)}".strip() for s, gv in names[:6]) + (", et al" if len(names) > 6 else "")
        out = f"{au}. {title}. {source}. {year}" + (f";{vol}" if vol else "") + (f":{pages}" if pages else "") + "."
    else:
        au = ", ".join(f"{s}, {gv}".strip(", ") for s, gv in names[:20])
        out = f"{au} ({year}). {title}. {source}" + (f", {vol}" if vol else "") + (f", {pages}" if pages else "") + "."
    if doi:
        out += f" https://doi.org/{doi}"
    return re.sub(r"\s+", " ", re.sub(r"\.\.+", ".", out)).strip()


def to_docx(xml_path: Path, out: Path):
    """Title, sections, paragraphs with citations as printed (superscripts kept), references as an author types them."""
    from docx import Document

    root = ET.parse(xml_path).getroot()
    doc = Document()
    doc.add_heading(_text(root.find(".//article-meta//article-title")), level=0)
    refs = list(root.find("back").iter("ref"))
    numeric = sum(1 for r in refs if re.fullmatch(r"\[?\d+[.\]]?", _text(r.find("label")))) > len(refs) / 2

    def runs(par, el, sup=False):
        prev, in_sup = "", False
        if el.text:
            par.add_run(el.text).font.superscript = sup or None
            prev = el.text
        for ch in el:
            if ch.tag in SKIP:
                in_sup = False
            elif numeric and ch.tag == "xref" and ch.get("ref-type") == "bibr" and re.fullmatch(r"[\d,–\-\s]+", _text(ch)) \
                    and (in_sup or not re.search(r"[\[(]\s*$", prev)):
                par.add_run(_text(ch)).font.superscript = True  # superscript numbers (styled by the journal)
                in_sup = True
            else:
                runs(par, ch, sup or ch.tag == "sup")
                in_sup = False
            tail = ch.tail or ""
            if in_sup and tail:
                m = re.match(r"[,–\-]*", tail)  # "²,³" / "²–⁵": the separator belongs to the superscript
                if m.group():
                    par.add_run(m.group()).font.superscript = True
                    tail = tail[m.end():]
                if tail:
                    in_sup = False
            if tail:
                par.add_run(tail).font.superscript = sup or None
                prev = tail
            elif ch.tag not in SKIP:
                prev = _text(ch)

    for p in paragraphs(root):
        if p.tag == "title":
            doc.add_heading(_text(p), level=1)
        else:
            runs(doc.add_paragraph(), p)
    doc.add_heading("References", level=1)
    for r in refs:
        lab = re.sub(r"\W", "", _text(r.find("label")))
        doc.add_paragraph((f"{lab}. " if numeric and lab else "") + ref_string(r, numeric))
    doc.save(out)


# ---------------------------------------------------------------- scoring

def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def align(doc, t: dict) -> dict[int, str]:
    """Engine reference index -> XML ref id (text similarity, one to one; the printed number breaks ties)."""
    from rapidfuzz import fuzz

    cands = []
    tn = {rid: _norm(x) for rid, x in t["text"].items()}
    ty = {rid: _norm(x) for rid, x in t["typed"].items()}
    for r in doc.references:
        rn = _norm(r.raw)
        for rid in t["refs"]:
            sc = max(fuzz.token_sort_ratio(rn, tn[rid]), fuzz.token_sort_ratio(rn, ty[rid]))
            if r.number is not None and _norm(t["label"][rid]) == str(r.number):
                sc += 15
            if sc >= 70:
                cands.append((sc, r.index, rid))
    out: dict[int, str] = {}
    used: set[str] = set()
    for sc, i, rid in sorted(cands, reverse=True):
        if i not in out and rid not in used:
            out[i] = rid
            used.add(rid)
    return out


def score_one(path: Path, t: dict, ai: bool) -> dict:
    from review_engine.config import load_profile
    from review_engine.detect.references import resolve
    from review_engine.ingest.loader import load_document

    doc = load_document(path, load_profile("generic"))
    extra = {}
    if ai:
        from review_engine.ai.citelink import link_unresolved

        t0 = time.time()
        extra = link_unresolved(doc, _client())
        extra["seconds"] = round(time.time() - t0, 1)
    resolved, unresolved = resolve(doc)
    amap = align(doc, t)
    found: Counter = Counter()
    unaligned = 0
    for targets in resolved:
        for i in targets:
            if i in amap:
                found[amap[i]] += 1
            else:
                unaligned += 1
    correct = sum(min(n, t["links"][rid]) for rid, n in found.items())
    n_found = sum(found.values()) + unaligned
    n_links = sum(t["links"].values())
    return {
        "style": doc.citation_style, "refs": f"{len(doc.references)}/{len(t['refs'])}",
        "aligned": len(amap), "markers": len(doc.citations), "links": n_links, "found": n_found,
        "correct": correct, "unres": len(unresolved),
        "recall": correct / n_links if n_links else 1.0, "precision": correct / n_found if n_found else 1.0,
        **extra,
    }


_CLIENT = None


def _client():
    global _CLIENT
    if _CLIENT is None:
        from review_engine.ai.client import LLMClient
        from review_engine.config import LLMConfig

        cfg = LLMConfig(source="server", base_url="http://127.0.0.1:8091/v1", model="local", embed_model="",
                        tier="small", parallel=2)
        _CLIENT = LLMClient(cfg, ROOT / "data" / "citations" / "llm_cache.sqlite3", use_cache=True)
    return _CLIENT


def perturb(ai: bool, fmt: str, share: float = 0.3, seed: int = 7):
    """Author errors the rules cannot match exactly: in author-year papers, a share of the single-key citations
    get a misspelt surname or a year one off. Counts how many still reach the right entry, a wrong one, or none."""
    import random

    from review_engine.config import load_profile
    from review_engine.detect.references import resolve
    from review_engine.ingest.loader import load_document

    rng = random.Random(seed)
    tot = {"typo": [0, 0, 0], "year": [0, 0, 0]}  # right, wrong, none
    for journal, ids in PAPERS.items():
        for pmcid in ids:
            d = DATA / pmcid
            path = d / f"paper.{fmt}"
            if not path.exists():
                continue
            doc = load_document(path, load_profile("generic"))
            if doc.citation_style != "author_year":
                continue
            t = truth(d / "paper.xml", tables=fmt == "pdf")
            amap = align(doc, t)
            resolved, _ = resolve(doc)
            picked = []
            for pos, (c, targets) in enumerate(zip(doc.citations, resolved)):
                if len(c.keys) == 1 and len(targets) == 1 and amap.get(targets[0]) and rng.random() < share:
                    surname, year = c.keys[0]
                    kind = rng.choice(["typo", "year"])
                    if kind == "typo" and len(surname) >= 5:
                        i = len(surname) // 2
                        new = surname[:i] + ("e" if surname[i] != "e" else "a") + surname[i + 1:]
                        c.raw = c.raw.replace(surname, new)
                        c.keys = [(new, year)]
                    else:
                        kind = "year"
                        new = str(int(year[:4]) + rng.choice([-1, 1]))
                        c.raw = c.raw.replace(year[:4], new)
                        c.keys = [(surname, new)]
                    picked.append((pos, kind, targets[0]))
            if ai:
                from review_engine.ai.citelink import link_unresolved

                link_unresolved(doc, _client())
            after, _ = resolve(doc)
            n = Counter()
            for pos, kind, want in picked:
                got = after[pos]
                k = 0 if got == [want] else 1 if got else 2
                tot[kind][k] += 1
                n[k] += 1
            print(f"{journal:22} {pmcid:12} perturbed {len(picked):3}  right {n[0]:3} wrong {n[1]:3} none {n[2]:3}", flush=True)
    for kind, (a, b, c) in tot.items():
        print(f"{kind:5} right {a} wrong {b} none {c}  ({a / max(1, a + b + c):.2f} right)")


def score(ai: bool, fmt: str, only: list[str] | None, out_json: Path | None):
    rows = []
    for journal, ids in PAPERS.items():
        for pmcid in ids:
            if only and pmcid not in only:
                continue
            d = DATA / pmcid
            if not (d / "paper.xml").exists():
                continue
            t = truth(d / "paper.xml", tables=fmt == "pdf")
            if not t["refs"]:  # e.g. a correction notice without a reference list
                continue
            path = d / "paper.pdf"
            try:
                if fmt == "docx":
                    path = d / "paper.docx"
                    if not path.exists():
                        to_docx(d / "paper.xml", path)
                r = score_one(path, t, ai)
            except Exception as e:  # noqa: BLE001
                r = {"error": f"{type(e).__name__}: {e}"}
            r |= {"journal": journal, "pmcid": pmcid}
            rows.append(r)
            if "error" in r:
                print(f"{journal:22} {pmcid:12} ERROR {r['error']}", flush=True)
            else:
                print(f"{journal:22} {pmcid:12} {r['style']:11} refs {r['refs']:>7} aligned {r['aligned']:>3} "
                      f"links {r['links']:>4} found {r['found']:>4} correct {r['correct']:>4} unres {r['unres']:>4} "
                      f"R {r['recall']:.2f} P {r['precision']:.2f}" + (f"  ai {r.get('linked', 0)} in {r.get('seconds')}s"
                                                                       if ai else ""), flush=True)
    ok = [r for r in rows if "error" not in r]
    L = sum(r["links"] for r in ok)
    C = sum(r["correct"] for r in ok)
    F = sum(r["found"] for r in ok)
    U = sum(r["unres"] for r in ok)
    print(f"\nTOTAL {len(ok)} papers ({len(rows) - len(ok)} errors): links {L} found {F} correct {C} unresolved {U}  "
          f"recall {C / L:.3f} precision {C / F:.3f}")
    if out_json:
        out_json.write_text(json.dumps(rows, indent=1))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["fetch", "score", "perturb"])
    ap.add_argument("--ai", action="store_true")
    ap.add_argument("--docx", action="store_true")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--json", type=Path)
    a = ap.parse_args()
    if a.cmd == "fetch":
        fetch()
    elif a.cmd == "perturb":
        perturb(a.ai, "docx" if a.docx else "pdf")
    else:
        score(a.ai, "docx" if a.docx else "pdf", a.only, a.json)
    sys.exit(0)
