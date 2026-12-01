import openpyxl
import pytest

from conftest import FAKE_PII, make_xlsx, xlsx_all_text
from pii_anonymizer import cli


@pytest.fixture
def anonymized(tmp_path, engine, monkeypatch):
    src = tmp_path / "in" / "roster.xlsx"
    src.parent.mkdir()
    make_xlsx(src)
    monkeypatch.setattr(cli, "Engine", lambda **kw: engine)
    results = cli.run([src], out_dir=tmp_path / "out", engine=engine)
    assert results[0].status == "anonymized", results[0].notes
    return src, results[0]


def test_xlsx_is_saved_as_anonymized_name_xlsx(anonymized, tmp_path):
    _src, result = anonymized
    assert result.output.endswith("/anonymized_roster.xlsx")  # workbooks keep their name behind "anonymized_", no candidate number
    openpyxl.load_workbook(result.output)  # still a valid workbook


def test_no_pii_survives_anywhere_in_the_package(anonymized):
    _src, result = anonymized
    text = xlsx_all_text(result.output)
    for needle in FAKE_PII:
        assert needle not in text, needle


def test_all_sheets_including_hidden_are_anonymized_and_structure_kept(anonymized):
    _src, result = anonymized
    wb = openpyxl.load_workbook(result.output)
    assert len(wb.sheetnames) == 4 and "Roster" in wb.sheetnames and "Summary" in wb.sheetnames
    assert wb["Hidden"].sheet_state == "hidden"
    assert "[PERSON 1]" in wb["Roster"]["A2"].value and wb["Roster"]["B2"].value == "[EMAIL 1]"
    assert wb["Roster"]["C2"].value == "[PHONE 1]"  # a phone typed as a number
    assert wb["Roster"]["C3"].value == "[PHONE 1]"
    assert "[EMAIL 1]" in wb["Hidden"]["A1"].value and "[PERSON " in wb["Hidden"]["A1"].value
    assert wb["Roster"]["A1"].value == "Name" and wb["Summary"]["B1"].value == 2  # untouched


def test_formulas_stay_valid_and_follow_renamed_sheets(anonymized):
    _src, result = anonymized
    wb = openpyxl.load_workbook(result.output)
    assert wb["Roster"]["E3"].value == "=SUM(1,2)"
    assert "Xiomara" not in wb["Roster"]["E2"].value and wb["Roster"]["E2"].value.startswith('="Hello "')
    renamed = [n for n in wb.sheetnames if n not in ("Roster", "Summary", "Hidden")][0]
    assert "Xiomara" not in renamed and len(renamed) <= 31
    assert wb["Summary"]["D1"].value == f"='{renamed}'!A1"
    assert wb["Summary"]["B2"].value == "=Roster!A2" and wb["Summary"]["C2"].value == "=COUNTA(Roster!A2:A3)"
    assert wb.defined_names["tab"].attr_text == f"'{renamed}'!$A$1"


def test_comments_headers_links_and_properties(anonymized):
    _src, result = anonymized
    wb = openpyxl.load_workbook(result.output)
    assert "Priya" not in wb["Roster"]["D2"].comment.text and wb["Roster"]["D2"].comment.author != "Olusegun Adeyemi"
    assert wb["Roster"]["B3"].hyperlink is None or "xq@example.com" not in wb["Roster"]["B3"].hyperlink.target
    assert "Xiomara" not in (wb["Roster"].oddHeader.center.text or "")
    assert "Adeyemi" not in (wb.properties.creator or "") and "Xiomara" not in (wb.properties.title or "")


def test_report_names_sheet_and_cell(anonymized):
    _src, result = anonymized
    where = {f.location for f in result.findings}
    assert any(w.startswith("Roster!B2") for w in where)
    assert any(w.startswith("Hidden!A1") for w in where)
    assert "sheet name" in where
    assert any("(number)" in w for w in where)


def test_original_is_untouched_and_dry_run_writes_nothing(tmp_path, engine):
    src = tmp_path / "a.xlsx"
    make_xlsx(src)
    before = src.read_bytes()
    results = cli.run([src], out_dir=tmp_path / "out", dry_run=True, engine=engine)
    assert results[0].status == "dry-run" and results[0].findings
    assert src.read_bytes() == before and not (tmp_path / "out").exists()


def test_legacy_and_macro_excel_are_explained(tmp_path):
    for ext in (".xls", ".xlsm"):
        (tmp_path / f"a{ext}").write_bytes(b"x")
    files, skipped = cli.discover([tmp_path])
    assert not files and len(skipped) == 2 and all("xlsx" in s.notes[0] for s in skipped)


def test_workbook_names_are_prefixed_and_unique(tmp_path, engine):
    d = tmp_path / "in"
    (d / "q3").mkdir(parents=True)
    make_xlsx(d / "FY27Q3_AMER_ASE_Scores_TEST_DATA.xlsx")
    make_xlsx(d / "q3" / "FY27Q3_AMER_ASE_Scores_TEST_DATA.xlsx")  # same name in another folder
    results = cli.run([d], out_dir=tmp_path / "out", engine=engine)
    names = sorted(p.name for p in (tmp_path / "out").iterdir())
    assert names == [
        "anonymized_FY27Q3_AMER_ASE_Scores_TEST_DATA (2).xlsx",
        "anonymized_FY27Q3_AMER_ASE_Scores_TEST_DATA.xlsx",
    ]
    # the source is updated under the same name and run again: its anonymized copy is replaced, not numbered
    cli.run([d / "q3"], out_dir=tmp_path / "out", engine=engine)
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == names
    # an anonymized workbook is never anonymized again
    again = cli.run([tmp_path / "out" / "anonymized_FY27Q3_AMER_ASE_Scores_TEST_DATA.xlsx"], out_dir=tmp_path / "out", engine=engine)
    assert again[0].status == "skipped"


def test_updated_workbook_replaces_its_anonymized_copy(tmp_path, engine):
    src = tmp_path / "in" / "scores.xlsx"
    src.parent.mkdir()
    make_xlsx(src)
    out = tmp_path / "out"
    cli.run([src], out_dir=out, engine=engine)
    first = (out / "anonymized_scores.xlsx").read_bytes()
    wb = openpyxl.load_workbook(src)  # the owner adds a row to the same file
    wb.worksheets[0]["A30"] = "Follow-up scheduled, reach fake.person@example.test"
    wb.save(src)
    result = cli.run([src], out_dir=out, engine=engine)[0]
    assert [p.name for p in out.iterdir()] == ["anonymized_scores.xlsx"]
    assert (out / "anonymized_scores.xlsx").read_bytes() != first
    text = xlsx_all_text(result.output)
    assert "fake.person@example.test" not in text and "[EMAIL 1]" in text
