"""A new candidate that is the same document as a saved one replaces it (and keeps its number)."""

import io
import random

import docx
import pytest

from conftest import docx_text
from pii_anonymizer import cli
from pii_anonymizer.extractors.dedupe import fingerprint, find_duplicate
from pii_anonymizer.web.app import create_app

BODY = [
    "Led a team of twelve engineers across three product lines.",
    "Reduced deployment time from two hours to ten minutes using automation.",
    "Built a customer portal that handled forty thousand requests daily.",
    "Mentored junior developers and ran weekly design reviews.",
    "Presented quarterly results to the executive leadership group.",
    "Improved test coverage from forty percent to ninety percent.",
]


def make_resume(path, name="Xiomara Quispe", body=BODY, extra=0):
    d = docx.Document()
    d.add_paragraph(name)
    d.add_paragraph("xq@example.com | (555) 010-9999")
    for line in body:
        d.add_paragraph(line)
    rng = random.Random(7)
    for _ in range(extra):  # varied text: repeated text would compress to almost nothing and not change the size
        d.add_paragraph(" ".join("".join(rng.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(rng.randint(3, 9))) for _ in range(20)) + ".")
    d.save(path)


@pytest.fixture
def run_cli(engine, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "Engine", lambda **kw: engine)
    monkeypatch.chdir(tmp_path)

    def go(*files):
        cli.main([str(f) for f in files] + ["-q", "--keep-old"])
        return sorted(p.name for p in (tmp_path / "anonymized files").iterdir())

    return go


def test_rerun_of_the_same_document_replaces_it_and_keeps_the_number(run_cli, tmp_path, capsys):
    src = tmp_path / "in" / "jane.docx"
    src.parent.mkdir()
    make_resume(src)
    assert run_cli(src) == ["candidate1.docx"]
    first = (tmp_path / "anonymized files" / "candidate1.docx").read_bytes()
    assert run_cli(src) == ["candidate1.docx"]  # no candidate2
    assert "replaced it instead of saving a duplicate" in capsys.readouterr().out
    assert (tmp_path / "anonymized files" / "candidate1.docx").exists() and first  # still a valid, anonymized file
    assert "Xiomara" not in docx_text(tmp_path / "anonymized files" / "candidate1.docx")


def test_a_different_person_on_the_same_template_is_not_a_duplicate(run_cli, tmp_path):
    a, b = tmp_path / "in" / "a.docx", tmp_path / "in" / "b.docx"
    a.parent.mkdir()
    make_resume(a)
    other = [s.replace("twelve", "eleven").replace("ten minutes", "five minutes") for s in BODY]
    make_resume(b, name="Priya Ramanathan", body=other)  # same header after anonymization, different content
    assert run_cli(a, b) == ["candidate1.docx", "candidate2.docx"]


def test_a_much_longer_version_is_not_a_duplicate_but_a_small_edit_is(run_cli, tmp_path):
    src = tmp_path / "in" / "jane.docx"
    src.parent.mkdir()
    make_resume(src)
    run_cli(src)
    make_resume(src, extra=60)  # same start, far more than 5% bigger
    assert run_cli(src) == ["candidate1.docx", "candidate2.docx"]
    make_resume(src)  # back to the original: matches candidate1 again
    assert run_cli(src) == ["candidate1.docx", "candidate2.docx"]


def test_documents_with_too_little_text_are_never_matched(run_cli, tmp_path):
    src = tmp_path / "in" / "tiny.docx"
    src.parent.mkdir()
    make_resume(src, body=BODY[:1])  # fewer than three real sentences
    assert fingerprint(src) is None
    run_cli(src)
    assert run_cli(src) == ["candidate1.docx", "candidate2.docx"]


def test_fingerprint_ignores_placeholders_and_short_lines(tmp_path):
    a, b = tmp_path / "a.docx", tmp_path / "b.docx"
    make_resume(a, name="[PERSON 1]")
    make_resume(b, name="Experience")  # a heading is not a sentence
    assert fingerprint(a) == fingerprint(b) and fingerprint(a).count("|") == 4  # exactly five sentences


def test_find_duplicate_only_opens_files_of_a_similar_size_and_type(tmp_path):
    saved = tmp_path / "saved"
    saved.mkdir()
    make_resume(saved / "candidate1.docx")
    make_resume(saved / "candidate2.docx", extra=60)
    new = tmp_path / "new.docx"
    make_resume(new)
    assert find_duplicate(new, saved) == saved / "candidate1.docx"
    assert find_duplicate(new, saved, exclude={"candidate1.docx"}) is None  # the big one is not within 5%


def test_gui_uploading_the_same_document_twice_keeps_one_candidate(engine, tmp_path):
    client = create_app(engine).test_client()
    src = tmp_path / "j.docx"
    make_resume(src)
    data = src.read_bytes()
    job = client.post("/api/jobs").get_json()["job"]

    def upload(name):
        return client.post(f"/api/jobs/{job}/files", data={"files": [(io.BytesIO(data), name)]},
                           content_type="multipart/form-data").get_json()["files"][0]

    first, second = upload("jane.docx"), upload("jane again.docx")
    assert first["output_name"] == second["output_name"] == "candidate1.docx"
    assert any("replaced it" in n for n in second["notes"])
    assert [p.name for p in (tmp_path / "anonymized files").iterdir()] == ["candidate1.docx"]
    z = client.get(f"/api/jobs/{job}/download.zip")
    assert z.status_code == 200
