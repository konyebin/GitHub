"""Linking a candidate's resume to spreadsheet rows by exact name. All names are fake."""

import openpyxl
import pytest

from conftest import FAKE_PII, docx_text, make_docx, xlsx_all_text
from pii_anonymizer import cli
from pii_anonymizer.engine import Engine
from pii_anonymizer.linking import CandidateLinker, normalize_name
from pii_anonymizer.models import NAME, Span


def test_span_label_overrides_the_placeholder_only_when_set():
    assert Span(0, 3, NAME, "x").placeholder == "[NAME]"
    assert Span(0, 3, NAME, "x", label="[CANDIDATE 3]").placeholder == "[CANDIDATE 3]"


def test_normalize_name_ignores_case_accents_and_separators_but_keeps_order():
    assert normalize_name("Jane_Doe") == normalize_name("jane  DOE") == normalize_name("Jané-Doe") == "jane doe"
    assert normalize_name("Doe, Jane") == "doe jane" != normalize_name("Jane Doe")
    assert normalize_name("Jane M. Doe") != normalize_name("Jane Doe")


def make_roster(path, names):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Name", "Email"])
    for n in names:
        ws.append([n, "xq@example.com"])
    wb.save(path)


@pytest.fixture
def batch(tmp_path):
    """A resume for Xiomara Quispe (name in the text), a roster listing her and two people without resumes."""
    d = tmp_path / "in"
    d.mkdir()
    make_docx(d / "resume_one.docx")  # mentions "Xiomara Quispe", "Priya Ramanathan", "Olusegun Adeyemi"
    make_roster(d / "roster.xlsx", ["Xiomara Quispe", "Priya Ramanathan", "Olusegun Adeyemi"])
    return d


def run(batch, tmp_path, engine, **kw):
    return cli.run([batch], out_dir=tmp_path / "out", engine=engine, **kw)


def cell(path, ref, sheet="Sheet"):
    return openpyxl.load_workbook(path)[sheet][ref].value


def test_resume_and_spreadsheet_share_the_same_number(batch, tmp_path, engine):
    results = {r.source.rsplit("/", 1)[-1]: r for r in run(batch, tmp_path, engine)}
    resume, roster = results["resume_one.docx"], results["roster.xlsx"]
    assert resume.status == roster.status == "anonymized"
    n = int(resume.output.rsplit("candidate", 1)[1].split(".")[0].split("_")[0])
    text = docx_text(resume.output)
    assert f"[CANDIDATE {n}]" in text and "Xiomara" not in text
    # the roster uses the same number for the same person; people without a resume are numbered separately
    assert cell(roster.output, "A2", "Sheet") == f"[CANDIDATE {n}]"
    assert cell(roster.output, "B2", "Sheet") == "[EMAIL 1]"
    # Priya and Olusegun are only mentioned in the resume (not its own name), so they are not tied to it
    assert cell(roster.output, "A3") == "[PERSON 1]" and cell(roster.output, "A4") == "[PERSON 2]"
    assert any("linked" in note for note in resume.notes)
    blob = xlsx_all_text(roster.output)
    assert not any(p in blob for p in FAKE_PII)


def test_name_in_the_filename_links_when_the_text_does_not_say_it(tmp_path, engine):
    d = tmp_path / "in"
    d.mkdir()
    (d / "Xiomara_Quispe.txt").write_text("Skills: plumbing and welding.\n")
    make_roster(d / "roster.xlsx", ["Xiomara Quispe", "Priya Ramanathan"])
    by_name = {r.source.rsplit("/", 1)[-1]: r for r in cli.run([d], out_dir=tmp_path / "out", engine=engine)}
    out = by_name["Xiomara_Quispe.txt"].output
    n = out.rsplit("candidate", 1)[1].split(".")[0]
    assert cell(by_name["roster.xlsx"].output, "A2") == f"[CANDIDATE {n}]"
    assert cell(by_name["roster.xlsx"].output, "A3") == "[PERSON 1]"  # no resume: ordinary anonymization


def test_different_format_does_not_link(tmp_path, engine):
    d = tmp_path / "in"
    d.mkdir()
    (d / "Xiomara Quispe.txt").write_text("Skills: plumbing.\n")
    make_roster(d / "roster.xlsx", ["Quispe, Xiomara"])  # same person, other format: not linked, still anonymized
    by_name = {r.source.rsplit("/", 1)[-1]: r for r in cli.run([d], out_dir=tmp_path / "out", engine=engine)}
    assert "CANDIDATE" not in str(cell(by_name["roster.xlsx"].output, "A2"))
    assert "Quispe" not in str(cell(by_name["roster.xlsx"].output, "A2"))


def test_name_shared_by_two_resumes_is_not_linked(tmp_path, engine):
    d = tmp_path / "in"
    d.mkdir()
    (d / "Xiomara Quispe.txt").write_text("Skills: plumbing.\n")
    (d / "Xiomara_Quispe (2).txt").write_text("Skills: welding.\n")
    make_roster(d / "roster.xlsx", ["Xiomara Quispe"])
    results = cli.run([d], out_dir=tmp_path / "out", engine=engine)
    roster = next(r for r in results if r.source.endswith("roster.xlsx"))
    assert cell(roster.output, "A2") == "[PERSON 1]"
    assert any("not linked" in note for note in roster.notes)
    assert not any("linked to a spreadsheet" in n for r in results for n in r.notes)


def test_no_link_flag_and_no_spreadsheet_behave_as_before(batch, tmp_path, engine):
    results = run(batch, tmp_path, engine, link=False)
    roster = next(r for r in results if r.source.endswith("roster.xlsx"))
    assert cell(roster.output, "A2") == "[PERSON 1]"
    only_resume = tmp_path / "solo"
    only_resume.mkdir()
    make_docx(only_resume / "resume_one.docx")
    res = cli.run([only_resume], out_dir=tmp_path / "out2", engine=engine)
    assert "[CANDIDATE" not in docx_text(res[0].output)


def test_linked_number_is_reserved_even_when_other_files_come_first(tmp_path, engine):
    d = tmp_path / "in"
    d.mkdir()
    (d / "a.txt").write_text("Mail xq@example.com\n")  # sorted before the linked resume; must not take its number
    (d / "Xiomara Quispe.txt").write_text("Skills: plumbing.\n")
    make_roster(d / "roster.xlsx", ["Xiomara Quispe"])
    results = cli.run([d], out_dir=tmp_path / "out", engine=engine)
    outputs = sorted(r.output.rsplit("/", 1)[-1] for r in results)
    assert len(set(outputs)) == 3
    roster = next(r for r in results if r.source.endswith("roster.xlsx"))
    resume = next(r for r in results if r.source.endswith("Xiomara Quispe.txt"))
    n = resume.output.rsplit("candidate", 1)[1].split(".")[0]
    assert cell(roster.output, "A2") == f"[CANDIDATE {n}]"


def test_nothing_about_the_link_is_written_to_disk(batch, tmp_path, engine):
    before = set(tmp_path.rglob("*"))
    results = run(batch, tmp_path, engine)
    out = tmp_path / "out"
    assert {p for p in tmp_path.rglob("*")} - before == {out, *out.iterdir()}  # only the anonymized copies
    assert sorted(p.suffix for p in out.iterdir()) == [".docx", ".xlsx"]
    assert not any(n in p.name for p in out.iterdir() for n in ("Xiomara", "Quispe"))


def test_linker_is_plain_in_memory_state(batch, tmp_path, engine):
    linker = CandidateLinker()
    files = [batch / "resume_one.docx", batch / "roster.xlsx"]
    taken: set[int] = set()
    linker.plan(files, engine.with_linker(None), tmp_path / "empty", taken)
    assert linker.active and linker.linked_files == 1
    n = linker.number_for_file(batch / "resume_one.docx")
    assert n in taken and linker.label_for("xiomara   QUISPE") == f"[CANDIDATE {n}]"
    assert linker.label_for("Somebody Else") is None and linker.label_for("Xiomara") is None
    assert not (tmp_path / "empty").exists()


def number_in(path) -> str:
    return str(path).rsplit("candidate", 1)[1].split(".")[0].split("_")[0]


def test_resume_word_in_the_filename_is_ignored_for_matching_but_kept_in_the_output_name(tmp_path, engine):
    d = tmp_path / "in"
    d.mkdir()
    (d / "Xiomara_Quispe_resume.txt").write_text("Skills: plumbing.\n")  # no name in the body: the filename carries it
    make_roster(d / "roster.xlsx", ["Xiomara Quispe"])
    results = {r.source.rsplit("/", 1)[-1]: r for r in cli.run([d], out_dir=tmp_path / "out", engine=engine)}
    out = results["Xiomara_Quispe_resume.txt"].output
    n = number_in(out)
    assert out.endswith(f"candidate{n}_resume.docx")  # PDFs and text still become Word files
    assert cell(results["roster.xlsx"].output, "A2") == f"[CANDIDATE {n}]"
    # the saved copy is still recognised as an output and never anonymized again
    again = cli.run([tmp_path / "out" / f"candidate{n}_resume.docx"], out_dir=tmp_path / "out", engine=engine)
    assert again[0].status == "skipped"


def test_bare_first_name_on_a_row_follows_that_rows_candidate(tmp_path, engine):
    """"Priya" in a note belongs to the candidate on the same row: Priya Ramanathan is one candidate and
    Priya Ramanujan another, even though both notes are the very same shared string."""
    d = tmp_path / "in"
    d.mkdir()
    (d / "Priya_Ramanathan_resume.txt").write_text("Skills: plumbing.\n")
    (d / "Priya_Ramanujan_resume.txt").write_text("Skills: welding.\n")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Name", "Notes"])
    ws.append(["Priya Ramanathan", "Priya was great"])
    ws.append(["Priya Ramanujan", "Priya was great"])  # identical text, so one shared string for both rows
    ws.append(["Somebody Else", "Priya was great"])  # a row with no linked candidate: ordinary anonymization
    wb.save(d / "roster.xlsx")
    results = {r.source.rsplit("/", 1)[-1]: r for r in cli.run([d], out_dir=tmp_path / "out", engine=engine)}
    a = number_in(results["Priya_Ramanathan_resume.txt"].output)
    b = number_in(results["Priya_Ramanujan_resume.txt"].output)
    assert a != b
    sheet = results["roster.xlsx"].output
    assert cell(sheet, "A2") == f"[CANDIDATE {a}]" and cell(sheet, "B2") == f"[CANDIDATE {a}] was great"
    assert cell(sheet, "A3") == f"[CANDIDATE {b}]" and cell(sheet, "B3") == f"[CANDIDATE {b}] was great"
    assert "CANDIDATE" not in cell(sheet, "B4") and "Priya" not in cell(sheet, "B4")
    assert "Priya" not in xlsx_all_text(sheet)


def test_bare_name_in_a_linked_resume_is_that_candidate(tmp_path, engine):
    d = tmp_path / "in"
    d.mkdir()
    (d / "Xiomara_Quispe_resume.txt").write_text("Xiomara Quispe\nXiomara led the team. Reviewer: Priya Ramanathan\n")
    make_roster(d / "roster.xlsx", ["Xiomara Quispe"])
    results = {r.source.rsplit("/", 1)[-1]: r for r in cli.run([d], out_dir=tmp_path / "out", engine=engine)}
    text = docx_text(results["Xiomara_Quispe_resume.txt"].output)
    n = number_in(results["Xiomara_Quispe_resume.txt"].output)
    assert text.splitlines()[1].startswith(f"[CANDIDATE {n}] led the team")
    assert "Priya" not in text and "Ramanathan" not in text and text.count(f"[CANDIDATE {n}]") == 2  # the reviewer stays [PERSON 1]


def make_screen_review(path, rows):
    """A screen-review style sheet: 'Full name' and 'Recruiter' headers, then (candidate, recruiter, note) rows."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Full name", "Recruiter", "Notes"])
    for row in rows:
        ws.append(list(row))
    wb.save(path)


ROWS = [
    ("Xiomara Quispe", "Priya Ramanathan", "Xiomara was great to speak with."),
    ("Olusegun Adeyemi", "Marcus Bellamy", "Olusegun needs practice."),
    ("Olusegun Adeyemo", "Priya Ramanathan", "Different person, similar name."),
]


def test_candidates_without_a_resume_and_recruiters_are_numbered(tmp_path, engine):
    d = tmp_path / "in"
    d.mkdir()
    make_docx(d / "resume_one.docx")
    make_screen_review(d / "screen.xlsx", ROWS)
    results = {r.source.rsplit("/", 1)[-1]: r for r in run(d, tmp_path, engine)}
    n = int(results["resume_one.docx"].output.rsplit("candidate", 1)[1].split(".")[0].split("_")[0])
    ws = openpyxl.load_workbook(results["screen.xlsx"].output)["Sheet"]
    candidates = [ws[f"A{i}"].value for i in (2, 3, 4)]
    assert candidates[0] == f"[CANDIDATE {n}]"  # linked to the resume
    others = candidates[1:]
    assert all(c.startswith("[CANDIDATE ") for c in others) and len(set(others + [candidates[0]])) == 3  # one number each
    assert n not in {int(c[11:-1]) for c in others}
    # the same recruiter is the same number on every row; a different one differs; no real name survives
    assert ws["B2"].value == ws["B4"].value == "[RECRUITER 1]" and ws["B3"].value == "[RECRUITER 2]"
    assert ws["C2"].value.startswith(f"[CANDIDATE {n}] was great")  # bare first name on the candidate's own row
    blob = xlsx_all_text(results["screen.xlsx"].output)
    assert not any(p in blob for p in ("Priya", "Marcus", "Olusegun", "Xiomara", "Ramanathan", "Bellamy"))


def test_sheet_only_candidates_are_numbered_without_any_resume_and_never_reuse_a_resume_number(tmp_path, engine):
    d = tmp_path / "in"
    d.mkdir()
    make_screen_review(d / "screen.xlsx", ROWS[1:] + [("Thandiwe Nkosi", "Marcus Bellamy", "ok")])
    make_docx(d / "someone_else.docx")  # a resume that no sheet names: it stays an ordinary candidateN file
    results = {r.source.rsplit("/", 1)[-1]: r for r in run(d, tmp_path, engine)}
    ws = openpyxl.load_workbook(results["screen.xlsx"].output)["Sheet"]
    numbers = {int(ws[f"A{i}"].value[11:-1]) for i in (2, 3, 4)}
    assert len(numbers) == 3 and not any("linked" in n for n in results["someone_else.docx"].notes)
    resume_n = int(results["someone_else.docx"].output.rsplit("candidate", 1)[1].split(".")[0])
    assert resume_n not in numbers  # candidateN.docx never carries a number already used for a sheet candidate


def test_the_same_person_has_the_same_number_in_every_workbook(tmp_path, engine):
    d = tmp_path / "in"
    d.mkdir()
    make_screen_review(d / "a.xlsx", ROWS)
    make_screen_review(d / "b.xlsx", ROWS[::-1])
    results = {r.source.rsplit("/", 1)[-1]: r for r in run(d, tmp_path, engine)}
    a = openpyxl.load_workbook(results["a.xlsx"].output)["Sheet"]
    b = openpyxl.load_workbook(results["b.xlsx"].output)["Sheet"]
    assert [a[f"A{i}"].value for i in (2, 3, 4)] == [b[f"A{i}"].value for i in (4, 3, 2)]
    assert [a[f"B{i}"].value for i in (2, 3, 4)] == [b[f"B{i}"].value for i in (4, 3, 2)]


def test_no_link_leaves_names_as_plain_name(tmp_path, engine):
    d = tmp_path / "in"
    d.mkdir()
    make_screen_review(d / "screen.xlsx", ROWS)
    result = run(d, tmp_path, engine, link=False)[0]
    ws = openpyxl.load_workbook(result.output)["Sheet"]
    assert ws["A2"].value == "[PERSON 1]" and ws["B2"].value == "[PERSON 2]"  # numbered, not [CANDIDATE n]


def test_role_columns_anonymize_names_the_detector_would_miss(tmp_path, engine):
    d = tmp_path / "in"
    d.mkdir()
    make_screen_review(d / "screen.xlsx", [("Zxqv Plmrt", "Wvbn Qtrs", "ok")])
    ws = openpyxl.load_workbook(run(d, tmp_path, engine)[0].output)["Sheet"]
    assert ws["A2"].value.startswith("[CANDIDATE ") and ws["B2"].value == "[RECRUITER 1]"
    assert ws["C2"].value == "ok"


# ------------------------------------------------------------------ numbered labels (per file)

from pii_anonymizer.naming import Numberer, value_key


def test_same_person_gets_the_same_number_and_new_people_get_the_next():
    n = Numberer(["Jane Doe", "Jane M. Doe", "John Smith"])
    assert n.label("NAME", "Jane Doe") == "[PERSON 1]"
    assert n.label("NAME", "JANE DOE") == "[PERSON 1]"
    assert n.label("NAME", "Jane M. Doe") == "[PERSON 1]"  # same first and last word
    assert n.label("NAME", "John Smith") == "[PERSON 2]"


def test_lone_first_name_joins_the_only_person_with_that_word_but_not_when_ambiguous():
    n = Numberer(["Jane Doe", "John Smith", "John Brown"])
    assert n.label("NAME", "Jane Doe") == "[PERSON 1]"
    assert n.label("NAME", "Jane") == "[PERSON 1]"
    assert n.label("NAME", "Smith") == "[PERSON 2]"  # John Smith
    assert n.label("NAME", "John") == "[PERSON 3]"  # John Smith or John Brown? stays separate
    assert n.label("NAME", "Brown") == "[PERSON 4]"


def test_every_category_is_numbered_on_its_own_and_values_are_matched_loosely():
    n = Numberer([])
    assert n.label("EMAIL", "A@B.com") == n.label("EMAIL", "a@b.com ") == "[EMAIL 1]"
    assert n.label("EMAIL", "c@d.com") == "[EMAIL 2]"
    assert n.label("PHONE", "(415) 555-0100") == n.label("PHONE", "+1 415.555.0100") == "[PHONE 1]"
    assert n.label("PHONE", "415 555 0199") == "[PHONE 2]"
    assert n.label("LINKEDIN", "https://www.linkedin.com/in/jane/") == n.label("LINKEDIN", "linkedin.com/in/jane?x=1") == "[LINKEDIN 1]"
    assert value_key("NAME", "Jané-Doe") == "jane doe"


def test_numbers_restart_in_every_file_and_do_not_leak_across_files(tmp_path, engine):
    d = tmp_path / "in"
    d.mkdir()
    for name, who in (("a.txt", "Maria Garcia"), ("b.txt", "Okafor Chinedu")):
        (d / name).write_text(f"Contact: {who} at {who.split()[0].lower()}@example.com or call 415-555-0101.\nAgain, {who}.\n")
    results = run(d, tmp_path, engine, link=False)
    for r in results:
        text = docx_text(r.output)
        assert text.count("[PERSON 1]") == 2 and "[PERSON 2]" not in text
        assert "[EMAIL 1]" in text and "[PHONE 1]" in text
