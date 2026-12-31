"""AI-layer tests that need no LLM server: parsing, verification, chunking, retrieval, the stage logic
with a scripted fake client, caching, and the annotated DOCX output."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from review_engine.ai import sentences
from review_engine.ai.client import LLMClient, parse_json
from review_engine.ai.index import BM25, body_end, make_chunks
from review_engine.ai.stage import AIContext, AIStage
from review_engine.ai.verify import locate
from review_engine.config import LLMConfig, Profile
from review_engine.model import Citation, Document, Paragraph, ParagraphKind
from review_engine.review.findings import Evidence, Finding, Location, Severity


# ---- parsing & verification -----------------------------------------------------------------------
def test_parse_json_variants():
    assert parse_json('{"a": 1}') == {"a": 1}
    assert parse_json('```json\n{"a": 2}\n```') == {"a": 2}
    assert parse_json('<think>hmm {"x":0}</think>Here: {"a": 3} trailing') == {"a": 3}
    with pytest.raises(ValueError):
        parse_json("no json here")


def test_locate_exact_normalised_fuzzy_and_reject():
    text = "The gut “microbiota”  influences cognition in mice (n = 12)."
    s, e, score = locate("influences cognition", text)
    assert text[s:e] == "influences cognition" and score == 100
    s, e, score = locate('the gut "microbiota" influences', text)
    assert text[s:e].startswith("The gut") and score >= 99
    s, e, score = locate("the gut microbiota influence cognition in mice", text)
    assert 90 <= score < 100 and "cognition in mice" in text[s:e]
    assert locate("completely unrelated invented sentence here", text) is None
    assert locate("ab", text) is None


def test_sentence_splitter():
    t = ("Smith et al. showed a 2.5-fold rise (Fig. 2). This was confirmed [12]. Next, J. Doe found that flora "
         "matters.[3,4] However, e.g. mice differ! Really?")
    got = [t[a:b] for a, b in sentences.split(t)]
    assert got == ["Smith et al. showed a 2.5-fold rise (Fig. 2).", "This was confirmed [12].",
                   "Next, J. Doe found that flora matters.[3,4]", "However, e.g. mice differ!", "Really?"]


# ---- chunking & retrieval -------------------------------------------------------------------------
def test_chunks_skip_reference_list_and_cover_body():
    body = " ".join(f"Sentence number {i} talks about microbiota and the brain axis." for i in range(60))
    text = body + "\nReferences\n1. Doe J. Some cited title. 2020."
    assert text[:body_end(text)].strip() == body
    chunks = make_chunks("s", text, lambda off: 1, max_words=50)
    assert chunks and all("Doe J" not in c.text for c in chunks)
    assert all(len(c.text.split()) <= 60 for c in chunks)
    assert body[chunks[0].start:chunks[0].end] == chunks[0].text
    # windows overlap by one sentence and cover the whole body
    assert chunks[-1].end == len(body)


def test_bm25_ranks_relevant_doc_first():
    bm = BM25([["microbiota", "brain"], ["stock", "market"], ["microbiota", "gut", "brain", "axis"]])
    s = bm.scores(["gut", "axis"])
    assert int(np.argmax(s)) == 2 and s[1] == 0


# ---- client cache (fake transport) -----------------------------------------------------------------
class _Resp:
    def __init__(self, data, status=200):
        self._d, self.status_code = data, status

    def json(self):
        return self._d

    @property
    def text(self):
        return json.dumps(self._d)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


def test_client_caches_and_falls_back_without_schema(tmp_path, monkeypatch):
    c = LLMClient(LLMConfig(model="m", base_url="http://x/v1"), tmp_path / "c.sqlite3")
    monkeypatch.setattr(c, "fingerprint", lambda m: "fp")
    posts = []

    def post(url, json=None):  # noqa: A002
        posts.append(json)
        if "response_format" in json:
            return _Resp({"error": "response_format json_schema is not supported"}, 400)
        return _Resp({"choices": [{"message": {"content": 'Sure: {"ok": true}'}}]})

    monkeypatch.setattr(c._http, "post", post)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    assert c.chat_json("t", "1", "sys", "user", schema) == {"ok": True}
    assert len(posts) == 2 and "JSON schema" in posts[1]["messages"][0]["content"]
    assert c.chat_json("t", "1", "sys", "user", schema) == {"ok": True}
    assert len(posts) == 2  # second call served from cache
    assert [x.cached for x in c.calls] == [False, True]
    # a new prompt version is a new cache key
    c.chat_json("t", "2", "sys", "user", schema)
    assert len(posts) == 3
    c.close()


def test_capture_records_answered_calls_only_when_enabled(tmp_path, monkeypatch):
    c = LLMClient(LLMConfig(model="m", base_url="http://x/v1"), tmp_path / "c.sqlite3")
    monkeypatch.setattr(c, "fingerprint", lambda m: "fp")
    monkeypatch.setattr(c._http, "post", lambda url, json=None: _Resp({"choices": [{"message": {"content": '{"ok": true}'}}]}))
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    monkeypatch.delenv("ONYOURBOX_REVIEW_CAPTURE", raising=False)
    c.chat_json("t", "1", "sys", "user0", schema)  # capture off: nothing written
    out = tmp_path / "cap.jsonl"
    monkeypatch.setenv("ONYOURBOX_REVIEW_CAPTURE", str(out))
    monkeypatch.setenv("ONYOURBOX_REVIEW_CAPTURE_TAG", "PMC1")
    c.chat_json("t", "1", "sys", "user1", schema)
    c.chat_json("t", "1", "sys", "user1", schema)  # cache hit is recorded too
    lines = [json.loads(x) for x in out.read_text().splitlines()]
    assert [x["cached"] for x in lines] == [False, True]
    assert lines[0]["tag"] == "PMC1" and lines[0]["user"] == "user1" and lines[0]["system"] == "sys"
    assert lines[0]["response"] == {"ok": True} and lines[0]["schema"] == schema and lines[0]["structured"] is True
    c.close()


# ---- stage logic with a scripted client -------------------------------------------------------------
class FakeClient:
    def __init__(self, replies: dict[str, list]):
        self.cfg = LLMConfig(model="fake", embed_model="", tier="small", parallel=2)
        self.replies = replies
        self.seen: list[tuple[str, str]] = []

    def chat_json(self, task, version, system, user, schema, max_tokens=1024):
        self.seen.append((task, user))
        return self.replies[task].pop(0)

    def fingerprint(self, m):
        return "fp"


def _doc() -> Document:
    p1 = ("The microbiota influences amyloid deposition in mice [1]. Around 75% of patients have dysbiosis. "
          "This proportion is higher in women [2]. We think this matters.")
    paras = [
        Paragraph(id="p0000", section="", kind=ParagraphKind.heading, text="Title", level=0),
        Paragraph(id="p0001", section="Review", kind=ParagraphKind.heading, text="Review", level=1),
        Paragraph(id="p0002", section="Review", kind=ParagraphKind.body, text=p1),
    ]
    cites = [Citation(paragraph_id="p0002", start=p1.index("[1]"), end=p1.index("[1]") + 3, raw="[1]", style="numeric", numbers=[1]),
             Citation(paragraph_id="p0002", start=p1.index("[2]"), end=p1.index("[2]") + 3, raw="[2]", style="numeric", numbers=[2])]
    return Document(path="x.docx", format="docx", sha256="0", title="Title", paragraphs=paras, citations=cites)


def _stage(client) -> AIStage:
    doc = _doc()
    ctx = AIContext(doc=doc, lang="en", profile=Profile(id="t", title="narrative review"), lib=None, source_shas=[],
                    ref_src={}, resolved=[[1], [2]], matches=[], skip=set(), src_label=lambda s: s)
    return AIStage(ctx, client, lambda m: None)


def test_uncited_claims_are_anchored_and_guarded():
    client = FakeClient({"uncited_claims": [{"claims": [
        {"sentence": "Around 75% of patients have dysbiosis.", "reason": "statistic"},       # next sentence cites -> dropped
        {"sentence": "We think this matters.", "reason": "opinion"},                           # kept (no cite nearby)
        {"sentence": "A sentence the model invented.", "reason": "hallucinated"},              # not in text -> dropped
        {"sentence": "The microbiota influences amyloid deposition in mice", "reason": "x"},   # cited -> dropped
    ]}]})
    st = _stage(client)
    st.uncited_claims()
    assert [f.location.text for f in st.findings] == ["We think this matters."]
    assert st.stats["uncited_claims"] == {"dropped_cited": 2, "unverified": 1, "reported": 1}


def test_editorial_drops_unanchored_and_noop_spans():
    client = FakeClient({"editorial": [{"issues": [
        {"span": "influences amyloid", "replacement": "influences amyloid", "category": "grammar", "explanation": "no-op"},
        {"span": "This proportion is higher", "replacement": "This proportion was higher", "category": "grammar", "explanation": "tense"},
        {"span": "not in the paragraph at all", "replacement": "x", "category": "spelling", "explanation": "?"},
    ]}]})
    st = _stage(client)
    st.editorial()
    assert len(st.findings) == 1
    f = st.findings[0]
    assert f.location.text == "This proportion is higher" and f.layer == "L4" and f.origin == "ai"
    assert st.stats["editorial"] == {"no_change": 1, "reported": 1, "unverified": 1}


def test_invented_categories_do_not_stop_the_review():
    # servers without structured output can answer a category outside the list; conform() turns it into None
    client = FakeClient({
        "editorial": [{"issues": [{"span": "This proportion is higher", "replacement": "This proportion was higher",
                                   "category": "verb tense", "explanation": "tense"}]}],
        "section_critique": [{"comments": [{"quote": "We think this matters.", "comment": "Why?",
                                            "category": "vagueness", "importance": "major"}]}]})
    st = _stage(client)
    st.tier = {**st.tier, "critique": True}
    st.editorial()
    st.section_critique()
    assert [(f.kind, f.data["category"]) for f in st.findings] == [("editorial", "clarity"), ("reviewer_comment", "other")]


def test_triage_lowers_severity_but_keeps_finding():
    client = FakeClient({"similarity_triage": [
        {"verdict": "standard_wording", "explanation": "Standard method name.", "confidence": 0.9}]})
    st = _stage(client)
    p = st.ctx.doc.paragraph("p0002")
    f = Finding(kind="similarity_uncited", severity=Severity.major, title="t", message="m",
                location=Location(paragraph_id="p0002", start=0, end=30, text=p.text[:30]),
                evidence=[Evidence(source_id="s", label="[1]", text="source text")], data={"words": 20, "class": "identical"})
    st.triage([f])
    assert f.severity == Severity.info and f.ai["severity_before"] == "major" and f.ai["verdict"] == "standard_wording"
    assert ">>>" in client.seen[0][1] and "<<<" in client.seen[0][1]


def test_failed_calls_are_counted_not_fatal():
    class Failing(FakeClient):
        def chat_json(self, *a, **k):
            from review_engine.ai.client import LLMError
            raise LLMError("boom")

    st = _stage(Failing({}))
    st.uncited_claims()
    st.editorial()
    assert st.findings == [] and st.stats["uncited_claims"]["failed"] == 1 and st.stats["editorial"]["failed"] == 1


# ---- annotated DOCX --------------------------------------------------------------------------------
def test_docx_comments_anchor_exact_span(tmp_path: Path):
    from docx import Document as Docx
    from docx.oxml.ns import qn

    from review_engine.config import Profile as P
    from review_engine.ingest.loader import load_document
    from review_engine.output.annotate import write_docx

    src = tmp_path / "paper.docx"
    d = Docx()
    d.add_heading("A title", 0)
    d.add_heading("Introduction", 1)
    par = d.add_paragraph("Gut bacteria ")
    par.add_run("shape the brain").bold = True
    par.add_run(" in several ways [1].")
    d.add_heading("References", 1)
    d.add_paragraph("1. Doe J: A paper. J Test. 2020, 1:1-2.")
    d.save(src)

    doc = load_document(src, P(id="g", title="g"))
    body = next(p for p in doc.paragraphs if p.kind == ParagraphKind.body)
    s = body.text.index("bacteria shape")
    e = s + len("bacteria shape the")
    f = Finding(kind="editorial", severity=Severity.minor, title="t", message="m",
                location=Location(paragraph_id=body.id, start=s, end=e, text=body.text[s:e])).finalize()
    out = write_docx(doc, [f], tmp_path / "out.docx")
    assert out == {"file": str(tmp_path / "out.docx"), "comments": 1, "not_anchored": 0}

    d2 = Docx(str(tmp_path / "out.docx"))
    assert len(list(d2.comments)) == 1
    anchored, active = "", False
    for el in d2.element.body.iter():
        if el.tag == qn("w:commentRangeStart"):
            active = True
        elif el.tag == qn("w:commentRangeEnd"):
            active = False
        elif el.tag == qn("w:t") and active:
            anchored += el.text
    assert anchored == "bacteria shape the"
    # text and formatting of the paragraph are preserved
    p2 = [p for p in d2.paragraphs if "Gut bacteria" in p.text][0]
    assert p2.text == "Gut bacteria shape the brain in several ways [1]."
    assert any(r.bold and "brain" in r.text for r in p2.runs)
    json.dumps(out)


def test_parse_json_repairs_invalid_escapes():
    assert parse_json('{"a": "5 \\u00b5g, bad \\udefg, path C:\\x"}') == {"a": "5 µg, bad \\udefg, path C:\\x"}


def test_comment_text_strips_xml_invalid_characters():
    from review_engine.output.annotate import comment_text

    f = Finding(kind="x", severity=Severity.minor, title="t\x02", message="a\x00b",
                evidence=[Evidence(source_id="s", label="L", text="bad\x01char")])
    out = comment_text(f)
    assert "\x00" not in out and "\x01" not in out and "\x02" not in out and "ab" in out


# ---- review fixes ----------------------------------------------------------------------------------
def test_client_does_not_fall_back_on_unrelated_400(tmp_path, monkeypatch):
    from review_engine.ai.client import LLMError

    c = LLMClient(LLMConfig(model="m", base_url="http://x/v1"), tmp_path / "c.sqlite3")
    monkeypatch.setattr(c, "fingerprint", lambda m: "fp")
    posts = []
    monkeypatch.setattr(c._http, "post", lambda url, json=None: posts.append(1) or _Resp({"error": "context length exceeded"}, 400))
    with pytest.raises(LLMError):
        c.chat_json("t", "1", "s", "u", {"type": "object", "properties": {}})
    assert len(posts) == 1 and c.calls[-1].ok is False
    c.close()


def test_conform_coerces_bad_model_output():
    from review_engine.ai.stage import conform, enum, obj, STR

    schema = obj({"verdict": enum("a", "b"), "items": {"type": "array", "items": obj({"q": STR})},
                  "confidence": {"type": "number"}})
    assert conform([1, 2], schema) is None
    got = conform({"verdict": "zzz", "items": [{"q": 5}, "junk"], "confidence": "0.4"}, schema)
    assert got == {"verdict": None, "items": [{"q": "5"}], "confidence": 0.4}
    assert conform({}, schema) == {"verdict": None, "items": [], "confidence": None}


def test_exceptions_inside_tasks_are_contained():
    class Weird(FakeClient):
        def chat_json(self, *a, **k):
            raise KeyError("unexpected")

    st = _stage(Weird({}))
    st.uncited_claims()
    assert st.findings == [] and st.stats["uncited_claims"]["failed"] == 1 and st.errors


def test_locate_rejects_invented_tail_ambiguity_and_partial_words():
    text = "Gut bacteria shape the brain. Gut bacteria shape the brain again. Cats sleep a lot."
    assert locate("Gut bacteria shape the brain", text) is None  # ambiguous
    s, e, _ = locate("Gut bacteria shape the brain", text, region=(30, len(text)))
    assert s == 30
    assert locate("ats sleep", text) is None  # cuts through a word
    assert locate("Cats sleep a lot and also dream about fish every night", text) is None
    assert locate("Studiul a fost aprobat de comitetul de etică", "Studiul a fost aprobat de comitetul de etică.")
    assert locate("Studiul ţine cont de", "Studiul ține cont de vârstă.")  # cedilla vs comma-below


def test_citation_belongs_to_its_own_sentence_only():
    st = _stage(FakeClient({}))
    p = st.ctx.doc.paragraph("p0002")
    sp = st.sents["p0002"]
    second = next(k for k, (a, b) in enumerate(sp) if p.text[a:b].startswith("Around 75%"))
    assert not st.sentence_has_cite("p0002", *sp[second])
    assert st.sentence_has_cite("p0002", *sp[second + 1])


def test_duplicate_findings_are_merged():
    client = FakeClient({"uncited_claims": [{"claims": [
        {"sentence": "We think this matters.", "reason": "a"}, {"sentence": "We think this matters.", "reason": "b"}]}]})
    st = _stage(client)
    st.uncited_claims()
    assert len(st.findings) == 1


def test_sentence_splitter_merges_citation_only_fragments():
    t = 'They wrote “x is y.” [33]. Next one [4]. He studied modern art. The sample was small.'
    got = [t[a:b] for a, b in sentences.split(t)]
    assert got == ['They wrote “x is y.” [33].', 'Next one [4].', 'He studied modern art.', 'The sample was small.']


def test_uncited_skips_fully_cited_paragraphs():
    st = _stage(FakeClient({}))
    p = st.ctx.doc.paragraph("p0002")
    assert st._has_uncited_sentence(p)
    p.text = p.text.replace(" We think this matters.", "")
    st.sents[p.id] = sentences.split(p.text)
    assert not st._has_uncited_sentence(p)


def test_off_topic_partial_verdict_becomes_wrong_citation():
    from types import SimpleNamespace

    from review_engine.ai.index import Chunk, Hit

    client = FakeClient({"claim_support": [{"evidence_quote": "", "same_topic": False, "verdict": "partially_supported",
                                            "numbers": "not_applicable", "number_issue": "", "explanation": "Different disease."}]})
    st = _stage(client)
    st.ctx.ref_src = {1: "s1"}
    st.usable = {1: "s1"}
    ch = Chunk(sha="s1", i=0, start=0, end=10, page=1, text="Primary sclerosing cholangitis strictures.")
    st._index = SimpleNamespace(chunks=[ch], search=lambda *a, **k: [Hit(ch, 1.0, 0.3, 1.0)],
                                best=lambda q, s: None, embeddings=lambda: None)
    st.claim_support()
    f = [x for x in st.findings if x.kind == "claim_not_found_in_source"]
    assert f and f[0].severity == Severity.major and "different topic" in f[0].title


def test_numbers_normalised():
    from review_engine.ai.stage import numbers
    assert numbers("1,100 patients; HR 0,45 (95% CI 16.80–17.8) in 2019") >= {"1100", "0.45", "16.8", "17.8", "2019", "95"}


def test_statistics_and_abbreviation_runs_excluded():
    from review_engine.review.pipeline import _is_statistics_or_abbreviations as f
    assert f("adjusted HR 1.23; 95% CI 1.05–1.44) and all-cause mortality")
    assert f("BMI, body mass index; BP, blood pressure; HR, heart rate")
    assert not f("regular physical activity improves sleep quality and reduces daytime fatigue in older adults")


def test_merge_claim_findings_keeps_most_severe():
    from review_engine.ai.stage import merge_claim_findings
    from review_engine.review.findings import Finding, Location, Severity
    loc = Location(paragraph_id="p1", start=0, end=10, text="x")
    a = Finding(kind="claim_overstated", severity=Severity.suggestion, title="Overstated", message="m1", location=loc)
    b = Finding(kind="claim_number_mismatch", severity=Severity.major, title="Number", message="m2", location=loc)
    c = Finding(kind="editorial", severity=Severity.minor, title="E", message="m3", location=loc)
    out = merge_claim_findings([a, b, c])
    assert [f.kind for f in out] == ["claim_number_mismatch", "editorial"] and "Overstated" in out[0].message


def test_paraphrase_does_not_reclassify_quoted_sentence():
    c = FakeClient({})
    c.cfg.embed_model = "fake"
    st = _stage(c)
    p = st.ctx.doc.paragraphs[-1]
    p.text = '“The lake level rose by more than five metres during the spring thaw” [1].'
    st.sents[p.id] = [(0, len(p.text))]
    st.ctx.quoted = [(p.id, 0, p.text.index("”") + 1)]
    st.ctx.source_shas = ["x"]
    st.index = lambda: None
    st.paraphrase()
    assert not st.findings and not c.seen


def test_language_for_short_bilingual_passages():
    from review_engine.ingest.language import passage_language
    assert passage_language("În fiecare dimineață măsurăm temperatura apei de la marginea lacului.", "en") == "ro"
    assert passage_language("The boats from each village are on the lake.", "ro") == "en"
    assert passage_language("Data.", "de") == "de"


def test_semantic_refinement_is_per_query_across_batches():
    from types import SimpleNamespace
    import numpy as np
    from review_engine.ai.stage import _closest_passages

    class Encoder:
        def embed(self, texts):
            return np.array([[1., 0.] if "lake" in t else [0., 1.] for t in texts])

    chunks = [SimpleNamespace(text="The lake froze during a cold winter."),
              SimpleNamespace(text="We counted ten birds on the beach.")]
    queries = np.array([[1., 0.], [0., 1.]] * 65)
    labels, scores = _closest_passages(queries, np.array([[.75, .2], [.1, .74]]), chunks, Encoder())
    assert labels.tolist() == [0, 1] * 65
    np.testing.assert_allclose(scores, .98)
