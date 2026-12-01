"""Folder locations come from the settings file (.env), never from code."""

import io

import pytest

from conftest import make_docx
from pii_anonymizer import cli, paths
from pii_anonymizer import policy as pol
from pii_anonymizer.web.app import create_app


@pytest.fixture
def settings(tmp_path, monkeypatch):
    base = tmp_path / "CSAP"
    (base / "resume").mkdir(parents=True)
    make_docx(base / "resume" / "one.docx")
    (base / "resume" / "two.txt").write_text("Mail xq@example.com\n")
    env = tmp_path / "settings.env"
    env.write_text(
        "# folders\n"
        f"PII_ANONYMIZER_BASE={base}\n"
        "PII_ANONYMIZER_INPUT=${PII_ANONYMIZER_BASE}/resume\n"
        'export PII_ANONYMIZER_OUT="${PII_ANONYMIZER_BASE}/anonymized"  \n'
        "PII_ANONYMIZER_RULES=${PII_ANONYMIZER_BASE}/allow.txt # private\n"
    )
    monkeypatch.setenv("PII_ANONYMIZER_ENV", str(env))
    monkeypatch.delenv("PII_ANONYMIZER_OUT")
    monkeypatch.delenv("PII_ANONYMIZER_RULES")  # the autouse fixture pins it for other tests; here the file decides
    return base


def test_settings_file_supplies_folders_with_variable_expansion(settings):
    assert paths.default_input_dir() == settings / "resume"
    assert paths.default_output_dir() == settings / "anonymized"
    assert pol.default_rules_path() == settings / "allow.txt"


def test_real_environment_overrides_the_file(settings, monkeypatch, tmp_path):
    monkeypatch.setenv("PII_ANONYMIZER_INPUT", str(tmp_path / "elsewhere"))
    assert paths.default_input_dir() == tmp_path / "elsewhere"


def test_no_settings_falls_back_to_project_folder(monkeypatch, tmp_path):
    monkeypatch.delenv("PII_ANONYMIZER_OUT")
    assert paths.default_input_dir() is None
    assert paths.default_output_dir().name == "anonymized files"


def test_cli_without_files_reads_the_input_folder(settings, engine, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "Engine", lambda **kw: engine)
    assert cli.main(["-q"]) == 0
    assert sorted(p.name for p in (settings / "anonymized").iterdir()) == ["candidate1.docx", "candidate2.docx"]
    assert sorted(p.name for p in (settings / "resume").iterdir()) == ["one.docx", "two.txt"]  # originals untouched
    assert str(settings / "resume") in capsys.readouterr().out


def test_cli_without_files_and_without_setting_explains(monkeypatch, capsys):
    with pytest.raises(SystemExit):
        cli.main([])
    assert "PII_ANONYMIZER_INPUT" in capsys.readouterr().err


def test_gui_button_anonymizes_the_input_folder(settings, engine):
    client = create_app(engine).test_client()
    assert client.get("/api/info").get_json()["input_dir"] == str(settings / "resume")
    job = client.post("/api/jobs").get_json()["job"]
    first = client.post(f"/api/jobs/{job}/from-input-folder").get_json()
    assert sorted(f["name"] for f in first["files"]) == ["one.docx", "two.txt"]
    assert sorted(p.name for p in (settings / "anonymized").iterdir()) == ["candidate1.docx", "candidate2.docx"]
    again = client.post(f"/api/jobs/{job}/from-input-folder").get_json()  # every click is a new run over the folder
    assert sorted(f["name"] for f in again["files"]) == ["one.docx", "two.txt"] and len(again["all"]) == 2
    assert sorted(p.name for p in (settings / "anonymized").iterdir()) == ["candidate1.docx", "candidate2.docx"]  # no extra copies


def test_gui_button_picks_up_an_edited_workbook_and_starts_numbering_over(settings, engine):
    import openpyxl

    def save(*rows):
        wb = openpyxl.Workbook()
        for row in rows:
            wb.active.append(list(row))
        wb.save(settings / "resume" / "scores.xlsx")

    save(["Score"], [20])
    client = create_app(engine).test_client()
    job = client.post("/api/jobs").get_json()["job"]
    client.post(f"/api/jobs/{job}/from-input-folder")
    out = settings / "anonymized"
    assert sorted(p.name for p in out.iterdir()) == sorted(["candidate1.docx", "candidate2.docx", "anonymized_scores.xlsx"])
    save(["Score"], [20], ["mail xq@example.com"])  # the owner updates the workbook, same name
    (out / "candidate1.docx").write_bytes(b"leftover from an earlier run")
    (out / "candidate9.docx").write_bytes(b"leftover from an earlier run")
    res = client.post(f"/api/jobs/{job}/from-input-folder").get_json()
    assert sorted(p.name for p in out.iterdir()) == sorted(["candidate1.docx", "candidate2.docx", "anonymized_scores.xlsx"])
    values = [c.value for row in openpyxl.load_workbook(out / "anonymized_scores.xlsx").active.iter_rows() for c in row]
    assert "mail [EMAIL 1]" in values and len(res["all"]) == 3


def test_gui_input_folder_requires_the_setting(engine):
    client = create_app(engine).test_client()
    job = client.post("/api/jobs").get_json()["job"]
    assert client.post(f"/api/jobs/{job}/from-input-folder").status_code == 400
    assert client.get("/api/info").get_json()["input_dir"] is None
