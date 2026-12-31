import pytest

from review_engine.config import SimilarityConfig
from review_engine.detect.similarity import SimilarityEngine, coverage
from review_engine.library.store import SourceLibrary
from review_engine.model import Document, Paragraph
from review_engine.review.pipeline import _similarity_findings

LEFT = "Winter storms transport fine sediment"
RIGHT = "across the shallow coastal shelf"


@pytest.fixture
def comparison(tmp_path):
    lib = SourceLibrary(tmp_path / "library")
    path = tmp_path / "article.txt"
    path.write_text(f"Background. {LEFT} {RIGHT}. Discussion.")
    try:
        sha = lib.add_file(path).sha
        yield SimilarityEngine(lib, SimilarityConfig(), lib.get(sha).lang), {sha}
    finally:
        lib.close()


def paper(left=LEFT, right=RIGHT):
    return Document(path="paper.docx", format="docx", sha256="test", paragraphs=[
        Paragraph(id="a", text=left), Paragraph(id="b", text=right)])


def test_split_copy_preserves_offsets_and_evidence(comparison):
    engine, sources = comparison
    doc = paper("Introduction. " + LEFT, RIGHT + ". Conclusion.")
    matches = engine.find(doc, sources)
    assert coverage(doc, engine.paper_tokens(doc), matches)[:2] == (10, 12)
    findings = _similarity_findings(doc, matches, {}, {}, str, 12)
    assert [f.location.text for f in findings] == [LEFT, RIGHT]
    assert [f.evidence[0].text for f in findings] == [LEFT, RIGHT]
    assert all("paragraph" in f.message for f in findings)
    assert [m.corpus for m in engine.find(doc, sources, "prior")] == ["prior", "prior"]


def test_boundary_limits(comparison):
    engine, sources = comparison
    doc = paper()
    assert not engine.find(doc, sources, skip={"a"})
    assert not engine.find(doc, set())
    assert not engine.find(paper(RIGHT, LEFT), sources)
    assert not engine.find(paper(LEFT, "across the"), sources)
    doc.paragraphs[1].section = "Discussion"
    assert not engine.find(doc, sources)
    doc.paragraphs[1].section = ""
    doc.paragraphs[1].kind = "caption"
    assert not engine.find(doc, sources)


def test_existing_match_is_not_duplicated(comparison, tmp_path):
    engine, _ = comparison
    long_left = "Several recent field observations indicate that " + LEFT
    path = tmp_path / "long.txt"
    path.write_text(long_left + " " + RIGHT)
    sha = engine.lib.add_file(path).sha
    doc = paper(long_left)
    matches = engine.find(doc, {sha})
    assert [(m.paragraph_id, m.words) for m in matches] == [("a", 11), ("b", 5)]
    assert coverage(doc, engine.paper_tokens(doc), matches)[:2] == (16, 16)


def test_numeric_runs_are_not_copy_evidence(comparison, tmp_path):
    engine, _ = comparison
    path = tmp_path / "numbers.txt"
    path.write_text("11 22 33 44 55 66 77 88")
    sha = engine.lib.add_file(path).sha
    assert not engine.find(paper("11 22 33 44", "55 66 77 88"), {sha})


def test_romanian_minimum_length_with_diacritics(comparison, tmp_path):
    engine, _ = comparison
    path = tmp_path / "romanian.txt"
    path.write_text("Ploile abundente modifica structura solului in regiunile montane")
    sha = engine.lib.add_file(path).sha
    doc = paper("Ploile abundente modifică structura", "solului în regiunile montane")
    assert [m.words for m in engine.find(doc, {sha})] == [4, 4]


def test_all_eligible_breaks_and_unicode_offsets(tmp_path):
    """Every valid split has the same coverage, regardless of winnowing position."""
    import random
    rng = random.Random(124)
    vocab = "pulbere grădină școală cercetare lângă măsurat dimineața colectare corăbii Vântul analiză oceanul".split()
    lib = SourceLibrary(tmp_path / "lib")
    try:
        engine = SimilarityEngine(lib, SimilarityConfig(), "en")
        for size in range(8, 24):
            words = rng.choices(vocab, k=size)
            path = tmp_path / f"example{size}.txt"
            path.write_text("Preambul. " + " ".join(words) + ". Final.")
            sha = lib.add_file(path).sha
            for cut in range(4, size - 3):
                doc = paper("«" + " ".join(words[:cut]), " ".join(words[cut:]) + "»")
                matches = engine.find(doc, {sha})
                assert coverage(doc, engine.paper_tokens(doc), matches)[:2] == (size, size)
                for m in matches:
                    assert doc.paragraph(m.paragraph_id).text[m.p_start:m.p_end] == m.source_text
    finally:
        lib.close()
