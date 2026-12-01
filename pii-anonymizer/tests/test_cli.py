import hashlib
import json

import pytest

from conftest import make_docx, make_pdf, make_pptx
from pii_anonymizer import cli


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "in"
    d.mkdir()
    make_docx(d / "resume.docx")
    make_pptx(d / "deck.pptx")
    make_pdf(d / "notes.pdf")
    (d / "plain.txt").write_text("Mail xq@example.com\n")
    (d / "legacy.ppt").write_bytes(b"not really a ppt")
    return d


def test_cli_end_to_end(folder, tmp_path, capsys, engine, monkeypatch):
    originals = {p.name: digest(p) for p in folder.iterdir()}
    monkeypatch.chdir(tmp_path)
    before_files = set(tmp_path.rglob("*"))

    monkeypatch.setattr(cli, "Engine", lambda **kw: engine)
    rc = cli.main([str(folder)])
    out = capsys.readouterr().out

    assert rc == 0
    # candidate1, candidate2, ...; Word/PowerPoint keep their type, PDF and text become .docx
    saved = tmp_path / "anonymized files"
    names = sorted(p.name for p in saved.iterdir())
    assert names == ["candidate1.pptx", "candidate2.docx", "candidate3.docx", "candidate4.docx"]
    assert not any(p.name.startswith("candidate") for p in folder.iterdir())
    # originals untouched
    assert {p.name: digest(p) for p in folder.iterdir()} == originals
    # the screen says what kind of thing was removed and where, but never the value itself
    assert "[EMAIL]" in out and "resume.docx" in out
    assert "xq@example.com" not in out and "Xiomara" not in out
    assert "legacy.ppt" in out and "convert to .pptx" in out
    # and nothing is logged to disk: the only new files are the anonymized copies
    assert {p for p in tmp_path.rglob("*")} - before_files == {saved, *saved.iterdir()}

    # anonymizing the saved folder again is a no-op: its files are never anonymized twice
    before = {p.name for p in saved.iterdir()}
    cli.main([str(saved), "-q"])
    assert {p.name for p in saved.iterdir()} == before
    cli.main([str(saved / "candidate2.docx")])
    assert "already" in capsys.readouterr().out
    # running the originals again replaces the earlier copies (numbering starts over); the originals stay untouched
    cli.main([str(folder), "-q"])
    assert sorted(p.name for p in saved.iterdir()) == names and {p.name for p in folder.iterdir()} == set(originals)
    # --keep-old keeps what is there and adds new numbers
    cli.main([str(folder), "-q", "--keep-old"])
    assert len(list(saved.iterdir())) == 8


def test_cli_in_place_saves_next_to_original(folder, tmp_path, engine, monkeypatch):
    monkeypatch.setattr(cli, "Engine", lambda **kw: engine)
    cli.main([str(folder / "plain.txt"), "--in-place"])
    assert (folder / "candidate1.docx").exists() and not (tmp_path / "anonymized files").exists()


def test_cli_dry_run_and_show_values(folder, tmp_path, capsys, engine, monkeypatch):
    monkeypatch.setattr(cli, "Engine", lambda **kw: engine)
    monkeypatch.chdir(tmp_path)
    cli.main([str(folder / "plain.txt"), "--dry-run"])
    out = capsys.readouterr().out
    assert not (folder / "candidate1.docx").exists() and not (tmp_path / "anonymized files").exists()
    assert "[EMAIL]" in out and "xq@example.com" not in out and not list(tmp_path.glob("anonymization_report*"))
    cli.main([str(folder / "plain.txt"), "--dry-run", "--show-values"])  # explicit opt-in prints the value
    assert "xq@example.com" in capsys.readouterr().out


def test_cli_output_dir_and_explicit_anonymized_input(folder, tmp_path, engine, monkeypatch, capsys):
    monkeypatch.setattr(cli, "Engine", lambda **kw: engine)
    out_dir = tmp_path / "elsewhere"
    cli.main([str(folder / "plain.txt"), "-o", str(out_dir)])
    assert (out_dir / "candidate1.docx").exists() and not (folder / "candidate1.docx").exists()
    cli.main([str(out_dir / "candidate1.docx"), "-o", str(out_dir)])
    assert "already" in capsys.readouterr().out


def test_cli_corrupt_file_does_not_stop_batch(tmp_path, engine, monkeypatch, capsys):
    monkeypatch.setattr(cli, "Engine", lambda **kw: engine)
    (tmp_path / "bad.docx").write_bytes(b"garbage")
    (tmp_path / "ok.txt").write_text("call (555) 010-9999\n")
    rc = cli.main([str(tmp_path)])
    out = capsys.readouterr().out
    assert rc == 1 and "ERROR" in out
    saved = tmp_path / "anonymized files"
    from conftest import docx_text

    assert docx_text(saved / "candidate1.docx") == "call [PHONE 1]"
    assert [p.name for p in saved.iterdir()] == ["candidate1.docx"]  # the failed file did not use up a number


def test_cli_open_flag_opens_the_output_folder(folder, tmp_path, engine, monkeypatch, capsys):
    monkeypatch.setattr(cli, "Engine", lambda **kw: engine)
    opened = []
    monkeypatch.setattr(cli, "open_in_file_manager", opened.append)
    cli.main([str(folder / "plain.txt"), "--open"])
    assert opened == [tmp_path / "anonymized files"]
    assert f"anonymized copies saved in: {tmp_path / 'anonymized files'}" in capsys.readouterr().out


def test_same_name_files_get_separate_numbers_and_gaps_are_refilled(tmp_path, engine, monkeypatch):
    monkeypatch.setattr(cli, "Engine", lambda **kw: engine)
    make_docx(tmp_path / "resume.docx")
    make_pdf(tmp_path / "resume.pdf")
    cli.main([str(tmp_path / "resume.docx"), str(tmp_path / "resume.pdf")])
    saved = tmp_path / "anonymized files"
    assert sorted(p.name for p in saved.iterdir()) == ["candidate1.docx", "candidate2.docx"]

    (saved / "candidate1.docx").unlink()  # delete a number: the next new file takes it
    cli.main([str(tmp_path / "resume.pdf"), "--keep-old"])
    assert sorted(p.name for p in saved.iterdir()) == ["candidate1.docx", "candidate2.docx"]
    cli.main([str(tmp_path / "resume.pdf"), "--keep-old"])
    assert sorted(p.name for p in saved.iterdir()) == ["candidate1.docx", "candidate2.docx", "candidate3.docx"]


def test_cli_links_resume_to_spreadsheet_and_no_link_turns_it_off(tmp_path, engine, monkeypatch, capsys):
    import openpyxl

    monkeypatch.setattr(cli, "Engine", lambda **kw: engine)
    monkeypatch.chdir(tmp_path)
    d = tmp_path / "in"
    d.mkdir()
    (d / "Xiomara Quispe.txt").write_text("Skills: plumbing.\n")
    wb = openpyxl.Workbook()
    wb.active.append(["Xiomara Quispe"])
    wb.save(d / "roster.xlsx")

    assert cli.main([str(d), "-q"]) == 0
    out = capsys.readouterr().out
    sheet = tmp_path / "anonymized files" / "anonymized_roster.xlsx"
    assert not list((tmp_path / "anonymized files").glob("candidate*.xlsx"))
    resume = next((tmp_path / "anonymized files").glob("candidate*.docx"))
    n = resume.stem.removeprefix("candidate")
    assert openpyxl.load_workbook(sheet).active["A1"].value == f"[CANDIDATE {n}]"
    assert f"[CANDIDATE {n}]" in out  # the number is printed

    assert cli.main([str(d), "-q", "--no-link", "-o", str(tmp_path / "plain")]) == 0
    assert openpyxl.load_workbook(next((tmp_path / "plain").glob("*.xlsx"))).active["A1"].value == "[PERSON 1]"


def test_each_run_deletes_every_docx_and_xlsx_in_the_anonymized_folder_and_its_subfolders_and_nothing_else(tmp_path, engine, monkeypatch, capsys):
    monkeypatch.setattr(cli, "Engine", lambda **kw: engine)
    monkeypatch.chdir(tmp_path)
    saved = tmp_path / "anonymized files"
    saved.mkdir()
    for name in ("candidate7.docx", "candidate9_resume.docx", "candidate3.pptx", "candidate4.pdf", "notes.docx",
                 "anonymized_scores.xlsx", "Budget.XLSX", "keep.txt", ".gitkeep", "~$lock.docx", "deck.pptx"):
        (saved / name).write_bytes(b"old")
    (saved / "sub" / "deeper").mkdir(parents=True)
    for name in ("sub/candidate5.docx", "sub/deeper/old.xlsx", "sub/keep.txt", "sub/~$lock.docx"):
        (saved / name).write_bytes(b"old")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "notes.docx").write_bytes(b"not in the anonymized folder")
    make_docx(tmp_path / "resume.docx")
    cli.main([str(tmp_path / "resume.docx"), "-q"])
    assert "removed 8 earlier file" in capsys.readouterr().err
    assert sorted(p.name for p in saved.iterdir()) == [".gitkeep", "candidate1.docx", "candidate4.pdf", "deck.pptx", "keep.txt", "sub", "~$lock.docx"]
    assert (saved / "sub" / "deeper").is_dir()  # subfolders stay, only the Word and Excel files inside them go
    assert sorted(p.name for p in (saved / "sub").iterdir()) == ["deeper", "keep.txt", "~$lock.docx"]
    assert not any((saved / "sub" / "deeper").iterdir()) and (outside / "notes.docx").exists()  # nowhere else
    cli.main([str(tmp_path / "resume.docx"), "-q", "--dry-run"])  # a dry run deletes too (and saves nothing)
    assert not (saved / "candidate1.docx").exists()
    cli.main([str(tmp_path / "resume.docx"), "-q", "--in-place"])  # in place there is no anonymized folder
    (saved / "candidate2.docx").write_bytes(b"old")
    cli.main([str(tmp_path / "resume.docx"), "-q", "--in-place"])
    assert (saved / "candidate2.docx").exists()


def test_a_folder_given_with_o_only_loses_its_candidate_copies(tmp_path, engine, monkeypatch):
    monkeypatch.setattr(cli, "Engine", lambda **kw: engine)
    out = tmp_path / "my-own-folder"
    out.mkdir()
    for name in ("candidate1.docx", "notes.docx", "report.xlsx"):
        (out / name).write_bytes(b"mine")
    make_docx(tmp_path / "resume.docx")
    cli.main([str(tmp_path / "resume.docx"), "-o", str(out), "-q"])
    assert sorted(p.name for p in out.iterdir()) == ["candidate1.docx", "notes.docx", "report.xlsx"]
    assert (out / "notes.docx").read_bytes() == b"mine" and (out / "report.xlsx").read_bytes() == b"mine"


def test_nothing_is_deleted_when_an_input_file_is_in_the_anonymized_folder(tmp_path, engine, monkeypatch, capsys):
    monkeypatch.setattr(cli, "Engine", lambda **kw: engine)
    saved = tmp_path / "anonymized files"
    saved.mkdir()
    make_docx(saved / "scores_input.docx")
    (saved / "other.docx").write_bytes(b"mine")
    make_docx(tmp_path / "resume.docx")
    cli.main([str(saved / "scores_input.docx"), str(tmp_path / "resume.docx"), "-q"])  # one input lives in that folder
    assert (saved / "scores_input.docx").exists() and (saved / "other.docx").read_bytes() == b"mine"
    assert "an input file is inside it" in capsys.readouterr().err
