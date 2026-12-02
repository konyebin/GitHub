"""Parsing, scoring and Excel export for the candidate tracker (no UI code)."""

from __future__ import annotations

import colorsys
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import openpyxl
import pandas as pd
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.styles.colors import COLOR_INDEX
from openpyxl.utils import get_column_letter
from openpyxl.utils.datetime import from_excel

HIRE, STANDBY, NO_HIRE, UNASSIGNED = "Hire", "Standby", "No Hire", "Unassigned"
STATUSES = [HIRE, STANDBY, NO_HIRE]
ALL_STATUSES = [UNASSIGNED, HIRE, STANDBY, NO_HIRE]

# UI colours (dark theme) and Excel colours (fill, font) per status.
UI_COLORS = {
    HIRE: "#2ECC71",
    STANDBY: "#F5C542",
    NO_HIRE: "#FF5C5C",
    UNASSIGNED: "#7C8BA1",
}
XL_COLORS = {
    HIRE: ("C6EFCE", "006100"),
    STANDBY: ("FFEB9C", "7F6000"),
    NO_HIRE: ("FFC7CE", "9C0006"),
    UNASSIGNED: ("EDEFF3", "4A5568"),
}
CISCO_BLUE = "049FD9"
NAVY = "0A1220"

ITEM_MAX = 4
SECTION_MAX = 16
TOTAL_MAX = 48

SECTIONS = {
    "interview": "Interview",
    "role play": "Role Play",
    "presentation": "Presentation",
}

DEFAULT_HIRE_THRESHOLD = 0.85
DEFAULT_STANDBY_THRESHOLD = 0.70


PARSED_COLUMNS = (
    ["Candidate", "Country", "Salutation"]
    + [f"{label}{suffix}" for label in SECTIONS.values() for suffix in ("", " Rec", " Notes", " Standby", " C1", " C2", " C3", " C4")]
    + ["Total", "Overall %", "Complete", "Source Status", "Buddy", "Source Notes", "Entry Check"]
)


@dataclass
class ParseResult:
    df: pd.DataFrame
    skipped_examples: int
    sheet: str = ""
    competencies: dict[str, list[str]] = field(default_factory=dict)
    layout: str = "scores"
    checks: list[dict[str, Any]] = field(default_factory=list)
    layout_notes: list[str] = field(default_factory=list)


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        text = str(value).strip()
        return float(text) if text else None
    except ValueError:
        return None


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def normalise_status(value: Any) -> str:
    """Map free-text status cells ('Hire', 'no hire', 'Stand by', ...) to a tracker status."""
    text = re.sub(r"[^a-z]", "", _text(value).lower())
    if not text:
        return UNASSIGNED
    if "standby" in text or text in {"hold", "waitlist", "waitlisted"}:
        return STANDBY
    if "nohire" in text or text in {"reject", "rejected", "decline", "declined", "no"}:
        return NO_HIRE
    if "hire" in text or text in {"yes", "offer", "selected"}:
        return HIRE
    return UNASSIGNED


def _fill_status(cell) -> str:
    """Infer a status from a solid green / yellow / red cell fill, if there is one."""
    fill = cell.fill
    if fill is None or fill.fill_type != "solid":
        return UNASSIGNED
    color = fill.fgColor
    rgb = None
    if color.type == "rgb" and isinstance(color.rgb, str):
        rgb = color.rgb[-6:]
    elif color.type == "indexed" and isinstance(color.indexed, int) and color.indexed < len(COLOR_INDEX):
        rgb = COLOR_INDEX[color.indexed][-6:]
    if not rgb or not re.fullmatch(r"[0-9A-Fa-f]{6}", rgb):
        return UNASSIGNED
    r, g, b = (int(rgb[i : i + 2], 16) / 255 for i in (0, 2, 4))
    hue, sat, val = colorsys.rgb_to_hsv(r, g, b)
    if sat < 0.12 or val < 0.35:
        return UNASSIGNED
    degrees = hue * 360
    if degrees <= 20 or degrees >= 340:
        return NO_HIRE
    if 20 < degrees < 75:
        return STANDBY
    if 75 <= degrees <= 170:
        return HIRE
    return UNASSIGNED


def _find_header_row(ws) -> int:
    for row in ws.iter_rows(min_row=1, max_row=min(ws.max_row, 40)):
        for cell in row:
            if _text(cell.value).lower() == "candidate name":
                return cell.row
    raise ValueError(
        "Could not find a 'Candidate Name' header row. "
        "Is this the FY27Q3 ASE Scores workbook?"
    )


def _section_columns(headers: list[str]) -> dict[str, dict[str, int]]:
    """Locate each scoring section from its 'TOTAL - <section>' column.

    The four competency columns sit immediately left of the total, and the
    recommendation / comments columns immediately right of it.
    """
    found: dict[str, dict[str, int]] = {}
    for idx, header in enumerate(headers):
        low = header.lower()
        if not low.startswith("total"):
            continue
        for needle, label in SECTIONS.items():
            if needle in low and label not in found:
                notes_idx = next(
                    (
                        j
                        for j in range(idx + 1, min(idx + 4, len(headers)))
                        if headers[j].lower().startswith("comments")
                    ),
                    None,
                )
                found[label] = {
                    "total": idx,
                    "items": list(range(max(idx - 4, 0), idx)),
                    "rec": idx + 1,
                    "notes": notes_idx,
                }
    missing = [label for label in SECTIONS.values() if label not in found]
    if missing:
        raise ValueError(f"Missing score sections in workbook: {', '.join(missing)}")
    return found


def _section_score(item_values: list[float | None], cached_total: float | None) -> float | None:
    present = [v for v in item_values if v is not None]
    if present:
        return round(sum(present) / (len(present) * ITEM_MAX) * SECTION_MAX, 2)
    if cached_total:
        return round(cached_total, 2)
    return None


def parse_workbook(source: Any, include_examples: bool = False, mapping: dict[str, Any] | None = None) -> ParseResult:
    """Read candidates from an ASE workbook (path, file object or bytes).

    Two layouts are understood: the scores sheet (one row per candidate with TOTAL columns) and the
    assessor form export (one row per assessor entry). Every sheet is checked, sheets in neither layout
    are ignored, and the sheet holding the most candidates is used. ``mapping`` (sheet, header_row, candidate,
    activity, time and values) overrides detection for a form export whose columns were chosen by hand.
    """
    if isinstance(source, (bytes, bytearray)):
        source = io.BytesIO(source)
    wb = openpyxl.load_workbook(source, data_only=True)
    if mapping:
        return _parse_responses_sheet(wb[mapping["sheet"]], include_examples, mapping)
    best: ParseResult | None = None
    problems: list[str] = []
    for ws in wb.worksheets:
        reasons = []
        for parser in (_parse_sheet, _parse_responses_sheet):
            try:
                result = parser(ws, include_examples)
            except ValueError as exc:
                reasons.append(str(exc).rstrip("."))
                continue
            if best is None or len(result.df) > len(best.df):
                best = result
            break
        else:
            problems.append(f"sheet '{ws.title}': {'; '.join(reasons)}. {_peek_headers(ws)}")
    if best is None:
        raise ValueError(
            "No usable candidates. Expected a 'Candidate Name' column with Interview / Role Play / Presentation TOTAL "
            "columns, or an assessor form export with 'Choose the candidate interviewed' and 'Choose your Activity (Track)' "
            "columns. " + " ".join(problems)
        )
    return best


def _peek_headers(ws) -> str:
    for row in ws.iter_rows(min_row=1, max_row=min(ws.max_row, 15), values_only=True):
        cells = [_text(v) for v in row if _text(v)]
        if len(cells) >= 3:
            return "First headings found: " + " | ".join(re.sub(r"\s+", " ", c)[:40] for c in cells[:14])
    return "No heading row found."


def _parse_sheet(ws, include_examples: bool) -> ParseResult:
    header_row = _find_header_row(ws)
    width = ws.max_column
    headers = [_text(ws.cell(header_row, c).value) for c in range(1, width + 1)]
    lowered = [h.lower() for h in headers]

    def col(name: str, default: int | None = None) -> int | None:
        return lowered.index(name) if name in lowered else default

    name_col = col("candidate name")
    country_col = col("country")
    salutation_col = col("salutation")
    buddy_col = col("buddy")
    sections = _section_columns(headers)
    status_col = next(
        (
            i
            for i, h in enumerate(lowered)
            if re.sub(r"\s+", " ", h).startswith("hire") and "standby" in h
        ),
        None,
    )
    notes_col = None
    if buddy_col is not None:
        for idx in range(buddy_col + 1, width):
            if lowered[idx].startswith("comments"):
                notes_col = idx
                break

    rows: list[dict[str, Any]] = []
    seen: dict[str, int] = {}
    skipped = 0
    for r in range(header_row + 1, ws.max_row + 1):
        values = [ws.cell(r, c).value for c in range(1, width + 1)]
        name = _text(values[name_col])
        if not name:
            continue
        if re.match(r"^example\b", name, re.IGNORECASE) and not include_examples:
            skipped += 1
            continue
        seen[name.lower()] = seen.get(name.lower(), 0) + 1
        if seen[name.lower()] > 1:
            name = f"{name} ({seen[name.lower()]})"

        record: dict[str, Any] = {
            "Candidate": name,
            "Country": _text(values[country_col]) if country_col is not None else "",
            "Salutation": _text(values[salutation_col]) if salutation_col is not None else "",
        }
        total = 0.0
        scored = 0
        for label, cols in sections.items():
            items = [_num(values[i]) for i in cols["items"]]
            score = _section_score(items, _num(values[cols["total"]]))
            record[label] = score
            record[f"{label} Rec"] = _text(values[cols["rec"]]) if cols["rec"] < width else ""
            record[f"{label} Notes"] = _text(values[cols["notes"]]) if cols["notes"] is not None else ""
            record[f"{label} Standby"] = ""
            for n, item in enumerate(items, start=1):
                record[f"{label} C{n}"] = item
            if score is not None:
                total += score
                scored += 1
        record["Total"] = round(total, 2)
        record["Overall %"] = round(total / TOTAL_MAX, 4)
        record["Complete"] = scored == len(sections)
        source_status = UNASSIGNED
        if status_col is not None:
            source_status = normalise_status(values[status_col])
            if source_status == UNASSIGNED:
                source_status = _fill_status(ws.cell(r, status_col + 1))
        if source_status == UNASSIGNED:
            source_status = _fill_status(ws.cell(r, name_col + 1))
        record["Source Status"] = source_status
        record["Buddy"] = _text(values[buddy_col]) if buddy_col is not None else ""
        record["Source Notes"] = _text(values[notes_col]) if notes_col is not None else ""
        record["Entry Check"] = ""
        rows.append(record)

    df = pd.DataFrame(rows, columns=None if rows else PARSED_COLUMNS)
    competencies = {
        label: [re.sub(r"\s+", " ", headers[i]).strip() or f"Competency {n}" for n, i in enumerate(cols["items"], start=1)]
        for label, cols in sections.items()
    }
    return ParseResult(df=df, skipped_examples=skipped, sheet=ws.title, competencies=competencies)


_PLAIN_HEADERS = {"id", "start time", "completion time", "email", "name", "last modified time"}
_ACTIVITY_KEYS = (("roleplay", "Role Play"), ("interview", "Interview"), ("presentation", "Presentation"))


def _norm(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _text(value).lower()).strip()


def activity_of(value: Any) -> str | None:
    """The one activity named in a header or answer, or None when it names none (or several)."""
    compact = _norm(value).replace(" ", "")
    hits = {label for key, label in _ACTIVITY_KEYS if key in compact}
    return hits.pop() if len(hits) == 1 else None


def _when(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return from_excel(value)
        except (ValueError, OverflowError):
            return None
    text = _text(value)
    if not text:
        return None
    try:
        return pd.to_datetime(text).to_pydatetime().replace(tzinfo=None)
    except (ValueError, TypeError):
        return None


def _rating(value: Any) -> float | None:
    """A score from a number or from text such as '4 - Exceeds'."""
    number = _num(value)
    if number is not None:
        return number
    match = re.match(r"^\s*(\d+(?:\.\d+)?)", _text(value))
    return float(match.group(1)) if match else None


def _is_candidate_question(header: Any) -> bool:
    h = _norm(header)
    return "candidate" in h and ("interviewed" in h or "choose" in h or "select" in h)


def _find_response_header(ws) -> int:
    for row in ws.iter_rows(min_row=1, max_row=min(ws.max_row, 40)):
        for cell in row:
            if _is_candidate_question(cell.value):
                return cell.row
    raise ValueError("no 'Choose the candidate interviewed' column")


def _parse_responses_sheet(ws, include_examples: bool, mapping: dict[str, Any] | None = None) -> ParseResult:
    """Read an assessor form export: one row per entry, with the candidate and activity chosen in each row.

    A candidate must have one entry per activity. When there are several, the one with the latest
    'Completion time' is used; missing and repeated entries are reported in `checks`.
    """
    value_map: dict[str, str | None] | None = None
    if mapping:
        header_row = int(mapping["header_row"])
        width = ws.max_column
        headers = [_text(ws.cell(header_row, c).value) for c in range(1, width + 1)]
        normed = [_norm(h) for h in headers]
        cand_col = int(mapping["candidate"])
        act_col = int(mapping["activity"])
        time_col = int(mapping["time"]) if mapping.get("time") not in (None, -1) else None
        value_map = mapping.get("values")
    else:
        header_row = _find_response_header(ws)
        width = ws.max_column
        headers = [_text(ws.cell(header_row, c).value) for c in range(1, width + 1)]
        normed = [_norm(h) for h in headers]
        cand_col = next(i for i, h in enumerate(headers) if _is_candidate_question(h))
        options = [i for i, h in enumerate(normed) if ("activity" in h or "track" in h) and i != cand_col]
        if not options:
            raise ValueError("found the candidate column but no 'Choose your Activity (Track)' column")
        hits = {i: 0 for i in options}
        for row in ws.iter_rows(min_row=header_row + 1, max_row=ws.max_row, values_only=True):
            for i in options:
                if i < len(row) and activity_of(row[i]):
                    hits[i] += 1
        act_col = max(options, key=lambda i: (hits[i], "assessor" not in normed[i], "your" in normed[i]))
        time_col = next((i for i, h in enumerate(normed) if "completion time" in h), None)

    kinds: dict[int, str] = {}
    bound: dict[int, str | None] = {}
    for i, h in enumerate(normed):
        if i in (cand_col, act_col, time_col) or not h or h in _PLAIN_HEADERS or h.startswith("points"):
            continue
        if re.match(r"^\s*\d+\s*[.)]", headers[i]):
            kinds[i] = "score"
        elif "assessor" in h or "activity" in h or "track" in h:
            continue
        elif re.search(r"stand ?by", h):
            kinds[i] = "standby"
        elif "recommend" in h or "hiring decision" in h:
            kinds[i] = "rec"
        elif "comment" in h:
            kinds[i] = "notes"
        elif "total" in h:
            kinds[i] = "total"
        else:
            kinds[i] = "score"
        bound[i] = None if kinds[i] == "score" and re.match(r"^\s*\d+\s*[.)]", headers[i]) else activity_of(headers[i])
    numbered = {i for i, k in kinds.items() if k == "score" and re.match(r"^\s*\d+\s*[.)]", headers[i])}
    if numbered:
        kinds = {i: k for i, k in kinds.items() if k != "score" or i in numbered}

    layout_notes = [
        f"candidate column: '{headers[cand_col]}'",
        f"activity column: '{headers[act_col]}'",
        f"completion time column: '{headers[time_col]}'" if time_col is not None else
        "no 'Completion time' column found, so the last row for a candidate is treated as the latest",
    ]
    for kind in ("score", "total", "rec", "notes", "standby"):
        found = [headers[i] + (f" [{bound[i]}]" if bound[i] else "") for i, k in kinds.items() if k == kind]
        layout_notes.append(f"{kind} columns ({len(found)}): " + ("; ".join(found) if found else "none"))

    entries: dict[tuple[str, str], list[dict[str, Any]]] = {}
    display: dict[str, str] = {}
    checks: list[dict[str, Any]] = []
    skipped = 0
    labels = list(SECTIONS.values())
    for r in range(header_row + 1, ws.max_row + 1):
        values = [ws.cell(r, c).value for c in range(1, width + 1)]
        name = re.sub(r"\s+", " ", _text(values[cand_col]))
        if not name:
            continue
        if re.match(r"^example\b", name, re.IGNORECASE) and not include_examples:
            skipped += 1
            continue
        raw_activity = _text(values[act_col])
        activity = value_map.get(raw_activity) if value_map is not None and raw_activity in value_map else activity_of(raw_activity)
        if activity is None:
            checks.append(
                {"Candidate": name, "Activity": raw_activity or "(blank)", "Entries": 1, "Issue": "Unrecognised activity",
                 "Detail": f"Row {r}: activity '{raw_activity}' is not Interview, Role Play or Presentation, so it was not used."}
            )
            continue
        key = name.casefold()
        display.setdefault(key, name)

        def pick(kind: str) -> list[tuple[int, Any]]:
            return [
                (i, values[i]) for i, k in kinds.items()
                if k == kind and bound[i] in (None, activity) and _text(values[i])
            ]

        items = [(i, v) for i, raw in pick("score") if (v := _rating(raw)) is not None]
        total = next((v for _, raw in pick("total") if (v := _rating(raw)) is not None), None)
        rec_raw = next((_text(v) for _, v in pick("rec")), "")
        rec = normalise_status(rec_raw)
        entries.setdefault((key, activity), []).append(
            {
                "row": r,
                "when": _when(values[time_col]) if time_col is not None else None,
                "items": items[:4],
                "extra_items": max(len(items) - 4, 0),
                "total": total,
                "rec": rec if rec != UNASSIGNED else rec_raw,
                "notes": " | ".join(_text(v) for _, v in pick("notes")),
                "standby": " | ".join(_text(v) for _, v in pick("standby")),
            }
        )

    rows: list[dict[str, Any]] = []
    competencies: dict[str, list[str]] = {}
    for key, name in display.items():
        record: dict[str, Any] = {"Candidate": name, "Country": "", "Salutation": ""}
        total = 0.0
        scored = 0
        issues: list[str] = []
        for label in labels:
            found = entries.get((key, label), [])
            if not found:
                issues.append(f"Missing {label}")
                checks.append(
                    {"Candidate": name, "Activity": label, "Entries": 0, "Issue": "Missing",
                     "Detail": f"No {label} entry for this candidate."}
                )
                chosen: dict[str, Any] = {}
            else:
                chosen = max(found, key=lambda e: (e["when"] or datetime.min, e["row"]))
                if len(found) > 1:
                    stamp = f"{chosen['when']:%Y-%m-%d %H:%M}" if chosen["when"] else f"row {chosen['row']}"
                    issues.append(f"{label} x{len(found)} (latest used)")
                    checks.append(
                        {"Candidate": name, "Activity": label, "Entries": len(found), "Issue": "Repeated",
                         "Detail": f"{len(found)} entries; used the latest ({stamp})."}
                    )
                got = len(chosen["items"])
                if chosen["total"] is None and got != 4:
                    checks.append(
                        {"Candidate": name, "Activity": label, "Entries": len(found), "Issue": "Scores",
                         "Detail": f"Found {got} of 4 individual scores in the entry used."}
                    )
                if chosen["extra_items"]:
                    checks.append(
                        {"Candidate": name, "Activity": label, "Entries": len(found), "Issue": "Scores",
                         "Detail": f"{chosen['extra_items']} more score column(s) than the 4 expected; only the first 4 were used."}
                    )
                if any(v > ITEM_MAX for _, v in chosen["items"]):
                    checks.append(
                        {"Candidate": name, "Activity": label, "Entries": len(found), "Issue": "Scores",
                         "Detail": f"A score is above the expected maximum of {ITEM_MAX}."}
                    )
                if label not in competencies and len(chosen["items"]) == 4:
                    competencies[label] = [re.sub(r"\s+", " ", headers[i].split("|")[0]).strip() for i, _ in chosen["items"]]
            values_only = [v for _, v in chosen.get("items", [])]
            score = _section_score(values_only, chosen.get("total")) if chosen else None
            record[label] = score
            record[f"{label} Rec"] = chosen.get("rec", "")
            record[f"{label} Notes"] = chosen.get("notes", "")
            record[f"{label} Standby"] = chosen.get("standby", "")
            for n in range(1, 5):
                record[f"{label} C{n}"] = values_only[n - 1] if n <= len(values_only) else None
            if score is not None:
                total += score
                scored += 1
        record["Total"] = round(total, 2)
        record["Overall %"] = round(total / TOTAL_MAX, 4)
        record["Complete"] = scored == len(labels)
        record["Source Status"] = UNASSIGNED
        record["Buddy"] = ""
        record["Source Notes"] = ""
        record["Entry Check"] = "; ".join(issues)
        rows.append(record)

    df = pd.DataFrame(rows, columns=None if rows else PARSED_COLUMNS)
    return ParseResult(
        df=df, skipped_examples=skipped, sheet=ws.title, competencies=competencies,
        layout="responses", checks=checks, layout_notes=layout_notes,
    )


def sheet_overview(source: Any) -> list[dict[str, Any]]:
    """For each sheet, the likeliest heading row (the first one with the most filled cells) and its headings."""
    if isinstance(source, (bytes, bytearray)):
        source = io.BytesIO(source)
    wb = openpyxl.load_workbook(source, data_only=True, read_only=False)
    out = []
    for ws in wb.worksheets:
        best_row, best_count = 1, -1
        for r, row in enumerate(ws.iter_rows(min_row=1, max_row=min(ws.max_row, 25), values_only=True), start=1):
            count = sum(1 for v in row if _text(v))
            if count > best_count:
                best_row, best_count = r, count
        out.append({"title": ws.title, "rows": ws.max_row, "header_row": best_row, "headers": row_headers(wb, ws.title, best_row)})
    return out


def row_headers(source: Any, sheet: str, row: int) -> list[str]:
    wb = source if isinstance(source, openpyxl.Workbook) else openpyxl.load_workbook(
        io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source, data_only=True
    )
    ws = wb[sheet]
    return [re.sub(r"\s+", " ", _text(ws.cell(row, c).value)) for c in range(1, ws.max_column + 1)]


def distinct_values(source: Any, sheet: str, header_row: int, col: int, limit: int = 40) -> list[tuple[str, int]]:
    """The different answers in one column below the heading row, with how often each appears."""
    wb = openpyxl.load_workbook(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source, data_only=True)
    ws = wb[sheet]
    counts: dict[str, int] = {}
    for r in range(header_row + 1, ws.max_row + 1):
        value = _text(ws.cell(r, col + 1).value)
        if value:
            counts[value] = counts.get(value, 0) + 1
    return sorted(counts.items(), key=lambda kv: -kv[1])[:limit]


def guess_columns(headers: list[str]) -> dict[str, int]:
    """Best guess of the candidate, activity and completion time columns (-1 when none look right)."""
    normed = [_norm(h) for h in headers]
    cand = next((i for i, h in enumerate(headers) if _is_candidate_question(h)), None)
    if cand is None:
        cand = next((i for i, h in enumerate(normed) if "candidate" in h or h in ("name", "full name")), 0)
    act = next((i for i, h in enumerate(normed) if "activity" in h and i != cand), None)
    if act is None:
        act = next((i for i, h in enumerate(normed) if ("track" in h or "assessment" in h or "round" in h) and i != cand), -1)
    when = next((i for i, h in enumerate(normed) if "completion" in h), None)
    if when is None:
        when = next((i for i, h in enumerate(normed) if "submitted" in h or "end time" in h or "timestamp" in h), -1)
    return {"candidate": cand, "activity": act, "time": when}


def guess_columns_from_data(source: Any, sheet: str, header_row: int, headers: list[str]) -> dict[str, int]:
    """Like guess_columns, but when headings say nothing, look at the answers: the activity column is the
    one whose answers name Interview / Role Play / Presentation, and the time column is full of dates."""
    guess = guess_columns(headers)
    wb = openpyxl.load_workbook(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source, data_only=True)
    ws = wb[sheet]
    recognised = [0] * len(headers)
    dates = [0] * len(headers)
    for row in ws.iter_rows(min_row=header_row + 1, max_row=min(ws.max_row, header_row + 400), values_only=True):
        for i, value in enumerate(row[: len(headers)]):
            if isinstance(value, datetime):
                dates[i] += 1
            elif isinstance(value, str) and activity_of(value):
                recognised[i] += 1
    if guess["activity"] < 0 or recognised[guess["activity"]] == 0:
        best = max(range(len(headers)), key=lambda i: recognised[i], default=0)
        if recognised[best] and best != guess["candidate"]:
            guess["activity"] = best
    if guess["time"] < 0:
        best = max(range(len(headers)), key=lambda i: dates[i], default=0)
        if dates[best]:
            guess["time"] = best
    return guess


TEMPLATE_HEADERS = [
    "Country", "Salutation ", "Candidate Name",
    "1. Growth Mindset, Resilience & Learning Agility", "2. Executive Presence & Communication",
    "3. Collaboration & Teamwork", "4. Business Acumen & Technical Insights",
    "TOTAL - Interview", "Recommendation", "Comments/Notes",
    "1. Builds Trust / Trusted Advisor", "2. Executive Presence & Communication", "3. Coachability",
    "4. Explains Concepts Simply", "TOTAL -  Role Play (weighted to 16)", "Recommendation", "Comments/Notes",
    "1. AI Fluency & Orchestration", "2. Executive Presence & Communication", "3. Coachability",
    "4. Goes Deep (Technical Acumen)", "TOTAL - Presentation", "Recommendation", "Comments/Notes",
    "Total Score", "Overall %", "Hire \nNo Hire\nStandby", "Buddy", "Comments/Notes",
]
_YES_NO = {HIRE: "Yes", NO_HIRE: "No"}


def scores_sheet_from_df(df: pd.DataFrame, template: Any = None) -> bytes:
    """Write parsed candidates into the FY27Q3 ASE scores layout (the 'TEMPLATE' sheet, heading row 9).

    Scores go in the four competency columns of each activity and the totals are Excel formulas, so the file
    reads back into the tracker and can be reviewed or edited in Excel like any scores workbook.
    """
    first_row = 10
    try:
        wb = openpyxl.load_workbook(template) if template else None
    except (OSError, ValueError):
        wb = None
    if wb is not None:
        ws = wb.active
        styles = {c.column: c._style for c in ws[first_row]}
        ws.delete_rows(first_row, max(ws.max_row - first_row + 1, 1))
    else:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "TEMPLATE"
        for c, head in enumerate(TEMPLATE_HEADERS, start=1):
            ws.cell(9, c, head).font = Font(bold=True)
        styles = {}
    blocks = {"Interview": 4, "Role Play": 11, "Presentation": 18}
    for r, row in enumerate(df.to_dict("records"), start=first_row):
        ws.cell(r, 3, row["Candidate"])
        if _text(row.get("Country")):
            ws.cell(r, 1, row["Country"])
        for label, start in blocks.items():
            for n in range(1, 5):
                value = row.get(f"{label} C{n}")
                if value is not None and not pd.isna(value):
                    ws.cell(r, start + n - 1, int(value) if float(value).is_integer() else float(value))
            first, last = get_column_letter(start), get_column_letter(start + 3)
            ws.cell(r, start + 4, f"=SUM({first}{r}:{last}{r})")
            rec = _text(row.get(f"{label} Rec"))
            ws.cell(r, start + 5, _YES_NO.get(rec, rec))
            notes = _text(row.get(f"{label} Notes"))
            standby = _text(row.get(f"{label} Standby"))
            ws.cell(r, start + 6, " | ".join(p for p in (notes, f"Standby: {standby}" if standby else "") if p))
        ws.cell(r, 25, f"=H{r}+O{r}+V{r}")
        ws.cell(r, 26, f"=Y{r}/48")
        for c in range(1, 30):
            if c in styles:
                ws.cell(r, c)._style = styles[c]
        ws.cell(r, 26).number_format = "0.0%"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_MONTH_WORD = r"(?<![a-z])(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)(?![a-z])"
_DATE_PATTERNS = (
    ("ymd", re.compile(r"(?<!\d)(\d{4})[-_/.](\d{1,2})[-_/.](\d{1,2})(?!\d)")),
    ("mname_d", re.compile(_MONTH_WORD + r"\.?[\s_\-]*(\d{1,2})(?:st|nd|rd|th)?(?!\d)(?:[,\s_\-]+(\d{4})(?!\d))?", re.IGNORECASE)),
    ("d_mname", re.compile(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?[\s_\-]*" + _MONTH_WORD + r"(?:[,\s_\-]+(\d{4})(?!\d))?", re.IGNORECASE)),
    ("md", re.compile(r"(?<!\d)(\d{1,2})[-_/.](\d{1,2})(?:[-_/.](\d{2,4}))?(?!\d)")),
)


def _month_number(word: str) -> int:
    return _MONTHS[word.lower()[:3]]


def _resolve_year(month: int, day: int, year: int | None, today: date) -> date | None:
    try:
        if year is not None:
            return date(year + 2000 if year < 100 else year, month, day)
        guess = date(today.year, month, day)
    except ValueError:
        return None
    return guess.replace(year=guess.year - 1) if (guess - today).days > 60 else guess


def parse_date_text(text: str, today: date | None = None) -> date | None:
    """Find the first date in text: 'December 10', 'Dec 10th', '12_10', '12/10', '12-10-2026', '2026-12-10', '10 Dec'."""
    today = today or date.today()
    best: tuple[int, date] | None = None
    for kind, pattern in _DATE_PATTERNS:
        for match in pattern.finditer(text):
            groups = match.groups()
            if kind == "ymd":
                found = _resolve_year(int(groups[1]), int(groups[2]), int(groups[0]), today)
            elif kind == "mname_d":
                found = _resolve_year(_month_number(groups[0]), int(groups[1]), int(groups[2]) if groups[2] else None, today)
            elif kind == "d_mname":
                found = _resolve_year(_month_number(groups[1]), int(groups[0]), int(groups[2]) if groups[2] else None, today)
            else:
                month, day = int(groups[0]), int(groups[1])
                if month > 12 and day <= 12:
                    month, day = day, month
                found = _resolve_year(month, day, int(groups[2]) if groups[2] else None, today)
            if found and (best is None or match.start() < best[0]):
                best = (match.start(), found)
            if found:
                break
    return best[1] if best else None


def batch_date_from_name(filename: str, today: date | None = None) -> date | None:
    """The batch date at the front of a file name, e.g. 'December 10 - ASE...', '12_10 ...', 'anonymized_10_7 - ASE...'.

    Only the part before the first ' - ' is searched, so later numbers such as 'Day(1-18)' are not mistaken for a date.
    """
    stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", filename.strip())
    head = re.split(r"\s+[-\u2013\u2014]\s+", stem, maxsplit=1)[0]
    return parse_date_text(head, today)


def combine_batches(parts: list[dict[str, Any]]) -> ParseResult:
    """Merge candidates from several workbooks, each tagged with its batch date and source file.

    ``parts`` items: {"name": file name, "date": date or None, "result": ParseResult}. A candidate name that
    appears in more than one batch keeps its plain name in the earliest batch; later ones get the batch date added.
    """
    ordered = sorted(parts, key=lambda p: (p["date"] or date.max, p["name"].lower()))
    frames, checks, notes = [], [], []
    seen: dict[str, int] = {}
    competencies: dict[str, list[str]] = {}
    skipped = 0
    layouts = set()
    for part in ordered:
        result: ParseResult = part["result"]
        batch = part["date"].isoformat() if part["date"] else ""
        frame = result.df.copy()
        renamed: dict[str, str] = {}
        names = []
        for name in frame["Candidate"]:
            key = name.casefold()
            seen[key] = seen.get(key, 0) + 1
            if seen[key] > 1:
                new = f"{name} ({batch or part['name']})"
                renamed[name] = new
                name = new
            names.append(name)
        frame["Candidate"] = names
        frame["Batch"] = batch
        frame["Source File"] = part["name"]
        frames.append(frame)
        for item in result.checks:
            item = dict(item)
            item["Candidate"] = renamed.get(item["Candidate"], item["Candidate"])
            item["Batch"] = batch
            item["Source File"] = part["name"]
            checks.append(item)
        for label, names_ in result.competencies.items():
            competencies.setdefault(label, names_)
        notes += [f"{part['name']}: {line}" for line in result.layout_notes]
        skipped += result.skipped_examples
        layouts.add(result.layout)
    columns = PARSED_COLUMNS + ["Batch", "Source File"]
    nonempty = [f for f in frames if not f.empty]
    df = pd.concat(nonempty, ignore_index=True) if nonempty else pd.DataFrame(columns=columns)
    return ParseResult(
        df=df, skipped_examples=skipped, sheet=", ".join(p["name"] for p in ordered), competencies=competencies,
        layout="responses" if "responses" in layouts else "scores", checks=checks, layout_notes=notes,
    )


def suggest(pct: float, complete: bool, hire_th: float, standby_th: float) -> str:
    if not complete:
        return "Incomplete"
    if pct >= hire_th:
        return HIRE
    if pct >= standby_th:
        return STANDBY
    return NO_HIRE


BAND_LABEL = {HIRE: "Hire", STANDBY: "Maybe", NO_HIRE: "No Hire", "Incomplete": "Incomplete"}
FLAG_HIGH, FLAG_REVIEW = "high", "review"
ALERT_COLOR = "#FF9F43"


def score_band(pct: float, complete: bool, hire_th: float, standby_th: float) -> str:
    """Display label for where a score falls: Hire, Maybe, No Hire or Incomplete."""
    return BAND_LABEL[suggest(pct, complete, hire_th, standby_th)]


def detect_anomaly(
    status: str, pct: float, complete: bool, hire_th: float, standby_th: float, noted: bool = False
) -> tuple[str, str]:
    """Compare a manual decision with what the score alone would suggest.

    Returns (level, message); level is '' when nothing looks off.
    """
    if status == UNASSIGNED:
        return "", ""
    suggestion = suggest(pct, complete, hire_th, standby_th)
    level, message = "", ""
    if status == HIRE:
        if suggestion == NO_HIRE:
            level, message = FLAG_HIGH, f"Hired at {pct:.0%}, below the {standby_th:.0%} floor"
        elif suggestion == STANDBY:
            level, message = FLAG_REVIEW, f"Hired at {pct:.0%}, below the {hire_th:.0%} hire line"
    elif status == NO_HIRE:
        if suggestion == HIRE:
            level, message = FLAG_HIGH, f"No Hire despite {pct:.0%}, above the {hire_th:.0%} hire line"
        elif suggestion == STANDBY:
            level, message = FLAG_REVIEW, f"No Hire at {pct:.0%}, which is in the maybe range"
    elif status == STANDBY:
        if suggestion == HIRE:
            level, message = FLAG_REVIEW, f"Standby despite {pct:.0%}, above the {hire_th:.0%} hire line"
        elif suggestion == NO_HIRE:
            level, message = FLAG_REVIEW, f"Standby at {pct:.0%}, below the {standby_th:.0%} floor"
    if not level and status in (HIRE, NO_HIRE) and not complete:
        level, message = FLAG_REVIEW, "Decision made with incomplete scores"
    if level and noted:
        message += " (note added)"
    return level, message


def add_signals(df: pd.DataFrame, hire_th: float, standby_th: float) -> pd.DataFrame:
    """Add Suggested, Score Band, Flag Level and Flag columns to a candidate frame."""
    out = df.copy()
    notes = out["Decision Notes"] if "Decision Notes" in out else pd.Series([""] * len(out), index=out.index)
    out["Suggested"] = [
        suggest(p, c, hire_th, standby_th) for p, c in zip(out["Overall %"], out["Complete"])
    ]
    out["Score Band"] = [BAND_LABEL[x] for x in out["Suggested"]]
    results = [
        detect_anomaly(st_, p, c, hire_th, standby_th, bool(_text(n)))
        for st_, p, c, n in zip(out["Status"], out["Overall %"], out["Complete"], notes)
    ]
    out["Flag Level"] = [r[0] for r in results]
    out["Flag"] = [
        (("HIGH: " if r[0] == FLAG_HIGH else "REVIEW: ") + r[1]) if r[0] else "" for r in results
    ]
    return out


def normalise_emp(value: Any) -> str:
    return _text(value)


def duplicate_numbers(emp_numbers: dict[str, str]) -> dict[str, list[str]]:
    """Map each duplicated employee number (case-insensitive) to its candidates."""
    groups: dict[str, list[str]] = {}
    for candidate, number in emp_numbers.items():
        key = normalise_emp(number).lower()
        if key:
            groups.setdefault(key, []).append(candidate)
    return {k: v for k, v in groups.items() if len(v) > 1}


def _fill(hex_color: str) -> PatternFill:
    return PatternFill("solid", start_color=hex_color, end_color=hex_color)


_THIN = Side(style="thin", color="D5DAE1")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)


def _header(ws, row: int, labels: list[str]) -> None:
    for c, label in enumerate(labels, start=1):
        cell = ws.cell(row, c, label)
        cell.fill = _fill(NAVY)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = Border(bottom=Side(style="thick", color=CISCO_BLUE))
    ws.row_dimensions[row].height = 30


def _style_status_cell(cell, status: str, bold: bool = False) -> None:
    fill, font = XL_COLORS[status]
    cell.fill = _fill(fill)
    cell.font = Font(color=font, bold=bold)
    cell.border = _BORDER


def _autowidth(ws, minimum: int = 10, maximum: int = 48) -> None:
    for column in ws.columns:
        letter = get_column_letter(column[0].column)
        longest = max((len(str(c.value)) for c in column if c.value is not None), default=0)
        ws.column_dimensions[letter].width = max(minimum, min(maximum, longest + 3))


def _as_date_text(value: Any) -> str:
    if isinstance(value, (date, datetime)):
        return value.strftime("%Y-%m-%d")
    return _text(value)


def build_workbook(
    candidates: pd.DataFrame,
    audit: list[dict[str, Any]],
    hire_th: float,
    standby_th: float,
) -> bytes:
    """Create the colour-coded tracker workbook and return it as bytes.

    ``candidates`` needs the parsed score columns plus Status, Employee #,
    Re-evaluate On and Decision Notes.
    """
    candidates = add_signals(candidates, hire_th, standby_th)
    wb = openpyxl.Workbook()

    ws = wb.active
    ws.title = "All Candidates"
    cols = [
        "Candidate", "Country", "Interview", "Role Play", "Presentation", "Total /48",
        "Overall %", "Status", "Score Band", "Flag", "Employee #", "Re-evaluate On", "Buddy", "Notes",
        "Interview Notes", "Role Play Notes", "Presentation Notes",
        "Interview Recommendation", "Role Play Recommendation", "Presentation Recommendation",
        "Interview Standby Notes", "Role Play Standby Notes", "Presentation Standby Notes", "Entry Check",
        "Batch",
    ]
    _header(ws, 1, cols)
    for r, row in enumerate(candidates.to_dict("records"), start=2):
        status = row["Status"]
        notes = " | ".join(n for n in (_text(row["Decision Notes"]), _text(row["Source Notes"])) if n)
        values = [
            row["Candidate"], row["Country"], row["Interview"], row["Role Play"],
            row["Presentation"], row["Total"], row["Overall %"],
            status, row["Score Band"], row["Flag"], _text(row["Employee #"]), _as_date_text(row["Re-evaluate On"]),
            row["Buddy"], notes,
            row["Interview Notes"], row["Role Play Notes"], row["Presentation Notes"],
            row["Interview Rec"], row["Role Play Rec"], row["Presentation Rec"],
            row["Interview Standby"], row["Role Play Standby"], row["Presentation Standby"], row["Entry Check"],
            row.get("Batch", ""),
        ]
        for c, value in enumerate(values, start=1):
            cell = ws.cell(r, c, None if (isinstance(value, float) and pd.isna(value)) else value)
            _style_status_cell(cell, status, bold=(c in (1, 8)))
            if c == 7:
                cell.number_format = "0.0%"
            elif c in (3, 4, 5, 6):
                cell.number_format = "0.0"
            if c in (3, 4, 5, 6, 7, 8, 9):
                cell.alignment = Alignment(horizontal="center")
            if c >= 14:
                cell.alignment = Alignment(wrap_text=True, vertical="top")
            if c == 10 and value:
                cell.font = Font(bold=True, color="C55A11" if row["Flag Level"] == FLAG_REVIEW else "C00000")
                cell.border = Border(
                    left=Side(style="medium", color="FF9F43"), right=Side(style="medium", color="FF9F43"),
                    top=Side(style="medium", color="FF9F43"), bottom=Side(style="medium", color="FF9F43"),
                )
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{max(ws.max_row, 2)}"
    _autowidth(ws)
    for c, header in enumerate(cols, start=1):
        if header.endswith("Notes") or header == "Entry Check":
            ws.column_dimensions[get_column_letter(c)].width = 48
        elif header.endswith("Recommendation"):
            ws.column_dimensions[get_column_letter(c)].width = 22

    board = wb.create_sheet("By Status")
    names = {s: candidates[candidates["Status"] == s] for s in ALL_STATUSES}
    order = [HIRE, STANDBY, NO_HIRE, UNASSIGNED]
    for c, status in enumerate(order, start=1):
        head = board.cell(1, c, f"{status} ({len(names[status])})")
        fill, font = XL_COLORS[status]
        head.fill = _fill(fill)
        head.font = Font(bold=True, color=font, size=12)
        head.alignment = Alignment(horizontal="center", vertical="center")
        head.border = Border(bottom=Side(style="thick", color=CISCO_BLUE))
        for r, row in enumerate(names[status].to_dict("records"), start=2):
            label = f"{row['Candidate']}  ({row['Overall %']:.0%})"
            if _text(row["Employee #"]) and status == HIRE:
                label += f"  #{_text(row['Employee #'])}"
            cell = board.cell(r, c, label)
            _style_status_cell(cell, status)
        board.column_dimensions[get_column_letter(c)].width = 38
    board.row_dimensions[1].height = 28

    flagged = candidates[candidates["Flag"] != ""].sort_values(
        ["Flag Level", "Overall %"], ascending=[True, False]
    )
    review = wb.create_sheet("Needs Review")
    _header(review, 1, ["Level", "Candidate", "Status", "Overall %", "Score Band", "Issue", "Notes"])
    for r, row in enumerate(flagged.to_dict("records"), start=2):
        values = [
            "High" if row["Flag Level"] == FLAG_HIGH else "Review", row["Candidate"], row["Status"],
            row["Overall %"], row["Score Band"], row["Flag"].split(": ", 1)[-1], _text(row["Decision Notes"]),
        ]
        for c, value in enumerate(values, start=1):
            cell = review.cell(r, c, value)
            _style_status_cell(cell, row["Status"], bold=(c in (1, 2)))
            if c == 4:
                cell.number_format = "0.0%"
    if flagged.empty:
        review.cell(2, 1, "No mismatches between decisions and scores.")
    review.freeze_panes = "A2"
    _autowidth(review)

    emp = wb.create_sheet("Employee Numbers")
    _header(emp, 1, ["Candidate", "Status", "Employee #", "Flag"])
    holders = candidates[
        (candidates["Status"] == HIRE) | (candidates["Employee #"].astype(str).str.strip() != "")
    ].copy()
    holders["_order"] = (holders["Status"] != HIRE).astype(int)
    holders = holders.sort_values(["_order", "Candidate"])
    dupes = duplicate_numbers(dict(zip(candidates["Candidate"], candidates["Employee #"])))
    dupe_keys = set(dupes)
    for r, row in enumerate(holders.to_dict("records"), start=2):
        number = _text(row["Employee #"])
        flag = ""
        if number.lower() in dupe_keys:
            flag = "DUPLICATE"
        elif row["Status"] == HIRE and not number:
            flag = "MISSING"
        elif row["Status"] != HIRE:
            flag = "Kept from earlier Hire"
        for c, value in enumerate([row["Candidate"], row["Status"], number, flag], start=1):
            cell = emp.cell(r, c, value)
            _style_status_cell(cell, row["Status"], bold=(c == 1))
        if flag in ("DUPLICATE", "MISSING"):
            emp.cell(r, 4).font = Font(bold=True, color="C00000")
    emp.freeze_panes = "A2"
    _autowidth(emp)

    log = wb.create_sheet("Audit Log")
    _header(log, 1, ["When", "Reviewer", "Candidate", "Change", "From", "To"])
    for r, entry in enumerate(reversed(audit), start=2):
        for c, key in enumerate(["when", "by", "candidate", "field", "old", "new"], start=1):
            cell = log.cell(r, c, _text(entry.get(key, "")))
            cell.border = _BORDER
    log.freeze_panes = "A2"
    _autowidth(log)

    summary = wb.create_sheet("Summary")
    _header(summary, 1, ["Status", "Candidates", "Avg Overall %", "Top Score %"])
    for r, status in enumerate(ALL_STATUSES, start=2):
        subset = candidates[candidates["Status"] == status]
        values = [
            status,
            len(subset),
            float(subset["Overall %"].mean()) if len(subset) else None,
            float(subset["Overall %"].max()) if len(subset) else None,
        ]
        for c, value in enumerate(values, start=1):
            cell = summary.cell(r, c, value)
            _style_status_cell(cell, status, bold=(c == 1))
            if c in (3, 4):
                cell.number_format = "0.0%"
    summary.cell(7, 1, "Total candidates").font = Font(bold=True)
    summary.cell(7, 2, len(candidates)).font = Font(bold=True)
    summary.cell(9, 1, "Suggestion thresholds").font = Font(bold=True, color=CISCO_BLUE)
    summary.cell(10, 1, "Hire at or above")
    summary.cell(10, 2, hire_th).number_format = "0%"
    summary.cell(11, 1, "Standby at or above")
    summary.cell(11, 2, standby_th).number_format = "0%"
    summary.cell(12, 1, "Generated")
    summary.cell(12, 2, datetime.now().strftime("%Y-%m-%d %H:%M"))
    _autowidth(summary)

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
