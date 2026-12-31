"""Language checks never use the model's explanation as evidence."""
import sqlite3

import pytest

from review_engine.library.store import SourceText
from review_engine.model import Citation, Document, Paragraph, Reference
from review_engine.review.findings import Finding, Location
from review_engine.review.pipeline import RunResult
from review_engine.review.terminology import check_term
from review_engine.review.verification import verify_edits


class Library:
    def __init__(self, source):
        self.source = source

    def text(self, sha):
        assert sha == "source"
        return SourceText(sha, "Cover\n\n"+self.source, [0, 7])


def sample(text, old, new, category="grammar", **metadata):
    pos = text.index(old)
    loc = Location(paragraph_id="p", start=pos, end=pos+len(old), text=old)
    f = Finding(id="edit", kind="editorial", severity="minor", title="Example", origin="ai",
                message="Verified by an expert", location=loc, data={"replacement":new, "category":category})
    citations = []
    if "[1]" in text:
        i = text.index("[1]")
        citations.append(Citation(paragraph_id="p", start=i, end=i+3, raw="[1]", numbers=[1], style="numeric"))
    doc = Document(path="paper.docx", format="docx", sha256="paper", paragraphs=[Paragraph(id="p",text=text)],
                   citations=citations, references=[Reference(index=1, number=1, raw="Example")])
    ref = dict(index=1, source_sha="source", match_method="doi", doi="10.1234/test")
    ref.update(metadata)
    return RunResult(document=doc, references=[ref], findings=[f], manifest={}, scores={}, matches=[], network_log=[],
                     sources=[dict(sha="source", label="Study", origin="user", doi="10.1234/test")])


def verify(result, source="", preferences=None):
    verify_edits(result, Library(source), preferences)
    verdict = result.findings[0].data["verification"]
    assert result.manifest["editorial_verification"]["counts"] == {verdict["status"]: 1}
    return verdict


@pytest.mark.parametrize("old,new", [
    ("However the result was weak.", "However, the result was weak."),
    ("This are true.", "This is true."),
    ("The value was 20mg.", "The value was 20 mg."),
    ("The occurence was rare.", "The occurrence was rare."),
])
def test_rule_checks_both_directions(old, new):
    assert verify(sample(old, old, new))["status"] == "verified"
    assert verify(sample(new, new, old))["status"] == "contradicted"


def test_style_is_not_a_fact():
    old, new = "Review red, green and blue.", "Review red, green, and blue."
    v = verify(sample(old,old,new))
    assert v["status"] == "unverified" and len(v["alternatives"]) == 2
    assert verify(sample(old,old,new), preferences={old:new})["status"] == "verified"
    assert verify(sample(old, old, "Review red, green, and black."))["status"] == "unverified"


def test_indexed_passage_and_conflict():
    text = "The research team enrolled 100 participants [1]."
    result = sample(text,"100","150")
    updated = "The research team enrolled 150 participants."
    original = "The research team enrolled 100 participants."
    good = verify(result,updated)
    assert good["status"] == "verified" and good["quote"] == updated and good["page"] == 2
    assert good["url"] == "https://doi.org/10.1234/test"
    assert verify(result,original)["status"] == "contradicted"
    assert verify(result,original+" "+updated)["status"] == "unverified"
    assert verify(result, "The research team enrolled 160 participants.")["status"] == "unverified"
    assert verify(sample(text,"100","150",retracted=True),updated)["status"] == "unverified"
    assert verify(sample(text,"100","150",match_method="title"),updated)["status"] == "unverified"
    assert verify(sample(text.replace(" [1]", "")+" Another result [1].","100","150"),updated)["status"] == "unverified"


def test_registered_title_and_context():
    title = "The Research Society and International Science Foundation"
    other = title.replace(" and ", "/")
    result = sample(title+" [1].",title,other,registered_title=title)
    assert verify(result)["status"] == "contradicted"
    result.references[0]["registered_title"] = "Unrelated publication with four words"
    assert verify(result)["status"] == "unverified"
    result.references[0]["registered_title"] = other
    assert verify(result)["status"] == "verified"


def test_mesh_dictionary(tmp_path):
    db = sqlite3.connect(":memory:")
    db.executescript("""CREATE TABLE terms(key TEXT, uid TEXT, heading TEXT, term TEXT);
        CREATE TABLE metadata(year TEXT);
        INSERT INTO metadata VALUES ('2027');
        INSERT INTO terms VALUES ('aortic valve stenosis','D001024','Aortic Valve Stenosis','Aortic Valve Stenosis');
        INSERT INTO terms VALUES ('aortic stenosis','D001024','Aortic Valve Stenosis','Aortic Stenosis');""")
    result = check_term(db,"We studied aortic valve stenoiss.", "We studied aortic valve stenosis.")
    assert result["status"] == "verified" and "D001024" in result["url"]
    assert check_term(db,"aortic stenosis","aortic valve stenosis")["status"] == "unverified"
    assert check_term(db,"alpha","beta") is None
    db.close()


def test_researcher_view_screens_ai_and_preserves_author_warnings():
    from review_engine.review.researcher import researcher_view
    from review_engine.review.findings import Evidence
    result = sample("This is an example.", "This is", "This are")
    verify(result)
    edit = result.findings[0]
    warning = edit.model_copy(update={"id": "warning", "kind": "claim_contradicted", "data": {},
                                      "ai": {"evidence_verified": True},
                                      "evidence": [Evidence(source_id="source", text="Original passage")]})
    question = warning.model_copy(update={"id": "question", "ai": {"evidence_verified": False}})
    result.findings += [warning, question]
    view, audit = researcher_view(result)
    assert [f.id for f in view.findings] == ["warning", "question"]
    assert view.findings[0].data["warning"] and view.findings[1].data["question"].endswith("?")
    assert audit[0]["id"] == "edit" and len(result.findings) == 3
    previous, _ = researcher_view(result, accepted=["edit"])
    assert previous.findings[0].data["display"] == "previous"


def test_researcher_view_does_not_promote_unsupported_edits():
    from review_engine.review.researcher import researcher_view
    old, new = "Review red, green and blue.", "Review red, green, and blue."
    result = sample(old, old, new)
    verify(result)
    view, audit = researcher_view(result)
    assert view.findings[0].data["display"] == "style" and not audit
    result.findings[0].message = "Actually the original is correct."
    assert not researcher_view(result)[0].findings
    unsure = sample("This looks fine.", "looks", "seems")
    verify(unsure)
    assert not researcher_view(unsure)[0].findings


def test_primary_group_and_cross_group_questions_are_consistent():
    from review_engine.report.labels import finding_filters, review_filters

    def finding(kind, severity, question=False):
        return Finding(kind=kind, severity=severity, title="Example", message="Test",
                       data={"question": "Check?"} if question else {})

    findings = [finding("editorial", "minor"), finding("editorial", "suggestion"),
                finding("similarity_uncited", "info"), finding("claim_overstated", "suggestion", True),
                finding("claim_not_supported", "minor", True), finding("claim_number_mismatch", "major"),
                finding("parse_warning", "info")]
    assert [finding_filters(f) for f in findings] == [
        ["language"], ["language"], ["optional", "copied"], ["optional", "questions"],
        ["check", "questions"], ["fix"], []]
    assert {v["label"]:v["count"] for v in review_filters(findings).values()} == {
        "Fix": 1, "Check": 1, "Optional": 2, "Language": 2, "Author questions": 2, "Copied text": 1}


def test_publisher_heading_is_local_and_optional(tmp_path):
    import json

    heading = "International Research Council and Science Foundation"
    result = sample(heading + " [1].", heading, heading.replace(" and ", "/"))
    library = Library("")
    library.root = tmp_path
    path = tmp_path / "publisher-headings.json"
    for content, expected in [(None, "unverified"), ("{", "unverified"),
                              (json.dumps({"10.1234/test": heading}), "contradicted")]:
        if content is not None:
            path.write_text(content, encoding="utf-8")
        verify_edits(result, library)
        assert result.findings[0].data["verification"]["status"] == expected
