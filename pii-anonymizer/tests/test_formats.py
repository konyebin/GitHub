import zipfile

import pymupdf
import pytest

from conftest import FAKE_PII, docx_text, make_docx, make_pdf, make_pptx
from pii_anonymizer.extractors import docx_handler, pdf_handler, pptx_handler, text_handler
from pii_anonymizer.extractors.base import candidate_path, is_anonymized_output, next_number, used_numbers


def zip_text(path) -> str:
    with zipfile.ZipFile(path) as z:
        return "\n".join(z.read(n).decode("utf-8", errors="ignore") for n in z.namelist() if n.endswith((".xml", ".rels")))


def assert_clean(blob: str):
    leaks = [s for s in FAKE_PII if s in blob]
    assert not leaks, f"PII survived anonymization: {leaks}"


def test_candidate_naming_fills_gaps_first(tmp_path):
    taken: set[int] = set()
    assert candidate_path(tmp_path, ".docx", taken).name == "candidate1.docx"
    assert candidate_path(tmp_path, ".PPTX", taken).name == "candidate2.pptx"  # numbers are shared across types
    for n in (1, 2, 3, 5):
        (tmp_path / f"candidate{n}.docx").write_text("x")
    (tmp_path / "candidate10.txt").write_text("x")
    (tmp_path / "unrelated.docx").write_text("x")
    assert used_numbers(tmp_path) == {1, 2, 3, 5, 10}
    assert candidate_path(tmp_path, ".docx", set()).name == "candidate4.docx"  # the gap
    (tmp_path / "candidate4.docx").write_text("x")
    assert candidate_path(tmp_path, ".docx", set()).name == "candidate6.docx"
    (tmp_path / "candidate1.docx").unlink()  # a deleted number is reused first
    assert candidate_path(tmp_path, ".docx", set()).name == "candidate1.docx"
    assert next_number([]) == 1


def test_outputs_are_recognised_as_already_anonymized(tmp_path):
    assert is_anonymized_output(tmp_path / "candidate7.docx") and is_anonymized_output(tmp_path / "Candidate12.PPTX")
    assert is_anonymized_output(tmp_path / "old__.docx")
    assert not is_anonymized_output(tmp_path / "candidates.docx") and not is_anonymized_output(tmp_path / "resume.docx")


def test_docx_roundtrip(tmp_path, engine):
    src, dst = tmp_path / "in.docx", tmp_path / "in__.docx"
    make_docx(src)
    before = src.read_bytes()
    findings, _notes = docx_handler.process(src, dst, engine)

    assert src.read_bytes() == before, "original must not be modified"
    assert_clean(zip_text(dst))

    cats = {f.category for f in findings}
    assert {"NAME", "EMAIL", "PHONE", "LINKEDIN"} <= cats
    locations = " | ".join(f.location for f in findings)
    assert "body" in locations and "header" in locations and "table cell" in locations
    assert "metadata: author" in locations and "hyperlink" in locations

    import docx

    out = docx.Document(str(dst))
    text = "\n".join(p.text for p in out.paragraphs)
    assert "[PERSON 1]" in text and "[EMAIL 1]" in text and "[PHONE 1]" in text
    assert "quarterly planning" in text  # untouched text survives
    assert out.paragraphs[0].runs[0].bold, "formatting of the first run is kept"


def test_docx_dry_run_writes_nothing(tmp_path, engine):
    src = tmp_path / "in.docx"
    make_docx(src)
    findings, _ = docx_handler.process(src, None, engine)
    assert findings and not (tmp_path / "in__.docx").exists()


def test_pptx_roundtrip(tmp_path, engine):
    src, dst = tmp_path / "deck.pptx", tmp_path / "deck__.pptx"
    make_pptx(src)
    before = src.read_bytes()
    findings, _ = pptx_handler.process(src, dst, engine)

    assert src.read_bytes() == before
    assert_clean(zip_text(dst))
    locations = " | ".join(f.location for f in findings)
    assert "slide 1" in locations and "notes" in locations and "metadata: author" in locations

    from pptx import Presentation

    prs = Presentation(str(dst))
    texts = [sh.text_frame.text for sh in prs.slides[0].shapes if sh.has_text_frame]
    joined = "\n".join(texts)
    assert "[PERSON 1]" in joined and "[PHONE 1]" in joined and "[EMAIL 1]" in joined
    assert "Quarterly update" in joined


def test_pdf_is_converted_to_a_clean_docx(tmp_path, engine):
    src, dst = tmp_path / "doc.pdf", tmp_path / "doc.pdf__.docx"
    make_pdf(src)
    before = src.read_bytes()
    findings, notes = pdf_handler.process(src, dst, engine)

    assert src.read_bytes() == before
    assert dst.read_bytes()[:2] == b"PK"  # a Word file, not a PDF
    text = docx_text(dst)
    assert "[PERSON 1]" in text and "[EMAIL 1]" in text and "[PHONE 1]" in text
    assert "quarterly planning meeting" in text
    assert_clean(text)
    assert_clean(zip_text(dst))  # nothing hidden anywhere in the package
    assert any(f.location.startswith("page 1") for f in findings)
    assert any("link" in n and "not carried over" in n for n in notes)

    import docx

    props = docx.Document(str(dst)).core_properties
    assert props.author == "" and props.last_modified_by == "" and props.title == ""
    with zipfile.ZipFile(dst) as z:
        assert not [n for n in z.namelist() if n.startswith("word/media")]


def test_pdf_metadata_author_teaches_the_detector(tmp_path, engine):
    src, dst = tmp_path / "m.pdf", tmp_path / "m.pdf__.docx"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 100), "Report written by Kzwelethu Mbatha for review", fontsize=12)
    doc.new_page().insert_text((72, 100), "Thanks to Kzwelethu for the help", fontsize=12)
    doc.set_metadata({"author": "Kzwelethu Mbatha"})
    doc.save(str(src))
    pdf_handler.process(src, dst, engine)
    text = docx_text(dst)
    assert "Kzwelethu" not in text and "Mbatha" not in text
    assert "\f" not in text and zipfile.ZipFile(dst).testzip() is None


def test_pdf_pages_become_page_breaks(tmp_path, engine):
    src, dst = tmp_path / "two.pdf", tmp_path / "two.pdf__.docx"
    doc = pymupdf.open()
    for i in (1, 2):
        doc.new_page().insert_text((72, 100), f"Page {i} text", fontsize=12)
    doc.save(str(src))
    pdf_handler.process(src, dst, engine)
    import docx

    paras = docx.Document(str(dst)).paragraphs
    assert [p.paragraph_format.page_break_before for p in paras] == [None, True]


def test_text_file_is_converted_to_docx(tmp_path, engine):
    src, dst = tmp_path / "n.txt", tmp_path / "n.txt__.docx"
    src.write_bytes(b"Call (555) 010-9999\r\nNo pii here\r\n\r\nMail xq@example.com\r\n")
    findings, _ = text_handler.process(src, dst, engine)
    assert docx_text(dst) == "Call [PHONE 1]\nNo pii here\n\nMail [EMAIL 1]"
    assert [f.location for f in findings] == ["line 1", "line 4"]
    assert_clean(zip_text(dst))
