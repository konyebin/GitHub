"""Check whether workbooks are compatible with the ASE Candidate Tracker.

Usage: python check_workbook.py "file1.xlsx" "file2.xlsx"

Prints, for every sheet, whether the tracker can read it and exactly what is missing.
Only column headings, counts and score ranges are printed; no candidate names or comments.
"""

from __future__ import annotations

import sys

import openpyxl

import tracker_core as core


def check_sheet(ws) -> tuple[bool, list[str]]:
    notes: list[str] = []
    try:
        header_row = core._find_header_row(ws)
    except ValueError:
        return False, ["no 'Candidate Name' header in the first 40 rows"]
    headers = [core._text(ws.cell(header_row, c).value) for c in range(1, ws.max_column + 1)]
    lowered = [h.lower() for h in headers]
    notes.append(f"header row {header_row}")
    totals = [h for h in headers if h.lower().startswith("total")]
    notes.append("'Total...' columns found: " + (", ".join(totals) if totals else "none"))
    try:
        sections = core._section_columns(headers)
    except ValueError as exc:
        return False, notes + [str(exc) + " (each section needs a 'TOTAL - Interview / Role Play / Presentation' column)"]
    for label, cols in sections.items():
        items = [headers[i] or "(blank heading)" for i in cols["items"]]
        notes.append(f"{label}: 4 competency columns left of '{headers[cols['total']]}' = {items}")
        if cols["notes"] is None:
            notes.append(f"  {label}: no 'Comments' column within 3 columns right of the total (comments will be empty)")
    for optional in ("country", "salutation", "buddy"):
        if optional not in lowered:
            notes.append(f"optional column '{optional}' not present (fine, not needed)")
    if not any(h.startswith("hire") and "standby" in h for h in lowered):
        notes.append("no 'Hire / Standby / No Hire' column (fine, everyone starts Unassigned and you decide in the dashboard)")
    result = core._parse_sheet(ws, include_examples=False)
    df = result.df
    notes.append(f"{len(df)} candidate row(s) read ({result.skipped_examples} 'Example' row(s) skipped)")
    if df.empty:
        return False, notes + ["no candidate rows below the header"]
    for label in core.SECTIONS.values():
        scored = int(df[label].notna().sum())
        notes.append(f"{label}: {scored}/{len(df)} candidates have a score")
        if scored == 0:
            return False, notes + [f"no scores at all for {label}: competency cells are empty or not numeric"]
    notes.append("status counts: " + ", ".join(f"{k}={v}" for k, v in df["Source Status"].value_counts().items()))
    return True, notes


def main(paths: list[str]) -> int:
    worst = 0
    for path in paths:
        print(f"\n=== {path}")
        try:
            wb = openpyxl.load_workbook(path, data_only=True)
        except Exception as exc:
            print(f"  cannot open: {exc}")
            worst = 1
            continue
        compatible = []
        for ws in wb.worksheets:
            ok, notes = check_sheet(ws)
            print(f"\n  sheet '{ws.title}': {'COMPATIBLE' if ok else 'not usable'}")
            for note in notes:
                print(f"    - {note}")
            if ok:
                compatible.append(ws.title)
        print(f"\n  RESULT: {'compatible (uses the sheet with the most candidates)' if compatible else 'NOT compatible'}")
        worst = worst or (0 if compatible else 1)
    return worst


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1:]))
