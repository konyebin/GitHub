from datetime import datetime

import openpyxl
import pandas as pd
import pytest

from tracker_core import UNASSIGNED, build_workbook, parse_workbook

COMP = ["1. Growth Mindset", "2. Executive Presence", "3. Collaboration", "4. Business Acumen"]


def _form(tmp_path, rows, time=True):
    """Assessor form export; every activity has its own four score questions (same wording repeated)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Form1"
    header = ["ID", "Start time"] + (["Completion time"] if time else []) + ["Email", "Name"]
    header += ["Choose the candidate interviewed", "Choose your Activity (Track)"]
    for activity in ("Interview", "Role Play", "Presentation"):
        header += COMP + [f"{activity} Comments (mandatory)", f"Hiring recommendation (Team Fit) - {activity}"]
    header += ["If Stand-by Candidate provide Comments"]
    ws.append(header)
    base = len(header) - 1 - 3 * 6
    for i, (name, activity, when, scores, comment, rec, standby) in enumerate(rows, start=1):
        row = [i, when] + ([when] if time else []) + ["a@x.com", "Assessor", name, activity]
        block = {"Interview": 0, "Role Play": 1, "Presentation": 2}.get(activity)
        for b in range(3):
            if b == block:
                row += list(scores) + [comment, rec]
            else:
                row += [None] * 6
        row.append(standby)
        ws.append(row)
    path = tmp_path / "form.xlsx"
    wb.save(path)
    return path


def d(day, hour=9):
    return datetime(2026, 10, day, hour)


def _complete(name, t=0):
    return [
        (name, "Interview", d(7, 9 + t), (4, 4, 4, 4), "great talk", "Hire", None),
        (name, "Role Play", d(7, 10 + t), (3, 3, 3, 3), "ok", "Standby", "needs depth"),
        (name, "Presentation", d(7, 11 + t), (2, 2, 2, 2), "weak", "No Hire", None),
    ]


def test_complete_candidate_maps_every_activity(tmp_path):
    result = parse_workbook(_form(tmp_path, _complete("Ada Lovelace")))
    assert result.layout == "responses"
    row = result.df.iloc[0]
    assert (row["Interview"], row["Role Play"], row["Presentation"]) == (16.0, 12.0, 8.0)
    assert row["Total"] == 36.0 and row["Complete"]
    assert row["Interview Rec"] == "Hire" and row["Role Play Rec"] == "Standby" and row["Presentation Rec"] == "No Hire"
    assert row["Role Play Standby"] == "needs depth"
    assert row["Interview Notes"] == "great talk"
    assert row["Interview C3"] == 4 and row["Role Play C1"] == 3
    assert row["Source Status"] == UNASSIGNED and row["Entry Check"] == ""
    assert result.checks == []
    assert result.competencies["Role Play"] == COMP


def test_missing_activity_is_reported_and_incomplete(tmp_path):
    rows = _complete("Ada Lovelace")[:2]
    result = parse_workbook(_form(tmp_path, rows))
    row = result.df.iloc[0]
    assert not row["Complete"] and pd.isna(row["Presentation"])
    assert row["Entry Check"] == "Missing Presentation"
    assert [(c["Issue"], c["Activity"]) for c in result.checks] == [("Missing", "Presentation")]


def test_latest_completion_time_wins_regardless_of_row_order(tmp_path):
    rows = _complete("Ada Lovelace")
    later = ("ada lovelace ", "Interview", d(8, 9), (1, 1, 1, 1), "redo", "No Hire", None)
    earlier = ("Ada Lovelace", "Interview", d(6, 9), (4, 4, 4, 4), "mistake", "Hire", None)
    result = parse_workbook(_form(tmp_path, [later] + rows + [earlier]))
    assert len(result.df) == 1
    row = result.df.iloc[0]
    assert row["Interview"] == 4.0 and row["Interview Notes"] == "redo" and row["Interview Rec"] == "No Hire"
    assert row["Entry Check"] == "Interview x3 (latest used)"
    assert [c["Issue"] for c in result.checks] == ["Repeated"]
    assert "2026-10-08" in result.checks[0]["Detail"]


def test_without_completion_time_last_row_wins(tmp_path):
    rows = _complete("Ada Lovelace") + [("Ada Lovelace", "Interview", d(7), (2, 2, 2, 2), "fixed", "Standby", None)]
    result = parse_workbook(_form(tmp_path, rows, time=False))
    assert result.df.iloc[0]["Interview Notes"] == "fixed"


def test_unrecognised_activity_and_examples(tmp_path):
    rows = _complete("Ada Lovelace") + [
        ("Ada Lovelace", "Whiteboard", d(7), (4, 4, 4, 4), "?", "Hire", None),
        ("Example Person", "Interview", d(7), (4, 4, 4, 4), "?", "Hire", None),
    ]
    result = parse_workbook(_form(tmp_path, rows))
    assert list(result.df["Candidate"]) == ["Ada Lovelace"]
    assert result.skipped_examples == 1
    assert [c["Issue"] for c in result.checks] == ["Unrecognised activity"]


def test_rating_text_and_export(tmp_path):
    rows = [
        ("Ben Ng", "Interview", d(7), ("4 - Exceeds", "3 - Meets", 3, 2), "c", "Hire", None),
        ("Ben Ng", "Role Play", d(7), (3, 3, 3, 3), "c", "Stand by", "why"),
    ]
    result = parse_workbook(_form(tmp_path, rows))
    row = result.df.iloc[0]
    assert row["Interview"] == 12.0 and row["Role Play Rec"] == "Standby"
    df = result.df.copy()
    df["Status"] = UNASSIGNED
    df["Employee #"] = ""
    df["Re-evaluate On"] = None
    df["Decision Notes"] = ""
    import io

    ws = openpyxl.load_workbook(io.BytesIO(build_workbook(df, [], 0.85, 0.7)))["All Candidates"]
    headers = [c.value for c in ws[1]]
    data = [c.value for c in ws[2]]
    assert data[headers.index("Entry Check")] == "Missing Presentation"
    assert data[headers.index("Role Play Standby Notes")] == "why"
    assert data[headers.index("Role Play Recommendation")] == "Standby"


def test_not_a_form_or_scores_sheet_still_errors(tmp_path):
    wb = openpyxl.Workbook()
    wb.active.append(["a", "b"])
    path = tmp_path / "x.xlsx"
    wb.save(path)
    with pytest.raises(ValueError):
        parse_workbook(path)


def test_score_order_does_not_change_totals(tmp_path):
    def run(scores):
        rows = [(n, a, d(7), scores, "c", "Hire", None) for n, a in [("Ben Ng", "Interview"), ("Ben Ng", "Role Play"), ("Ben Ng", "Presentation")]]
        return parse_workbook(_form(tmp_path, rows)).df.iloc[0]

    a, b = run((1, 2, 3, 4)), run((4, 2, 1, 3))
    assert (a["Interview"], a["Total"], a["Overall %"]) == (b["Interview"], b["Total"], b["Overall %"]) == (10.0, 30.0, 0.625)


def test_header_wording_variants(tmp_path):
    path = _form(tmp_path, _complete("Ada Lovelace"))
    wb = openpyxl.load_workbook(path)
    ws = wb.active
    for cell in ws[1]:
        if cell.value == "Choose the candidate interviewed":
            cell.value = "Choose the candidate interviewed *"
        elif cell.value == "Choose your Activity (Track)":
            cell.value = "Choose your Activity (Track)\n(required)"
    wb.save(path)
    result = parse_workbook(path)
    assert result.layout == "responses" and result.df.iloc[0]["Total"] == 36.0


def test_unreadable_workbook_error_shows_headings(tmp_path):
    wb = openpyxl.Workbook()
    wb.active.title = "Data"
    wb.active.append(["Person", "Round", "Mark"])
    path = tmp_path / "x.xlsx"
    wb.save(path)
    with pytest.raises(ValueError, match="Person | Round | Mark"):
        parse_workbook(path)


def test_manual_column_mapping_and_value_mapping(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Responses"
    ws.append(["Report title"])
    ws.append(["Who", "Station", "Done at", "Q1", "Q2", "Q3", "Q4", "Notes"])
    for who, station, hour, scores in [
        ("Cy", "Panel", 9, (4, 4, 4, 4)), ("Cy", "Pitch", 10, (3, 3, 3, 3)), ("Cy", "Acting", 11, (2, 2, 2, 2)),
        ("Cy", "Acting", 12, (4, 4, 3, 3)),
    ]:
        ws.append([who, station, datetime(2026, 10, 7, hour)] + list(scores) + ["n"])
    path = tmp_path / "odd.xlsx"
    wb.save(path)
    with pytest.raises(ValueError):
        parse_workbook(path)
    from tracker_core import distinct_values, guess_columns, guess_columns_from_data, sheet_overview

    overview = sheet_overview(path.read_bytes())[0]
    assert overview["header_row"] == 2 and overview["headers"][:3] == ["Who", "Station", "Done at"]
    assert [v for v, _ in distinct_values(path.read_bytes(), "Responses", 2, 1)][0] == "Acting"
    mapping = {
        "sheet": "Responses", "header_row": 2, "candidate": 0, "activity": 1, "time": 2,
        "values": {"Panel": "Interview", "Acting": "Role Play", "Pitch": "Presentation"},
    }
    result = parse_workbook(path, mapping=mapping)
    row = result.df.iloc[0]
    assert (row["Interview"], row["Role Play"], row["Presentation"]) == (16.0, 14.0, 12.0)
    assert row["Entry Check"] == "Role Play x2 (latest used)"
    assert guess_columns(overview["headers"])["candidate"] == 0
    guessed = guess_columns_from_data(path.read_bytes(), "Responses", 2, overview["headers"])
    assert guessed == {"candidate": 0, "activity": guessed["activity"], "time": 2}


def test_scores_sheet_round_trip(tmp_path):
    from pathlib import Path

    result = parse_workbook(_form(tmp_path, _complete("Ada Lovelace") + _complete("Ben Ng")[:2]))
    template = Path(__file__).parent.parent / "samples" / "FY27Q3_AMER_ASE_Scores_template.xlsx"
    from tracker_core import scores_sheet_from_df

    for tpl in (template, None):
        data = scores_sheet_from_df(result.df, tpl)
        back = parse_workbook(data)
        assert back.layout == "scores" and list(back.df["Candidate"]) == ["Ada Lovelace", "Ben Ng"]
        assert list(back.df["Total"]) == list(result.df["Total"])
        assert back.df.iloc[0]["Role Play Notes"] == "ok | Standby: needs depth"
    ws = openpyxl.load_workbook(__import__("io").BytesIO(scores_sheet_from_df(result.df, template))).active
    assert ws["H10"].value == "=SUM(D10:G10)" and ws["Z11"].value == "=Y11/48" and ws["I10"].value == "Yes"


def test_real_form_quirks(tmp_path):
    """Headings seen in the real export: assessor-list column named like the activity column, long numbered
    competency headings that mention 'Assessor Look-For', non-breaking spaces, and one standby column per activity."""
    nb = "\u00a0"
    wb = openpyxl.Workbook()
    ws = wb.active
    header = ["ID", "Start time", "Completion time", "Email", "Name", "Choose the candidate interviewed",
              "Choose the Assessors in your Activity (Track)", "Choose your Activity (Track)"]
    blocks = {}
    for activity in ("Role Play", "Interview", "Presentation"):
        header.append(f"{activity} Comments{nb}(mandatory)")
        blocks[activity] = len(header)
        header += [f"{n}. Skill {n} |{nb}Does a thing.\nAssessor Look-For: Did candidate shine in the interview presentation?" for n in range(1, 5)]
        header += [f"Hiring recommendation (Team Fit) - {activity}", "If Stand-by Candidate provide Comments"]
    header.append("Last modified time")
    ws.append(header)
    order = ["Role Play", "Interview", "Presentation"]

    def add(i, name, activity, hour, scores, rec):
        row = [None] * len(header)
        row[0], row[2], row[3], row[4] = i, datetime(2026, 11, 9, hour), "a@x.com", "Assessor"
        row[5], row[6], row[7] = name, "Someone;Else;", activity + nb
        base = 8 + order.index(activity) * 7
        row[base] = f"{activity} comment"
        row[base + 1 : base + 5] = list(scores)
        row[base + 5], row[base + 6] = rec + nb, "standby words"
        ws.append(row)

    add(1, "Dee Roe", "Role Play", 9, (1, 3, 3, 2), "Stand-By")
    add(2, "Dee Roe", "Interview", 10, (3, 3, 3, 3), "Hire")
    add(3, "Dee Roe", "Presentation", 11, (2, 4, 4, 3), "Yes")
    path = tmp_path / "real.xlsx"
    wb.save(path)
    result = parse_workbook(path)
    row = result.df.iloc[0]
    assert (row["Interview"], row["Role Play"], row["Presentation"]) == (12.0, 9.0, 13.0)
    assert row["Role Play Rec"] == "Standby" and row["Presentation Rec"] == "Hire"
    assert row["Role Play Notes"] == "Role Play comment" and result.checks == []
    assert result.competencies["Role Play"][0] == "1. Skill 1"
