from datetime import date

import pandas as pd
import pytest

from tracker_core import ParseResult, PARSED_COLUMNS, batch_date_from_name, combine_batches, parse_date_text

TODAY = date(2026, 12, 1)


@pytest.mark.parametrize(
    "name, expected",
    [
        ("december 10 - ASE scores.xlsx", date(2026, 12, 10)),
        ("December 10.xlsx", date(2026, 12, 10)),
        ("Dec 10th ASE FY27Q3.xlsx", date(2026, 12, 10)),
        ("12_10 - ASE FY27Q3 Americas Assessment Day(1-22).xlsx", date(2026, 12, 10)),
        ("12-10-2026 ASE.xlsx", date(2026, 12, 10)),
        ("12.10.26 ASE.xlsx", date(2026, 12, 10)),
        ("2026-12-10_ASE.xlsx", date(2026, 12, 10)),
        ("10 Dec - ASE.xlsx", date(2026, 12, 10)),
        ("anonymized_10_7 - ASE FY27Q3 Americas Assessment Day(1-22).xlsx", date(2026, 10, 7)),
        ("November 9 - ASR FY27Q3 Americas Assessment Day(1-18).xlsx", date(2026, 11, 9)),
        ("1_5 ASE.xlsx", date(2026, 1, 5)),
    ],
)
def test_dates_in_many_formats(name, expected):
    assert batch_date_from_name(name, TODAY) == expected


def test_no_date_and_later_numbers_are_ignored():
    assert batch_date_from_name("ASE scores - Day(1-18).xlsx", TODAY) is None
    assert batch_date_from_name("FY27Q3 AMER ASE Scores.xlsx", TODAY) is None
    assert batch_date_from_name("notes.xlsx", TODAY) is None


def test_future_dates_roll_back_a_year_and_typed_text_works():
    assert parse_date_text("12/10", date(2026, 3, 1)) == date(2025, 12, 10)
    assert parse_date_text("12/10", TODAY) == date(2026, 12, 10)
    assert parse_date_text("december 10", TODAY) == date(2026, 12, 10)
    assert parse_date_text("13/45", TODAY) is None
    assert parse_date_text("tomorrow", TODAY) is None


def _result(names):
    frame = pd.DataFrame([{c: "" for c in PARSED_COLUMNS} | {"Candidate": n} for n in names])
    return ParseResult(df=frame, skipped_examples=0, checks=[{"Candidate": names[0], "Issue": "Missing", "Activity": "x", "Entries": 0, "Detail": ""}])


def test_combine_tags_batches_and_keeps_names_unique():
    parts = [
        {"name": "b.xlsx", "date": date(2026, 12, 10), "result": _result(["Ada", "Cy"])},
        {"name": "a.xlsx", "date": date(2026, 10, 7), "result": _result(["Ada", "Bo"])},
        {"name": "n.xlsx", "date": None, "result": _result(["Di"])},
    ]
    out = combine_batches(parts)
    assert list(out.df["Candidate"]) == ["Ada", "Bo", "Ada (2026-12-10)", "Cy", "Di"]
    assert list(out.df["Batch"]) == ["2026-10-07", "2026-10-07", "2026-12-10", "2026-12-10", ""]
    assert list(out.df["Source File"])[0] == "a.xlsx"
    assert [(c["Candidate"], c["Batch"]) for c in out.checks] == [("Ada", "2026-10-07"), ("Ada (2026-12-10)", "2026-12-10"), ("Di", "")]
