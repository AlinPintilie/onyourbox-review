"""Inject known problems into a clean DOCX manuscript and write the ground truth.

Usage: python inject.py <clean.docx> <baseline run.json> <library dir> <out.docx> <truth.json> [extra_source.pdf]

The baseline run.json (from a run on the clean paper) tells which library source belongs to which
reference. Passages are taken verbatim from those sources, so the expected matches are known exactly.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement
from docx.text.paragraph import Paragraph

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine" / "src"))
from review_engine.ingest.pdf import read_pages  # noqa: E402
from review_engine.library.store import SourceLibrary  # noqa: E402


def sentences(text: str) -> list[str]:
    text = re.sub(r"-\n(?=[a-z])", "", text)
    text = re.sub(r"\s+", " ", text)
    return re.split(r"(?<=[a-z]\.)\s+(?=[A-Z])", text)


def clean_sentence(s: str) -> bool:
    words = s.split()
    return (12 <= len(words) <= 45 and not re.search(r"[\[\]()©@/=<>]|http|doi|Fig|Table|et al|\d", s)
            and sum(c.isalpha() for c in s) / max(len(s), 1) > 0.78)


def passage(text: str, min_words: int, skip: int = 0) -> str:
    """First run of consecutive 'clean' sentences with at least ``min_words`` words (deterministic)."""
    sents = sentences(text)
    found = 0
    for i in range(len(sents)):
        run, n = [], 0
        for s in sents[i:]:
            if not clean_sentence(s):
                break
            run.append(s)
            n += len(s.split())
            if n >= min_words:
                if found == skip:
                    return " ".join(run)
                found += 1
                break
    raise RuntimeError("no clean passage found")


def insert_after(par: Paragraph, text: str) -> Paragraph:
    new_p = OxmlElement("w:p")
    par._p.addnext(new_p)
    np = Paragraph(new_p, par._parent)
    if par.style is not None:
        np.style = par.style
    np.add_run(text)
    return np


def set_text(par: Paragraph, text: str):
    for r in par.runs[1:]:
        r._r.getparent().remove(r._r)
    if par.runs:
        par.runs[0].text = text
    else:
        par.add_run(text)


def alter(text: str, swaps: list[tuple[str, str]]) -> str:
    for a, b in swaps:
        text = re.sub(rf"\b{re.escape(a)}\b", b, text, count=1)
    return text


def substitute_words(text: str, every: int = 9) -> str:
    """Replace every n-th longer word with a marker word (near-identical copy)."""
    words = text.split()
    out = []
    for i, w in enumerate(words):
        out.append("notably" if i % every == every - 1 and len(w) > 4 and w.isalpha() else w)
    return " ".join(out)


# ---- AI layers (L2-L4) ------------------------------------------------------------------------------
# Hand-written so the eval needs no generator model. The paraphrase follows Thursby 2017 (ref [10]);
# the translation is a Romanian rendering of a sentence of Liu 2020 (ref [33]). Neither is cited there.
# Both are short excerpts of open-access articles cited by the evaluation paper, used only to test detection;
# the articles themselves are downloaded at run time from the PMC open-access bucket, not redistributed.
PARAPHRASE = ("Making sense of these findings depends on a deeper grasp of the variation between individuals, the "
              "heterogeneity of microbial communities along and across the gastrointestinal tract, their functional "
              "redundancy, and the need to separate cause from consequence in dysbiotic states.")
PARAPHRASE_SRC = ("The interpretation of these studies relies on a better understanding of inter-individual variations, "
                  "heterogeneity of bacterial communities along and across the GI tract, functional redundancy and the need "
                  "to distinguish cause from effect in states of dysbiosis.")
TRANSLATION = ("Hipoperfuzia cerebrală cauzată de ateroscleroza avansată sau de disfuncția endotelială, rezistența la "
               "insulină și disfuncția mitocondrială duc la creșterea nivelului speciilor reactive de oxigen, ceea ce "
               "determină supraexprimarea și procesarea crescută a APP, hiperfosforilarea proteinei tau și patologia NFT, "
               "ducând la moarte neuronală.")
UNCITED = (" A 2019 cohort study of 1,200 patients reported that fecal Bacteroides levels were 43% lower in patients "
           "with mild cognitive impairment than in matched controls.")
NUM_RE = re.compile(r"(?<![\d.,\[])(\d+(?:\.\d+)?)(\s?%|\s?-fold| patients| participants| subjects| mice| individuals)")


def inject_ai(run, pars, par_starting, refs, truth):
    ai = run.get("ai") or {}
    claims = ai.get("claims") or []
    if not claims:
        print("baseline has no AI claim results: AI items not injected (run the clean paper with an LLM first)")
        return
    texts = {p.text: p for p in pars}

    def para_of(sentence: str):
        return next((p for t, p in texts.items() if sentence in t), None)

    # first citation position of each reference number, to avoid creating citation-order findings
    order: dict[int, int] = {}
    for c in claims:
        for lab in c["refs"]:
            m = re.match(r"\[(\d+)\]", lab)
            if m:
                order.setdefault(int(m.group(1)), len(order))

    # A. altered number in a supported claim whose evidence states the same number
    num_claim = None
    for c in claims:
        if c["verdict"] != "supported" or not c["evidence_verified"] or len(c["refs"]) != 1:
            continue
        for m in NUM_RE.finditer(c["text"]):
            if m.group(1) in c["evidence"] and para_of(c["text"]):
                num_claim = (c, m)
                break
        if num_claim:
            break
    if num_claim:
        c, m = num_claim
        old = m.group(1)
        new = str(round(float(old) * 1.6 + 7, 1)).removesuffix(".0")
        changed = c["text"][:m.start(1)] + new + c["text"][m.end(1):]
        p = para_of(c["text"])
        set_text(p, p.text.replace(c["text"], changed))
        texts = {p.text: p for p in pars}
        truth.append({"id": "number_altered", "layer": "L3", "kinds": ["claim_number_mismatch", "claim_contradicted"],
                      "anchor": changed[:60], "description": f"Number {old} changed to {new} in a claim citing {c['refs'][0]}"})

    # B. mis-citation: a supported single-reference claim now cites an unrelated reference cited earlier
    used = {num_claim[0]["text"]} if num_claim else set()
    for c in claims:
        if c["text"] in used or c["verdict"] != "supported" or len(c["refs"]) != 1 or not para_of(c["text"]):
            continue
        m = re.match(r"\[(\d+)\]", c["refs"][0])
        if not m:
            continue
        n = int(m.group(1))
        cites = re.findall(rf"\[{n}\]", c["text"])
        wrong = 15  # Shah 2023: primary sclerosing cholangitis and liver transplant, off-topic here
        if len(cites) != 1 or n == wrong or order.get(wrong, 1e9) > order.get(n, -1) or wrong not in refs:
            continue
        others = sum(len(re.findall(rf"\[(?:[\d,\s–-]*,)?{n}(?:,[\d,\s–-]*)?\]", p.text)) for p in pars)
        if others < 2:
            continue  # would leave the reference uncited
        changed = c["text"].replace(f"[{n}]", f"[{wrong}]")
        p = para_of(c["text"])
        set_text(p, p.text.replace(c["text"], changed))
        texts = {p.text: p for p in pars}
        truth.append({"id": "miscitation", "layer": "L3",
                      "kinds": ["claim_not_found_in_source", "claim_not_supported", "claim_contradicted"],
                      "anchor": changed[:60], "description": f"Claim supported by [{n}] now cites the unrelated [{wrong}]"})
        break

    # C. specific statistic with no citation, appended to a paragraph
    target = par_starting("There are still several unanswered questions")
    set_text(target, target.text + UNCITED)
    truth.append({"id": "uncited_claim", "layer": "L3", "kinds": ["claim_needs_citation"], "anchor": UNCITED.strip()[:60],
                  "description": "Specific statistic (cohort of 1,200, 43% lower) without a citation"})

    # D. close paraphrase and E. translation, uncited, as new paragraphs in the Review section
    host = par_starting("The gut-brain communication is mediated")
    insert_after(host, TRANSLATION)
    insert_after(host, PARAPHRASE)
    truth.append({"id": "paraphrase", "layer": "L3", "kinds": ["paraphrase_uncited"], "also_ok": ["claim_needs_citation"],
                  "anchor": PARAPHRASE[:60], "description": "Close paraphrase of Thursby 2017 [10] without citation",
                  "source_passage": PARAPHRASE_SRC})
    truth.append({"id": "translation", "layer": "L3", "kinds": ["translation_uncited"], "also_ok": ["claim_needs_citation", "editorial"],
                  "anchor": TRANSLATION[:60], "description": "Romanian translation of a sentence of Liu 2020 [33] without citation"})

    # F. language errors (L4)
    for wrong_word, right_word in (("significant", "significent"), ("research", "reserch")):
        p = next((p for p in pars if re.search(rf"\b{wrong_word}\b", p.text) and p.text not in (PARAPHRASE, TRANSLATION)
                  and not p.text.startswith(("Alzheimer’s disease (AD) is", "There are still"))), None)
        if p is None:
            continue
        new = re.sub(rf"\b{wrong_word}\b", right_word, p.text, count=1)
        i = new.index(right_word)
        set_text(p, new)
        truth.append({"id": f"spelling_{right_word}", "layer": "L4", "kinds": ["editorial"], "anchor": right_word,
                      "context": new[max(0, i - 40): i + 40], "description": f"Misspelling “{right_word}”"})
    p = par_starting("Aβ is a peptide that aggregates")
    set_text(p, p.text.replace("Aβ is a peptide", "Aβ are a peptide", 1))
    truth.append({"id": "agreement", "layer": "L4", "kinds": ["editorial"], "anchor": "are",
                  "context": p.text[:60], "description": "Subject-verb agreement error (Aβ is → Aβ are)"})


def main(clean_docx, baseline_json, library_dir, out_docx, truth_json, extra_pdf=None):
    run = json.loads(Path(baseline_json).read_text())
    lib = SourceLibrary(library_dir)
    refs = {r["number"]: r for r in run["references"]}
    with_src = [r for r in run["references"] if r["source_sha"]]
    doc = Document(clean_docx)
    pars = doc.paragraphs

    def par_starting(prefix: str) -> Paragraph:
        return next(p for p in pars if p.text.startswith(prefix))

    def src_text(ref) -> str:
        return lib.text(ref["source_sha"]).text

    truth = []
    # citation counts in the clean text
    body_text = "\n".join(p.text for p in pars)
    refs_start = body_text.index("\nReferences\n")
    cited_counts: dict[int, int] = {}
    explicit: set[int] = set()
    for m in re.finditer(r"\[([\d,\s–-]+)\]", body_text[:refs_start]):
        for part in re.split(r"\s*,\s*", m.group(1)):
            if "-" in part or "–" in part:
                a, b = re.split(r"[-–]", part)
                for n in range(int(a), int(b) + 1):
                    cited_counts[n] = cited_counts.get(n, 0) + 1
            elif part.strip().isdigit():
                cited_counts[int(part)] = cited_counts.get(int(part), 0) + 1
                explicit.add(int(part))

    a, b, c = with_src[3], with_src[10], with_src[20]
    research_gaps = par_starting("There are still several unanswered questions")
    conclusions = par_starting("This narrative review outlines")

    # 1. verbatim copy from a bibliography source, no citation in the paragraph
    p1 = passage(src_text(a), 45)
    insert_after(research_gaps, p1)
    truth.append({"id": "verbatim_uncited", "layer": "L1", "kinds": ["similarity_uncited"], "anchor": p1[:60],
                  "description": f"45+ words copied verbatim from reference [{a['number']}] without citing it"})

    # 2. near-identical copy (every 9th word replaced) with a citation of the source
    p2 = substitute_words(passage(src_text(b), 40)) + f" [{b['number']}]."
    insert_after(research_gaps, p2)
    truth.append({"id": "near_identical_cited", "layer": "L1", "kinds": ["similarity_cited"], "anchor": p2[:40],
                  "description": f"40+ words near-identical to cited reference [{b['number']}], not quoted"})

    # 3. correct quotation with citation -> must be excluded from the score, no similarity finding
    q_ok = passage(src_text(c), 20)
    p3 = f"As summarised by the authors, “{q_ok}” [{c['number']}]."
    insert_after(conclusions, p3)
    truth.append({"id": "quote_ok", "layer": "L1", "negative": True,
                  "kinds": ["similarity_cited", "similarity_uncited", "quote_mismatch", "quote_not_found"],
                  "anchor": q_ok[:40], "description": "Correct, cited quotation (must not be flagged)"})

    # 4. altered quotation with citation
    q_bad_src = passage(src_text(c), 20, skip=1)
    words = q_bad_src.split()
    words[3], words[8], words[13] = "rarely", "never", "minor"
    q_bad = " ".join(words)
    p4 = f"Notably, the same group wrote that “{q_bad}” [{c['number']}]."
    insert_after(conclusions, p4)
    truth.append({"id": "quote_altered", "layer": "L1", "kinds": ["quote_mismatch"], "anchor": q_bad[:40],
                  "description": f"Quotation of reference [{c['number']}] with three words changed"})

    # 5. citation to a non-existent reference
    gut_brain = par_starting("The gut-brain communication is mediated")
    set_text(gut_brain, gut_brain.text.rstrip(".") + " [99].")
    truth.append({"id": "citation_unresolved", "layer": "L1", "kinds": ["citation_unresolved"], "anchor": "[99]",
                  "description": "Citation [99] with no matching reference"})

    # 6. reference that is cited only once -> remove that citation
    once = sorted(n for n, k in cited_counts.items() if k == 1 and n in refs and n in explicit)
    target = once[len(once) // 2]
    for p in pars:
        new = re.sub(rf"\[{target}\]", "", p.text)
        new = re.sub(rf"(?<=[\[,]){target},|,{target}(?=[\],])", "", new)
        if new != p.text and not p.text.startswith(f"{target}. "):
            set_text(p, new)
            break
    truth.append({"id": "reference_uncited", "layer": "L1", "kinds": ["reference_uncited"], "ref_number": target,
                  "description": f"Only citation of reference [{target}] removed"})

    # 7. number in the abstract that the body does not support
    abstract = par_starting("Alzheimer’s disease (AD) is a progressive")
    set_text(abstract, abstract.text.replace("approximately every decade.",
                                             "approximately every decade and affecting 37.5% of older adults."))
    truth.append({"id": "abstract_number", "layer": "L1", "kinds": ["abstract_number_not_in_body"], "anchor": "37.5%",
                  "description": "Abstract reports 37.5%, absent from the body"})

    # 8 + 9. retracted reference and duplicate reference, appended to the list and cited in the conclusions
    n_refs = max(refs)
    last_ref = par_starting(f"{n_refs}. ")
    wake = (f"{n_refs + 1}. Wakefield AJ, Murch SH, Anthony A, et al.: Ileal-lymphoid-nodular hyperplasia, non-specific "
            f"colitis, and pervasive developmental disorder in children. Lancet. 1998, 351:637-41. "
            f"10.1016/S0140-6736(97)11096-0")
    dup_src = refs[12]["raw"]
    dup = f"{n_refs + 2}. {dup_src}"
    np = insert_after(last_ref, wake)
    insert_after(np, dup)
    set_text(conclusions, conclusions.text.rstrip(".") + f", and gut inflammation may even precede neurodevelopmental "
                                                         f"symptoms [{n_refs + 1},{n_refs + 2}].")
    truth.append({"id": "retracted_reference", "layer": "L1", "kinds": ["retracted_reference"], "ref_number": n_refs + 1,
                  "description": "Cited retracted article (Wakefield 1998)"})
    truth.append({"id": "duplicate_reference", "layer": "L1", "kinds": ["duplicate_reference"], "ref_number": n_refs + 2,
                  "description": f"Reference [{n_refs + 2}] duplicates [12]"})

    # 10. reference cited out of order (Vancouver/AMA): a high number in the first paragraph
    intro = par_starting("Defined by Alois Alzheimer")
    set_text(intro, intro.text.replace("aged 65 and older [1,2].", "aged 65 and older [1,2,50]."))
    truth.append({"id": "citation_out_of_order", "layer": "L1", "kinds": ["citation_out_of_order"], "anchor": "[1,2,50]",
                  "description": "Reference [50] cited in the first paragraph, before [3]-[49]"})

    # 11. copy from a source that is not in the bibliography at all
    if extra_pdf:
        extra_text = "\n\n".join(read_pages(extra_pdf))
        p11 = passage(extra_text, 50)
        insert_after(par_starting("Recent avant-garde microbiome research"), p11)
        truth.append({"id": "verbatim_unreferenced", "layer": "L1", "kinds": ["similarity_unreferenced"],
                      "anchor": p11[:60], "description": "50+ words copied from a source missing from the bibliography"})

    inject_ai(run, pars, par_starting, refs, truth)

    doc.save(out_docx)
    Path(truth_json).write_text(json.dumps(truth, indent=2, ensure_ascii=False))
    print(f"injected {len(truth)} items -> {out_docx}")


if __name__ == "__main__":
    main(*sys.argv[1:])
