from docx import Document as NewDocx

from review_engine.config import SimilarityConfig, load_profile
from review_engine.detect.normalize import fold, tokenize
from review_engine.detect.quotes import quoted_spans
from review_engine.detect.references import check as check_refs
from review_engine.detect.similarity import _extend
from review_engine.detect.winnow import kgram_hashes, winnow
from review_engine.ingest.bibliography import clean_doi, guess_title, parse_entry, split_entries
from review_engine.ingest.citations import expand_numbers
from review_engine.ingest.loader import load_document


def test_fold_and_tokenize_keep_offsets():
    assert fold("Științe ÉTÉ") == "stiinte ete"
    toks = tokenize("Blood-brain barrier disruption.", "en")
    assert [t.norm for t in toks] == ["blood", "brain", "barrier", "disrupt"]
    assert toks[2].start == 12 and toks[2].end == 19


def test_kgram_hashes_are_stable_and_winnowing_guarantee():
    words = "the quick brown fox jumps over the lazy dog again and again".split()
    assert kgram_hashes(words, 5) == kgram_hashes(list(words), 5)
    fps = winnow(kgram_hashes(words, 5), 4)
    positions = [p for _, p in fps]
    # every window of 4 consecutive hashes contains a selected fingerprint
    for start in range(len(words) - 5 + 1 - 4 + 1):
        assert any(start <= p < start + 4 for p in positions)


def test_extend_resynchronises_over_small_edits():
    P = "a b c d e f g h i j k l".split()
    S = "a b c x d e f g h y i j k l".split()  # one insertion, one substitution-ish
    pe, se, matched = _extend(P, S, 0, 0, 3)
    assert pe == len(P) and se == len(S) and matched == len(P)


def test_expand_numbers():
    assert expand_numbers("1, 3-5,8") == [1, 3, 4, 5, 8]
    assert expand_numbers("36- 38") == [36, 37, 38]


def test_split_numbered_references_merged_by_pdf_layout():
    blocks = ["1. Kumar A: Alzheimer disease. StatPearls; 2024.",
              "2. Schachter AS: Alzheimer's disease. Dialogues Clin Neurosci. 2000, 2:91-100. 10.1/x 3. Gustavsson A: "
              "Global estimates. Alzheimers Dement. 2023, 19:658-70. 4. 2020 Alzheimer's disease facts and figures."]
    entries = split_entries(blocks)
    assert [n for n, _ in entries] == [1, 2, 3, 4]


def test_parse_entry_ama_and_doi_cleanup():
    r = parse_entry(1, 1, "Sun J, Xu J, et al.: Fecal microbiota transplantation alleviated AD-like pathogenesis. "
                          "Transl Psychiatry. 2019, 9:189. 10.1038/s41398-019-0525-3.")
    assert r.doi == "10.1038/s41398-019-0525-3"
    assert r.year == "2019" and r.first_author == "Sun"
    assert r.title.startswith("Fecal microbiota transplantation")
    assert clean_doi("10.1016/S0140-6736(97)11096-0).") == "10.1016/s0140-6736(97)11096-0"
    assert guess_title("Smith, J. (2020). A study of things. Journal, 3, 1-2.") == "A study of things"


def test_guess_title_vancouver_author_block():
    # the whole author list is skipped, not just the first author
    assert guess_title("Larsen JH, Moore SC, van der Berg F, Silva Costa N, Novak V. Interaction between age and "
                       "recovery after surgery. Int J Surg Res. 2022;38:1-10.") == "Interaction between age and recovery after surgery"
    # a colon inside a Vancouver title is not mistaken for the AMA author separator
    assert guess_title("Tanaka M, Ito T, et al. Organ damage: staging in sepsis. Crit Care Rep. 2023;19:1.") == "Organ damage: staging in sepsis"
    # accented and 4-letter initials, group authors after "et al."
    assert guess_title("Lindqvist E, Kovács É. Distribution of diffuse liver steatosis. Open Med. 2021;13.") == "Distribution of diffuse liver steatosis"
    assert guess_title("Souza JHSM, Pereira LMMF, et al. Tissue changes by histology. Rev Bras Pathol. 2020.") == "Tissue changes by histology"
    assert guess_title("Garcia-Moreno S, Lopez Ruiz D, et al.; EXAMPLE Investigators. Metformin in elderly patients. "
                       "J Clin Trials. 2019.") == "Metformin in elderly patients"


def test_author_year_pdf_entries_split_and_years():
    from review_engine.ingest.bibliography import pick_year
    blocks = ["Bravo, A. J., Sotelo, M., and Read, J. P. (2019). Depressive symptoms. Drug Alcohol Depend. 204:107558. "
              "doi: 10.1016/j. drugalcdep.2019.107558 Cova, F., and Rincón, P. (2007). Rumiación. Rev. Psicol. 24, 1–3. "
              "doi: 10.4067/", "S0718-48082007000200001", "World Health Organization (2014). Preventing suicide: "
              "a global imperative. Geneva: WHO. Wong, Q. J. (2019). Repetitive thinking. Behav. Ther. 50, 571–581."]
    entries = [e for _, e in split_entries(blocks)]
    assert [e.split(",")[0].split(" (")[0] for e in entries] == ["Bravo", "Cova", "World Health Organization", "Wong"]
    assert parse_entry(0, None, entries[0]).doi == "10.1016/j.drugalcdep.2019.107558"
    assert parse_entry(1, None, entries[1]).doi == "10.4067/s0718-48082007000200001"
    r = parse_entry(2, None, "Jimmy Lei Ba, Jamie Ryan Kiros, and Geoffrey E Hinton. Layer normalization. "
                             "arXiv preprint arXiv:1607.06450, 2016.")
    assert (r.year, r.first_author, r.title) == ("2016", "Ba", "Layer normalization")
    assert parse_entry(3, None, "Pimentel, M. (2011). Efectos. Terap. Psicol. 29, 43–52. doi: 10.4067/s0718-4808201 "
                                "1000100005").doi == "10.4067/s0718-48082011000100005"
    assert pick_year("McKee PA, Kannel WB. The Framingham study. N Engl J Med. 1971; 285: 1441-1446.") == "1971"
    assert pick_year("Denny Britz and Quoc V. Le. Massive exploration. CoRR, abs/1703.03906, 2017.") == "2017"


def test_author_year_citation_needs_names():
    from review_engine.ingest.citations import _author_year_parts
    assert _author_year_parts("Certificate number CB1123- 2022") == []
    assert _author_year_parts("World Health Organization, 2014; Norton and Paulus, 2016") == [
        ("World", "2014"), ("Norton", "2016")]
    assert _author_year_parts("January 2020") == []
    from review_engine.ingest.citations import NARRATIVE_RE, _author_key
    m = NARRATIVE_RE.search("as Łukasz’s (2019) study showed")
    assert _author_key(m.group(1)) == "Łukasz"


def test_quoted_spans_nested():
    text = 'He wrote “the term “gut-brain axis” is broad and well established” [3].'
    spans = quoted_spans(text)
    assert len(spans) == 1 and text[spans[0][0]] == "“" and text[spans[0][1] - 1] == "”"


def _docx(tmp_path, paragraphs, refs):
    d = NewDocx()
    d.add_heading("A test paper", 0)
    d.add_heading("Introduction", 1)
    for p in paragraphs:
        d.add_paragraph(p)
    d.add_heading("References", 1)
    for i, r in enumerate(refs, start=1):
        d.add_paragraph(f"{i}. {r}")
    path = tmp_path / "paper.docx"
    d.save(path)
    return path


def test_docx_loader_and_citation_checks(tmp_path):
    path = _docx(tmp_path,
                 ["Gut microbes influence the brain [1]. Diet matters [3,2]. Unknown claim [9]."],
                 ["Ann A: First work. J One. 2020, 1:1.", "Bob B: Second work. J Two. 2021, 2:2.",
                  "Cid C: Third work. J Three. 2022, 3:3.", "Dan D: Never cited work. J Four. 2023, 4:4."])
    doc = load_document(path, load_profile("medical-narrative-review"))
    assert doc.citation_style == "numeric" and len(doc.references) == 4
    kinds = sorted(f.kind for f in check_refs(doc, "sequential"))
    assert kinds == ["citation_out_of_order", "citation_unresolved", "reference_uncited"]


def test_docx_reads_hyperlinks_insertions_and_content_controls(tmp_path):
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls

    from review_engine.ingest.docx_reader import read_blocks
    d = NewDocx()
    p = d.add_paragraph("See ")
    p._p.append(parse_xml(f'<w:hyperlink {nsdecls("w")}><w:r><w:t>the guideline</w:t></w:r></w:hyperlink>'))
    p._p.append(parse_xml(f'<w:ins {nsdecls("w")} w:id="1" w:author="x"><w:r><w:t xml:space="preserve"> now</w:t></w:r></w:ins>'))
    p._p.append(parse_xml(f'<w:del {nsdecls("w")} w:id="2" w:author="x"><w:r><w:delText> old</w:delText></w:r></w:del>'))
    p.add_run(" [1].")
    d.element.body.insert(0, parse_xml(
        f'<w:sdt {nsdecls("w")}><w:sdtContent><w:p><w:r><w:t>Inside a control.</w:t></w:r></w:p></w:sdtContent></w:sdt>'))
    path = tmp_path / "x.docx"
    d.save(path)
    assert [b["text"] for b in read_blocks(path)] == ["Inside a control.", "See the guideline now [1]."]


def test_parse_health_replaces_citation_noise(tmp_path):
    from review_engine.review.pipeline import _parse_health
    path = _docx(tmp_path, ["Claim one [1]. Claim two [2]."] * 3, [f"Author{i} A: Work {i}. J. 2020." for i in range(1, 13)])
    doc = load_document(path, load_profile("medical-narrative-review"))
    out = _parse_health(doc, check_refs(doc, "sequential"))  # 10 of 12 references uncited
    assert [f.kind for f in out] == ["parse_warning"] and out[0].data["suppressed"] == 10


def test_unstyled_references_heading(tmp_path):
    d = NewDocx()
    d.add_heading("Introduction", 1)
    d.add_paragraph("Gut microbes influence the brain [1].")
    d.add_paragraph("References:")
    for i in (1, 2, 3):
        d.add_paragraph(f"{i}. Ann A: Work {i}. J One. 2020, 1:1.")
    path = tmp_path / "p.docx"
    d.save(path)
    doc = load_document(path, load_profile("generic"))
    assert [r.number for r in doc.references] == [1, 2, 3]


def test_profiles_load_and_section_rules(tmp_path):
    import re

    from review_engine.detect import rules
    from review_engine.service import list_profiles
    ids = [p["id"] for p in list_profiles()]
    assert ids[0] == "generic" and {"rct", "systematic-review", "thesis", "case-report"} <= set(ids)
    for i in ids:
        pr = load_profile(i)
        for r in pr.required_sections + pr.required_mentions:
            re.compile(r.pattern, re.I)
    doc = load_document(_docx(tmp_path, ["We searched PubMed. This review aims to summarise the field."], ["A A: W. J. 2020."]),
                        load_profile("medical-narrative-review"))
    kinds = {f.kind for f in rules.check(doc, load_profile("medical-narrative-review"))}
    assert "missing_section:introduction" not in kinds and "missing_section:abstract" in kinds


def test_default_config_is_hashable():
    from review_engine.config import RunConfig
    cfg = RunConfig()
    assert len(cfg.hash(load_profile("generic"))) == 16
    assert SimilarityConfig().k + SimilarityConfig().window - 1 <= SimilarityConfig().min_words


def test_plain_groups_and_safe_markdown():
    from review_engine.report.html import md
    from review_engine.report.labels import category_of, group_of
    assert group_of("claim_contradicted", "major") == "fix" and group_of("editorial", "major") == "language"
    assert group_of("parse_warning", "info") is None and group_of("missing_section:aim", "minor") == "check"
    assert category_of("similarity_uncited") == "Copied text" and category_of("retracted_reference") == "Reference list"
    out = str(md("**Accuracy:** see <b>x</b>\n- one\n- **two**"))
    assert out.startswith("<b>Accuracy:</b> see &lt;b&gt;x&lt;/b&gt;") and "<ul><li>one</li><li><b>two</b></li></ul>" in out


# ---- citation linking (rules measured in eval/citations.py) -----------------------------------------
def _ay_docx(tmp_path, paragraphs, refs):
    d = NewDocx()
    d.add_heading("A test paper", 0)
    d.add_heading("Introduction", 1)
    for p in paragraphs:
        d.add_paragraph(p)
    d.add_heading("References", 1)
    for r in refs:
        d.add_paragraph(r)
    path = tmp_path / "paper.docx"
    d.save(path)
    return path


AY_REFS = ["Zhou, P. (2020). A single-author study. Journal One, 1, 1-2.",
           "Zhou, Q., Li, R., & Wang, S. (2020). A group study. Journal Two, 2, 3-4.",
           "Morrison, A., & Kent, B. (2018). Another work. Journal Three, 3, 5-6.",
           "Fischer, T. (2015). Old work. Journal Four, 4, 7-8."]


def test_author_year_ties_typos_pages_and_possessives(tmp_path):
    from review_engine.detect.references import resolve_detail
    path = _ay_docx(tmp_path, [
        "One author found this (Zhou, 2020). A group found that (Zhou et al., 2020).",
        "Morrison’s (2018, p. 12) view differs. Fischer (2015: 627–629) agreed.",
        "A misspelt name (Morison & Kent, 2018) and a wrong year (Fischer, 2016).",
    ], AY_REFS)
    doc = load_document(path, load_profile("medical-narrative-review"))
    assert doc.citation_style == "author_year" and len(doc.references) == 4
    d = resolve_detail(doc)
    links = [sorted(x) for x in d.resolved]
    assert links[:2] == [[1], [2]] and [3] in links and [4] in links  # 1-based reference indices
    assert not d.unresolved and not d.ties
    assert len(d.near) == 2  # the typo and the year are linked, but reported
    kinds = [f.kind for f in check_refs(doc)]
    assert kinds.count("citation_mismatch") == 2 and "citation_unresolved" not in kinds


def test_numeric_citation_rules():
    from review_engine.ingest.citations import _data_not_citation, math_superscript
    assert math_superscript("R", " = 0.4") and math_superscript("variance (I", ") was")
    assert not math_superscript("as shown", " in")
    assert _data_not_citation("0,42–195,1", 40)  # a decimal-comma interval
    assert _data_not_citation("0", 40) and _data_not_citation("300", 40)
    assert not _data_not_citation("3–5", 40)


def test_paren_numeric_and_footnote_superscripts(tmp_path):
    refs = [f"Author{i} A: Work {i}. J {i}. 2020, {i}:{i}." for i in range(1, 6)]
    path = _docx(tmp_path, ["Microbes matter (1). Diet too (2, 3). And sleep (4). Also stress (5)."], refs)
    doc = load_document(path, load_profile("medical-narrative-review"))
    assert doc.citation_style == "numeric"
    assert [c.numbers for c in doc.citations] == [[1], [2, 3], [4], [5]]


def test_vancouver_numbers_without_dot_and_how_to_cite(tmp_path):
    entries = split_entries(["1 Ma Y, Li Z. A study. J One. 2020;1:1.",
                             "2 Lee K, Park J. Another. J Two. 2021;2:2.",
                             "3 Kim S. A third. J Three. 2022;3:3."], lines=False)
    assert [n for n, _ in entries] == [1, 2, 3]
    path = _docx(tmp_path, ["A claim [1]."], ["Ann A: First work. J One. 2020, 1:1."])
    d = NewDocx(path)
    d.add_paragraph("How to cite this article: Doe J. A test paper. J Test. 2024;1:1.")
    d.save(path)
    doc = load_document(path, load_profile("medical-narrative-review"))
    assert len(doc.references) == 1


def test_ai_links_open_citations_only_to_candidates(tmp_path):
    from review_engine.ai.citelink import link_unresolved
    from review_engine.config import LLMConfig
    from review_engine.detect.references import resolve_detail

    class Fake:
        cfg = LLMConfig(model="fake", embed_model="", parallel=1)

        def __init__(self, choice):
            self.choice, self.asked = choice, []

        def chat_json(self, task, version, system, user, schema, max_tokens=1024):
            self.asked.append(user)
            return {"choice": self.choice}

    refs = AY_REFS + ["Morrisan, C. (2018). A near name, same year. Journal Five, 5, 9-10."]
    path = _ay_docx(tmp_path, ["A claim (Morrisen, 2018). Others agree (Morrison & Kent, 2018)."], refs)
    doc = load_document(path, load_profile("medical-narrative-review"))
    d = resolve_detail(doc)
    assert len(d.open) == 1  # two near candidates: the rules do not pick
    assert link_unresolved(doc, Fake(9)) == {"asked": 1, "linked": 0}  # out of range: left alone
    fake = Fake(1)
    assert link_unresolved(doc, fake) == {"asked": 1, "linked": 1}
    assert "Morrisen" in fake.asked[0]
    d = resolve_detail(doc)
    assert not d.open and not d.unresolved
    assert [f.kind for f in check_refs(doc)].count("citation_mismatch") == 1
