"""Small reproducible EN/RO regression set. Uses temporary files and never searches online.

Run with engine/.venv/bin/python eval/similarity.py [--ai] [--decoys 100].
--ai uses already-installed BGE-M3 and Qwen via localhost. No model downloads.
"""
from __future__ import annotations

import argparse
import json
import os
import resource
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document

from review_engine.config import LLMConfig, RunConfig
from review_engine.review.pipeline import run

# Source, close paraphrase, translation, independent same-topic sentence.
PAIRS = [
    ("After midnight the island researchers covered each blue lantern with copper mesh to protect migrating birds from the glare",
     "After midnight the island scientists wrapped every blue lamp in copper netting to shield migrating birds from the glare",
     "După miezul nopții cercetătorii de pe insulă au acoperit fiecare felinar albastru cu plasă de cupru pentru a proteja păsările migratoare de strălucirea luminii",
     "Several birds returned to their island nests before the lighthouse was repaired"),
    ("During the drought the village council buried six ceramic sensors beneath the oldest walnut tree to measure soil moisture every evening",
     "During the dry spell the village committee placed six ceramic probes under the oldest walnut tree to monitor soil moisture each evening",
     "În timpul secetei consiliul satului a îngropat șase senzori ceramici sub cel mai bătrân nuc pentru a măsura umiditatea solului în fiecare seară",
     "The drought forced local farmers to sell walnuts at the market in September"),
    ("În fiecare dimineață echipa de pe malul lacului a măsurat temperatura apei cu trei termometre calibrate înainte de răsărit",
     "În fiecare dimineață grupul de la marginea lacului a înregistrat temperatura apei folosind trei termometre etalonate înainte de răsărit",
     "Every morning the team on the shore of the lake measured the water temperature with three calibrated thermometers before sunrise",
     "În zilele de vară pescarii se adunau pe malul lacului și discutau despre nivelul apei"),
    ("După prima ninsoare copiii din sat au vopsit douăsprezece cutii de lemn cu pigment roșu pentru a marca traseul către școală",
     "După prima zăpadă elevii din sat au colorat douăsprezece lăzi din lemn cu vopsea roșie pentru a semnaliza drumul spre școală",
     "After the first snowfall the village children painted twelve wooden boxes with red pigment to mark the route to school",
     "Drumul din sat către școală era închis din cauza lucrărilor la pod și a ploii"),
]


def evaluate(root, decoys, llm=None):
    folder = root / "sources"
    folder.mkdir()
    for i in range(decoys):
        (folder / f"decoy{i}.txt").write_text(f"Ultraviolet radiation changes the distribution of algae in pond sample {i}. " * 10)
    paper = Document()
    paper.add_heading("Observations", 0)
    paper.add_heading("Methods", 1)
    expected = []
    for i, (src, para, translated, independent) in enumerate(PAIRS):
        name = f"field{i}.txt"
        (folder / name).write_text(src + ".")
        if llm:
            cases = [("paraphrase", para), ("translation", translated), ("independent", independent)]
        else:
            words = src.split()
            cases = [("copy", src), ("edit", " ".join(words[:9] + ["experimental"] + words[9:])),
                     ("boundary", " ".join(words[:5]) + "\n" + " ".join(words[5:10])),
                     ("short", " ".join(words[:8])), ("independent", independent),
                     ("quoted", f'“{src}” [1]'), ("translation", translated)]
        for kind, body in cases:
            ids = []
            for part in body.splitlines():
                ids.append(len(paper.paragraphs))
                paper.add_paragraph(part + ".")
            expected.append((kind, name, ids))
    paper.add_heading("References", 1)
    paper.add_paragraph("1. Field J. A collection of research notes. 2025.")
    path = root / "check.docx"
    paper.save(path)
    cfg = RunConfig(privacy_level=0, library_dir=root / "library", llm=llm)
    start = time.perf_counter()
    res = run(path, folder, cfg, ai_tasks={"paraphrase"})
    elapsed = time.perf_counter() - start
    if res.ai and (res.ai.get("error") or res.ai.get("errors")):
        raise RuntimeError(res.ai)
    by_sha = {s["sha"]: s["file"] for s in res.sources}
    counts, failures = {}, []
    for kind, name, ids in expected:
        pids = {res.document.paragraphs[j].id for j in ids}
        if llm:
            hits = {(f.kind.split("_")[0], by_sha[f.evidence[0].source_id]) for f in res.findings
                    if f.kind.startswith(("translation_", "paraphrase_")) and f.location.paragraph_id in pids}
            ok = hits == (set() if kind == "independent" else {(kind, name)})
        else:
            hits = {(m["paragraph_id"], by_sha[m["source_sha"]]) for m in res.matches
                    if m["paragraph_id"] in pids and not m["excluded"]}
            ok = hits == ({(pid, name) for pid in pids} if kind in {"copy", "edit", "boundary", "short"} else set())
        if not ok:
            failures.append([kind, name, sorted(hits)])
        row = counts.setdefault(kind, [0, 0])
        row[0] += int(ok)
        row[1] += 1
    print(json.dumps({"pass_total": counts, "failures": failures, "seconds": round(elapsed, 3),
                      "peak_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss /
                                        (2**20 if sys.platform == "darwin" else 1024), 1)}, indent=2))
    return not failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ai", action="store_true")
    parser.add_argument("--decoys", type=int, default=0)
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        os.environ["ONYOURBOX_REVIEW_HOME"] = tmp
        if args.ai:
            from review_engine.local.runtime import serving
            with serving(LLMConfig(source="builtin", model="qwen3.5-4b", embed_model="bge-m3")) as model:
                sys.exit(0 if evaluate(Path(tmp), args.decoys, model) else 1)
        else:
            sys.exit(0 if evaluate(Path(tmp), args.decoys) else 1)
