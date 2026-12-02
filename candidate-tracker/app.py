"""ASE Candidate Tracker: a local Streamlit UI for the FY27Q3 AMER ASE scores workbook.

Run with:  streamlit run app.py
"""

from __future__ import annotations

import hashlib
import html
import io
import json
import os
import zipfile
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import history
from tracker_core import (
    ALL_STATUSES,
    CISCO_BLUE,
    DEFAULT_HIRE_THRESHOLD,
    DEFAULT_STANDBY_THRESHOLD,
    HIRE,
    NO_HIRE,
    ALERT_COLOR,
    FLAG_HIGH,
    SECTIONS,
    STANDBY,
    UI_COLORS,
    UNASSIGNED,
    add_signals,
    build_workbook,
    activity_of,
    distinct_values,
    duplicate_numbers,
    guess_columns_from_data,
    parse_workbook,
    row_headers,
    scores_sheet_from_df,
    sheet_overview,
)

APP_DIR = Path(__file__).resolve().parent
DEFAULT_DATA_DIR = Path.home() / "Library" / "CloudStorage" / "OneDrive-Cisco" / "CSAP LEarning"
STORE_ENV = os.environ.get("TRACKER_STORE_DIR", "").strip()
PERSIST_WORKBOOK = bool(STORE_ENV)
STORE_DIR = Path(STORE_ENV) if STORE_ENV else APP_DIR
STORE_DIR.mkdir(parents=True, exist_ok=True)
STATE_FILE = STORE_DIR / "tracker_state.json"
SAVED_WORKBOOK = STORE_DIR / "saved_workbook.xlsx"
MAPPINGS_FILE = STORE_DIR / "column_mappings.json"
SCORES_TEMPLATE = APP_DIR / "samples" / "FY27Q3_AMER_ASE_Scores_template.xlsx"
SECTION_LABELS = list(SECTIONS.values())

st.set_page_config(page_title="ASE Candidate Tracker", layout="wide", page_icon=":bar_chart:")

CSS = f"""
<style>
  #MainMenu, footer {{ visibility: hidden; }}
  .block-container {{ padding-top: 3.2rem; max-width: 1500px; }}
  .hero {{
    background: linear-gradient(120deg, #0E2238 0%, #0A1220 55%, #0B2F47 100%);
    border: 1px solid #16324C; border-radius: 16px; padding: 22px 28px; margin-bottom: 18px;
    position: relative; overflow: hidden;
  }}
  .hero::after {{
    content: ""; position: absolute; right: -60px; top: -60px; width: 220px; height: 220px;
    border-radius: 50%; background: radial-gradient(circle, {CISCO_BLUE}55, transparent 70%);
  }}
  .hero h1 {{ margin: 0; font-size: 1.9rem; letter-spacing: .2px; }}
  .hero h1 span {{ color: {CISCO_BLUE}; }}
  .hero p {{ margin: 4px 0 0 0; color: #9FB3C8; font-size: .95rem; }}
  .kpi {{
    background: #111C2E; border: 1px solid #1C2B42; border-radius: 14px; padding: 14px 18px;
    border-left: 5px solid var(--c); height: 100%;
  }}
  .kpi .n {{ font-size: 2rem; font-weight: 700; line-height: 1.1; color: var(--c); }}
  .kpi .l {{ color: #9FB3C8; font-size: .8rem; text-transform: uppercase; letter-spacing: 1px; }}
  .colhead {{
    border-radius: 12px; padding: 10px 14px; margin-bottom: 8px; font-weight: 700;
    display: flex; justify-content: space-between; align-items: center;
    background: color-mix(in srgb, var(--c) 18%, #0A1220); color: var(--c);
    border: 1px solid color-mix(in srgb, var(--c) 45%, #0A1220);
  }}
  .colhead .count {{ background: var(--c); color: #0A1220; border-radius: 999px; padding: 1px 10px; font-size: .85rem; }}
  .card-name {{ font-weight: 650; font-size: 1rem; }}
  .card-meta {{ color: #9FB3C8; font-size: .78rem; margin-top: 2px; }}
  .bar {{ height: 6px; border-radius: 6px; background: #1C2B42; margin: 8px 0 2px 0; overflow: hidden; }}
  .bar > div {{ height: 100%; background: var(--c); }}
  .pill {{
    display: inline-block; padding: 1px 9px; border-radius: 999px; font-size: .72rem; font-weight: 600;
    background: color-mix(in srgb, var(--c) 20%, #0A1220); color: var(--c);
    border: 1px solid color-mix(in srgb, var(--c) 50%, #0A1220); margin-right: 4px;
  }}
  div[data-testid="stTabs"] button[role="tab"] {{ font-size: 1.02rem; padding: 10px 18px; }}
  div[data-testid="stVerticalBlockBorderWrapper"] {{ border-radius: 12px; }}
  [class*="st-key-card_"][class*="_flagged_"] {{ box-shadow: 0 0 0 2px {ALERT_COLOR}; }}
  [class*="st-key-card_hire_"] {{ background: {UI_COLORS[HIRE]}26; border-color: {UI_COLORS[HIRE]}80 !important; }}
  [class*="st-key-card_standby_"] {{ background: {UI_COLORS[STANDBY]}26; border-color: {UI_COLORS[STANDBY]}80 !important; }}
  [class*="st-key-card_nohire_"] {{ background: {UI_COLORS[NO_HIRE]}26; border-color: {UI_COLORS[NO_HIRE]}80 !important; }}
  .stButton > button, .stDownloadButton > button {{ border-radius: 10px; }}
  div[data-testid="stVerticalBlockBorderWrapper"] .stButton > button {{
    padding: .15rem .1rem; font-size: .74rem; min-height: 2rem; white-space: nowrap;
  }}
</style>
"""
st.markdown(CSS, unsafe_allow_html=True)


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def to_iso(value: Any) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)) or value is pd.NaT:
        return ""
    if isinstance(value, (date, datetime, pd.Timestamp)):
        return value.strftime("%Y-%m-%d")
    return str(value).strip()


def clean_text(value: Any) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return str(value).strip()


# ---------------------------------------------------------------- state ---

def load_state_file() -> dict[str, Any]:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def state_payload() -> dict[str, Any]:
    return {
        "decisions": st.session_state.decisions,
        "audit": st.session_state.audit,
        "reviewer": st.session_state.get("reviewer", ""),
        "data_dir": st.session_state.get("data_dir", ""),
        "hire_th": st.session_state.get("hire_th", DEFAULT_HIRE_THRESHOLD),
        "standby_th": st.session_state.get("standby_th", DEFAULT_STANDBY_THRESHOLD),
        "workbook": st.session_state.get("saved_info"),
    }


IDENTITY_HEADERS = [
    "x-forwarded-email",
    "x-forwarded-user",
    "x-forwarded-preferred-username",
    "x-auth-request-email",
    "x-auth-request-user",
    "x-auth-request-preferred-username",
    "x-remote-user",
    "remote-user",
    "x-user",
    "x-email",
    "x-ms-client-principal-name",
    "oidc_claim_email",
]


def request_headers() -> dict[str, str]:
    try:
        return {k.lower(): v for k, v in st.context.headers.items()}
    except Exception:  # headers are unavailable outside a browser session
        return {}


def identity_header_in_use() -> str:
    headers = request_headers()
    custom = os.environ.get("TRACKER_USER_HEADER", "").strip().lower()
    for name in ([custom] if custom else []) + IDENTITY_HEADERS:
        if headers.get(name, "").strip():
            return name
    return ""


def current_user() -> str:
    name = identity_header_in_use()
    return request_headers().get(name, "").strip() if name else ""


def persist(reason: str = "") -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state_payload(), indent=2))
    os.replace(tmp, STATE_FILE)
    if PERSIST_WORKBOOK:
        info = st.session_state.get("saved_info")
        try:
            raw = SAVED_WORKBOOK.read_bytes() if info and SAVED_WORKBOOK.exists() else None
            history.write_snapshot(
                STORE_DIR, state_payload(), info, raw,
                by=current_user() or st.session_state.get("reviewer", ""), reason=reason,
            )
        except OSError:
            pass


ARCHIVE_FORMAT = "ase-tracker-archive/1"


def autosave_tracked_copy(workbook_bytes: bytes, output_path: Path, include_examples: bool) -> None:
    """Keep an up-to-date colour-coded copy next to the state so no re-upload or manual save is needed."""
    signature = hashlib.sha1(
        json.dumps(
            [
                st.session_state.decisions,
                st.session_state.hire_th,
                st.session_state.standby_th,
                (st.session_state.get("saved_info") or {}).get("sha1"),
                include_examples,
                output_path.name,
            ],
            sort_keys=True,
            default=str,
        ).encode()
    ).hexdigest()
    marker = STORE_DIR / ".tracked_copy_signature"
    try:
        current = marker.read_text().strip() if marker.exists() else ""
        if current != signature or not output_path.exists():
            tmp = output_path.with_suffix(".tmp")
            tmp.write_bytes(workbook_bytes)
            os.replace(tmp, output_path)
            marker.write_text(signature)
            st.session_state.autosaved = f"updated {now_text()}"
        elif not st.session_state.get("autosaved"):
            st.session_state.autosaved = f"saved {datetime.fromtimestamp(output_path.stat().st_mtime):%Y-%m-%d %H:%M:%S}"
    except OSError:
        pass


def build_archive(tracked_xlsx: bytes, tracked_name: str, source_raw: bytes, source_name: str) -> bytes:
    """Bundle the colour-coded report, the tracker state and the source workbook into one zip."""
    state = state_payload()
    state.pop("data_dir", None)
    state.pop("workbook", None)
    manifest = {
        "format": ARCHIVE_FORMAT,
        "created": now_text(),
        "source_workbook": source_name,
        "source_sha1": hashlib.sha1(source_raw).hexdigest(),
        "tracked_report": tracked_name,
        "candidates_with_decisions": len(state["decisions"]),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, indent=2))
        archive.writestr("tracker_state.json", json.dumps(state, indent=2))
        archive.writestr(f"source/{source_name}", source_raw)
        archive.writestr(tracked_name, tracked_xlsx)
    return buffer.getvalue()


def read_archive(data: bytes) -> dict[str, Any]:
    """Return state, source workbook bytes/name and manifest from an archive, or raise ValueError."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            if "manifest.json" not in names or "tracker_state.json" not in names:
                raise ValueError("This zip is not a tracker archive (manifest.json or tracker_state.json is missing).")
            manifest = json.loads(archive.read("manifest.json"))
            if manifest.get("format") != ARCHIVE_FORMAT:
                raise ValueError("This archive was made by an incompatible version of the tracker.")
            state = json.loads(archive.read("tracker_state.json"))
            source_name = manifest["source_workbook"]
            source_entry = f"source/{source_name}"
            if source_entry not in names:
                raise ValueError("The archive does not contain its source workbook.")
            return {"manifest": manifest, "state": state, "source": archive.read(source_entry), "source_name": source_name}
    except (zipfile.BadZipFile, json.JSONDecodeError, KeyError) as exc:
        raise ValueError(f"Could not read that archive: {exc}") from exc


def restore_archive(archive: dict[str, Any], zip_sha: str) -> None:
    """Runs as a button callback so the sidebar widget keys can still be assigned."""
    state = archive["state"]
    st.session_state.decisions = state.get("decisions", {})
    st.session_state.audit = state.get("audit", [])
    st.session_state.reviewer = state.get("reviewer", st.session_state.get("reviewer", ""))
    st.session_state.hire_th = state.get("hire_th", DEFAULT_HIRE_THRESHOLD)
    st.session_state.standby_th = state.get("standby_th", DEFAULT_STANDBY_THRESHOLD)
    st.session_state.loaded = {"name": archive["source_name"], "bytes": archive["source"], "origin": "archive"}
    st.session_state.digest = None
    st.session_state.rev += 1
    st.session_state.restored_sha = zip_sha
    st.session_state.saved_msg = f"Restored the archive made {archive['manifest']['created']}."
    if PERSIST_WORKBOOK:
        save_workbook(archive["source"], archive["source_name"])
    else:
        persist()


def init_state() -> None:
    if "decisions" in st.session_state:
        return
    saved = load_state_file()
    st.session_state.decisions = saved.get("decisions", {})
    st.session_state.audit = saved.get("audit", [])
    st.session_state.reviewer = current_user() or saved.get("reviewer", "")
    if PERSIST_WORKBOOK:
        try:
            forwarded = request_headers().get("x-forwarded-for", "")
            history.log_access(STORE_DIR, current_user(), forwarded.split(",")[0].strip())
        except OSError:
            pass
    st.session_state.data_dir = (
        os.environ.get("TRACKER_DATA_DIR") or saved.get("data_dir") or str(DEFAULT_DATA_DIR)
    )
    st.session_state.loaded = None
    st.session_state.saved_info = None
    if PERSIST_WORKBOOK and saved.get("workbook") and SAVED_WORKBOOK.exists():
        info = saved["workbook"]
        try:
            st.session_state.loaded = {"name": info["name"], "bytes": SAVED_WORKBOOK.read_bytes(), "origin": "saved"}
            st.session_state.saved_info = info
        except (OSError, KeyError):
            st.session_state.loaded = None
    st.session_state.hire_th = saved.get("hire_th", DEFAULT_HIRE_THRESHOLD)
    st.session_state.standby_th = saved.get("standby_th", DEFAULT_STANDBY_THRESHOLD)
    st.session_state.rev = 0
    st.session_state.search = ""


def load_mappings() -> dict[str, Any]:
    try:
        return json.loads(MAPPINGS_FILE.read_text())
    except (OSError, ValueError):
        return {}


def mapping_for(raw: bytes) -> dict[str, Any] | None:
    return load_mappings().get(hashlib.sha1(raw).hexdigest())


def store_mapping(raw: bytes, mapping: dict[str, Any] | None) -> None:
    mappings = load_mappings()
    key = hashlib.sha1(raw).hexdigest()
    if mapping:
        mappings[key] = mapping
    else:
        mappings.pop(key, None)
    MAPPINGS_FILE.write_text(json.dumps(mappings, indent=2))


@st.cache_data(show_spinner=False)
def is_readable(raw: bytes, mapping_json: str = "") -> bool:
    try:
        return not parse_workbook(raw, mapping=json.loads(mapping_json) if mapping_json else None).df.empty
    except Exception:
        return False


@st.cache_data(show_spinner=False)
def cached_overview(raw: bytes) -> list[dict[str, Any]]:
    return sheet_overview(raw)


@st.cache_data(show_spinner=False)
def cached_headers(raw: bytes, sheet: str, row: int) -> list[str]:
    return row_headers(raw, sheet, row)


@st.cache_data(show_spinner=False)
def cached_values(raw: bytes, sheet: str, row: int, col: int) -> list[tuple[str, int]]:
    return distinct_values(raw, sheet, row, col)


def column_mapper(raw: bytes) -> None:
    """Let the user point at the candidate, activity and completion time columns when detection fails."""
    st.markdown("#### Choose the columns yourself")
    st.caption(
        "Use this for an assessor form export whose headings were not recognised. Pick the sheet, the heading row, "
        "and the columns that hold the candidate, the activity and when the entry was completed. "
        "Scores are picked up from the numeric answers in each entry, in any order."
    )
    try:
        overview = cached_overview(raw)
    except Exception as exc:
        st.error(f"The file could not be opened as an Excel workbook: {exc}")
        return
    sheet = st.selectbox("Sheet", [o["title"] for o in overview], key="map_sheet")
    guess_row = next(o["header_row"] for o in overview if o["title"] == sheet)
    header_row = int(st.number_input("Heading row", min_value=1, value=guess_row, step=1, key=f"map_row_{sheet}"))
    headers = cached_headers(raw, sheet, header_row)
    if not any(headers):
        st.warning("That row is empty. Try a different heading row.")
        return
    guess = guess_columns_from_data(raw, sheet, header_row, headers)
    letters = [openpyxl_letter(i) for i in range(len(headers))]
    label = lambda i: "(none)" if i < 0 else f"{letters[i]}: {headers[i][:70] or '(blank)'}"
    base_key = f"map_{sheet}_{header_row}"
    cand = st.selectbox("Candidate column", list(range(len(headers))), index=max(guess["candidate"], 0), format_func=label, key=f"{base_key}_cand")
    act_options = list(range(len(headers)))
    act = st.selectbox(
        "Activity column (Interview, Role Play or Presentation)", act_options,
        index=max(guess["activity"], 0), format_func=label, key=f"{base_key}_act",
    )
    time_options = [-1] + list(range(len(headers)))
    when = st.selectbox(
        "Completion time column (used to pick the latest entry)", time_options,
        index=time_options.index(guess["time"]) if guess["time"] in time_options else 0, format_func=label, key=f"{base_key}_time",
    )
    values = cached_values(raw, sheet, header_row, act)
    choices = ["Ignore"] + SECTION_LABELS
    value_map: dict[str, str | None] = {}
    st.markdown("**What each activity answer means**")
    for value, count in values:
        auto = activity_of(value)
        picked = st.selectbox(
            f"'{value}' ({count} entries)", choices, index=choices.index(auto) if auto else 0, key=f"{base_key}_{act}_{value}",
        )
        value_map[value] = None if picked == "Ignore" else picked
    if st.button("Read the workbook with these columns", type="primary"):
        store_mapping(
            raw,
            {"sheet": sheet, "header_row": header_row, "candidate": cand, "activity": act, "time": when, "values": value_map},
        )
        st.session_state.digest = None
        st.rerun()


def openpyxl_letter(index: int) -> str:
    from openpyxl.utils import get_column_letter

    return get_column_letter(index + 1)


def forget_saved_workbook() -> None:
    SAVED_WORKBOOK.unlink(missing_ok=True)
    st.session_state.saved_info = None
    st.session_state.loaded = None
    st.session_state.digest = None
    persist()


def save_workbook(raw: bytes, name: str, persist_now: bool = True) -> None:
    tmp = SAVED_WORKBOOK.with_suffix(".tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, SAVED_WORKBOOK)
    st.session_state.saved_info = {
        "name": name,
        "sha1": hashlib.sha1(raw).hexdigest(),
        "saved_at": now_text(),
    }
    if persist_now:
        persist()


def restore_version(snapshot_id: str) -> None:
    """Button callback: put decisions, score bands and workbook back to an earlier version."""
    snap = history.load_snapshot(STORE_DIR, snapshot_id)
    if not snap:
        st.session_state.history_msg = "That version could not be read."
        return
    state = snap["state"]
    st.session_state.decisions = state.get("decisions", {})
    st.session_state.hire_th = state.get("hire_th", DEFAULT_HIRE_THRESHOLD)
    st.session_state.standby_th = state.get("standby_th", DEFAULT_STANDBY_THRESHOLD)
    wb = snap.get("workbook")
    current = st.session_state.get("saved_info") or {}
    if wb and wb.get("sha1") != current.get("sha1"):
        data = history.workbook_for(STORE_DIR, wb["sha1"])
        if data:
            save_workbook(data, wb["name"], persist_now=False)
            st.session_state.loaded = {"name": wb["name"], "bytes": data, "origin": "saved"}
            st.session_state.digest = None
    st.session_state.audit.append(
        {
            "when": now_text(),
            "by": current_user() or st.session_state.get("reviewer") or "-",
            "candidate": "(all)",
            "field": "Restored version",
            "old": "-",
            "new": snap["when"],
        }
    )
    st.session_state.rev += 1
    persist(reason=f"Restored the version from {snap['when']}")
    st.session_state.history_msg = f"Restored the version from {snap['when']}."


def decision(name: str) -> dict[str, str]:
    return st.session_state.decisions.get(name, {})


def source_status(name: str) -> str:
    return st.session_state.source_status.get(name, UNASSIGNED)


def current_status(name: str) -> str:
    return decision(name).get("status", source_status(name))


def set_field(name: str, field: str, value: str, label: str, commit: bool = True) -> bool:
    """Update one decision field, write an audit entry and report whether it changed."""
    record = st.session_state.decisions.setdefault(name, {})
    default = source_status(name) if field == "status" else ""
    old = record.get(field, default)
    if old == value:
        return False
    record[field] = value
    st.session_state.audit.append(
        {
            "when": now_text(),
            "by": current_user() or st.session_state.reviewer or "-",
            "candidate": name,
            "field": label,
            "old": old or "-",
            "new": value or "-",
        }
    )
    st.session_state.rev += 1
    if commit:
        persist()
    return True


def merged_frame(base: pd.DataFrame) -> pd.DataFrame:
    df = base.copy()
    df["Status"] = [current_status(n) for n in df["Candidate"]]
    df["Employee #"] = [decision(n).get("emp_no", "") for n in df["Candidate"]]
    df["Re-evaluate On"] = [
        date.fromisoformat(d) if (d := decision(n).get("reeval", "")) else None
        for n in df["Candidate"]
    ]
    df["Decision Notes"] = [decision(n).get("notes", "") for n in df["Candidate"]]
    return add_signals(df, st.session_state.hire_th, st.session_state.standby_th)


# -------------------------------------------------------------- widgets ---

def kpi(label: str, value: int, color: str) -> str:
    return f'<div class="kpi" style="--c:{color}"><div class="n">{value}</div><div class="l">{label}</div></div>'


TINT_ALPHA = {HIRE: "40", STANDBY: "40", NO_HIRE: "40", UNASSIGNED: "12"}


SECTION_HUES = {"Interview": "#4DA3FF", "Role Play": "#A78BFA", "Presentation": "#22D3EE"}
SECTION_HUE_ALPHA = "2E"
SECTION_BLEND_ALPHA = "66"


def blend(hue: str, status_color: str) -> str:
    """Average two #RRGGBB colours so a cell shows both its activity and the candidate's status."""
    mixed = [(int(hue[i : i + 2], 16) + int(status_color[i : i + 2], 16)) // 2 for i in (1, 3, 5)]
    return "#" + "".join(f"{v:02X}" for v in mixed)


def row_style(row: pd.Series, hues: dict[str, str] | None = None) -> list[str]:
    """White text throughout. The row is tinted by status; activity cells use a blend of their activity hue and the status."""
    hues = hues or {}
    status = row["Status"]
    color = UI_COLORS[status]
    base = f"background-color: {color}{TINT_ALPHA[status]}; color: #FFFFFF;"
    status_cell = base + " font-weight: 700;"
    flag_cell = base
    if row.get("Flag"):
        flag_cell = f"background-color: {ALERT_COLOR}33; color: #FFFFFF; font-weight: 700;"
    styles = []
    for col in row.index:
        if col in hues:
            if status == UNASSIGNED:
                styles.append(f"background-color: {hues[col]}{SECTION_HUE_ALPHA}; color: #FFFFFF;")
            else:
                styles.append(f"background-color: {blend(hues[col], color)}{SECTION_BLEND_ALPHA}; color: #FFFFFF;")
        elif col == "Status":
            styles.append(status_cell)
        elif col == "Flag":
            styles.append(flag_cell)
        else:
            styles.append(base)
    return styles


def apply_filters(df: pd.DataFrame) -> pd.DataFrame:
    out = df
    query = st.session_state.search.strip().lower()
    if query:
        out = out[
            out["Candidate"].str.lower().str.contains(query, regex=False)
            | out["Country"].str.lower().str.contains(query, regex=False)
            | out["Employee #"].str.lower().str.contains(query, regex=False)
        ]
    return out


def tab_all(df: pd.DataFrame) -> None:
    st.caption(
        "Rows are coloured by status: green is Hire, yellow is Standby, red is No Hire. "
        "'Score says' shows what the percentage alone suggests, and 'Needs review' calls out decisions that disagree with it. "
        "Change a status or re-evaluation date straight in the table. Each interview score is followed by its comment. "
        "Each activity cell blends its own shade (blue Interview, violet Role Play, teal Presentation) with the "
        "candidate's status (green Hire, yellow Standby, red No Hire), so you can see both at a glance."
    )
    c1, c2, c3, c4 = st.columns([3, 1, 1, 1.4])
    with c1:
        picked = st.multiselect("Show statuses", ALL_STATUSES, default=ALL_STATUSES, key="all_filter")
    with c2:
        sort = st.selectbox("Sort by", ["Score (high to low)", "Name (A-Z)", "Status"], key="all_sort")
    with c3:
        st.write("")
        flagged_only = st.toggle("Needs review only", key="flagged_only")
    forms = st.session_state.get("layout") == "responses"
    with c4:
        st.write("")
        show_items = False
        if not forms:
            show_items = st.toggle("Show individual scores", key="show_items", help="Add the four scores behind each section total.")
    d1, d2 = st.columns([3, 1.4])
    with d1:
        activities = st.multiselect(
            "Show activities", SECTION_LABELS, default=SECTION_LABELS, key="all_activities",
            help="Pick which interview activities appear as columns. Remove one to focus on the others.",
        )
    with d2:
        st.write("")
        show_comments = st.toggle("Show comments", value=True, key="show_comments")
    view = apply_filters(df)
    view = view[view["Status"].isin(picked)]
    if flagged_only:
        view = view[view["Flag"] != ""]
    if sort.startswith("Score"):
        view = view.sort_values("Overall %", ascending=False)
    elif sort.startswith("Name"):
        view = view.sort_values("Candidate")
    else:
        view = view.sort_values(
            "Status", key=lambda s: s.map({x: i for i, x in enumerate([HIRE, STANDBY, NO_HIRE, UNASSIGNED])})
        )
    competencies = st.session_state.get("competencies", {})
    columns = ["Candidate"] + (["Country"] if view["Country"].astype(str).str.strip().ne("").any() else [])
    hues: dict[str, str] = {}
    item_labels: dict[str, tuple[str, str]] = {}
    for label in activities:
        items = [f"{label} C{n}" for n in range(1, 5)] if show_items else []
        group = items + [label]
        if forms:
            group.append(f"{label} Rec")
        if show_comments:
            group.append(f"{label} Notes")
            if forms:
                group.append(f"{label} Standby")
        columns += group
        for col in group:
            hues[col] = SECTION_HUES[label]
        names = competencies.get(label, [])
        for n, col in enumerate(items):
            item_labels[col] = (names[n] if n < len(names) else f"Competency {n + 1}", label)
    columns += ["Total", "Overall %", "Score Band", "Status", "Flag", "Re-evaluate On"]
    if forms:
        columns.append("Entry Check")
    view = view[columns].reset_index(drop=True)
    if view.empty:
        st.info("No candidates match the current filters.")
        return

    styled = view.style.apply(lambda r: row_style(r, hues), axis=1)
    config: dict[str, Any] = {
        "Candidate": st.column_config.TextColumn("Candidate", pinned=True),
        "Total": st.column_config.NumberColumn("Total /48", format="%.1f"),
        "Overall %": st.column_config.ProgressColumn("Overall", min_value=0.0, max_value=1.0, format="percent"),
        "Score Band": st.column_config.TextColumn("Score says", help="Where the score falls: Hire, Maybe or No Hire"),
        "Status": st.column_config.SelectboxColumn("Status", options=ALL_STATUSES, required=True),
        "Flag": st.column_config.TextColumn("Needs review", width="large", help="Status and score disagree"),
        "Re-evaluate On": st.column_config.DateColumn("Re-evaluate on", format="YYYY-MM-DD"),
    }
    for label in activities:
        config[label] = st.column_config.NumberColumn(f"{label} /16", format="%.1f", help=f"{label} section total")
        config[f"{label} Notes"] = st.column_config.TextColumn(
            f"{label} comments", width="large", help="Shows the first line. Full text is under 'Read the comments' below the table."
        )
        config[f"{label} Rec"] = st.column_config.TextColumn(
            f"{label} recommendation", help="The assessor's hiring recommendation (team fit) for this activity"
        )
        config[f"{label} Standby"] = st.column_config.TextColumn(
            f"{label} standby comments", width="medium", help="Comments the assessor gave when recommending Standby"
        )
    config["Entry Check"] = st.column_config.TextColumn(
        "Entry check", width="medium", help="Missing activity entries, or repeated entries where the latest was used"
    )
    for col, (name, label) in item_labels.items():
        config[col] = st.column_config.NumberColumn(name, format="%.1f", width="medium", help=f"{label}: score for this item (max 4)")
    edited = st.data_editor(
        styled,
        hide_index=True,
        width="stretch",
        height=min(640, 60 + 36 * len(view)),
        key=f"all_editor_{st.session_state.rev}_{hashlib.md5(','.join(columns).encode()).hexdigest()[:8]}",
        disabled=[c for c in columns if c not in ("Status", "Re-evaluate On")],
        column_config=config,
    )
    changed = False
    for row in edited.to_dict("records"):
        name = row["Candidate"]
        changed |= set_field(name, "status", row["Status"], "Status", commit=False)
        changed |= set_field(name, "reeval", to_iso(row["Re-evaluate On"]), "Re-evaluate on", commit=False)
    if changed:
        persist()
        st.rerun()
    comment_reader(df, list(view["Candidate"]))


def comment_reader(df: pd.DataFrame, names: list[str]) -> None:
    """Full, untruncated comments for one candidate, since table cells only show the first line."""
    if not names:
        return
    st.markdown("#### Read the comments")
    name = st.selectbox("Candidate", names, key="detail_candidate", label_visibility="collapsed")
    row = df[df["Candidate"] == name].iloc[0]
    for col, label in zip(st.columns(len(SECTION_LABELS)), SECTION_LABELS):
        score = row[label]
        rec = str(row.get(f"{label} Rec", "") or "").strip()
        rec_color = UI_COLORS.get(rec, UI_COLORS[UNASSIGNED])
        comment = str(row.get(f"{label} Notes", "") or "").strip()
        standby = str(row.get(f"{label} Standby", "") or "").strip()
        head = f"{label} &middot; " + (f"{score:.1f}/16" if pd.notna(score) else "no score")
        pill = f'<span class="pill" style="--c:{rec_color}">{html.escape(rec)}</span>' if rec else ""
        body = html.escape(comment) if comment else "<i>No comment entered.</i>"
        extra = f'<div style="margin-top:.6rem"><b>Standby comments</b><br>{html.escape(standby)}</div>' if standby else ""
        with col.container(border=True):
            st.markdown(
                f'<div style="--c:{SECTION_HUES[label]}"><div class="card-name">{head} {pill}</div>'
                f'<div style="margin-top:.5rem;white-space:pre-wrap">{body}</div>{extra}</div>',
                unsafe_allow_html=True,
            )


def card(row: pd.Series, status: str) -> None:
    color = UI_COLORS[status]
    pct = row["Overall %"]
    badges = ""
    if row["Employee #"] and status == HIRE:
        badges += f'<span class="pill" style="--c:{CISCO_BLUE}">#{html.escape(row["Employee #"])}</span>'
    if status == UNASSIGNED and row["Suggested"] != "Incomplete":
        badges += f'<span class="pill" style="--c:{UI_COLORS[row["Suggested"]]}">score says {row["Score Band"]}</span>'
    if row["Entry Check"]:
        badges += f'<span class="pill" style="--c:{ALERT_COLOR}">{html.escape(row["Entry Check"])}</span>'
    if row["Flag"]:
        badges += f'<span class="pill" style="--c:{ALERT_COLOR}">{html.escape(row["Flag"])}</span>'
    if status == STANDBY and row["Re-evaluate On"]:
        badges += f'<span class="pill" style="--c:{UI_COLORS[STANDBY]}">re-eval {row["Re-evaluate On"]:%b %d}</span>'
    meta = html.escape(row["Country"]) if row["Country"] else "&nbsp;"
    slug = status.lower().replace(" ", "")
    with st.container(border=True, key=f"card_{slug}_{'flagged' if row['Flag'] else 'ok'}_{row['Candidate']}"):
        st.markdown(
            f'<div style="--c:{color}">'
            f'<div class="card-name">{html.escape(row["Candidate"])}</div>'
            f'<div class="card-meta">{meta} &middot; {row["Total"]:.1f}/48 &middot; {pct:.0%}</div>'
            f'<div class="bar"><div style="width:{min(pct, 1) * 100:.0f}%"></div></div>'
            f"<div>{badges}</div></div>",
            unsafe_allow_html=True,
        )
        options = [HIRE, STANDBY, NO_HIRE, UNASSIGNED]
        for pair in (options[:2], options[2:]):
            for col, target in zip(st.columns(2), pair):
                label = "Unassign" if target == UNASSIGNED else target
                is_current = target == status
                if col.button(
                    label,
                    key=f"mv_{row['Candidate']}_{target}",
                    width="stretch",
                    type="primary" if is_current else "secondary",
                    disabled=is_current,
                ):
                    set_field(row["Candidate"], "status", target, "Status")
                    st.rerun()


def tab_board(df: pd.DataFrame) -> None:
    st.caption("Each candidate sits in the column for their status. Use the buttons on a card to move them.")
    view = apply_filters(df).sort_values("Overall %", ascending=False)
    order = [UNASSIGNED, HIRE, STANDBY, NO_HIRE]
    cols = st.columns(len(order))
    for col, status in zip(cols, order):
        subset = view[view["Status"] == status]
        with col:
            st.markdown(
                f'<div class="colhead" style="--c:{UI_COLORS[status]}"><span>{status}</span>'
                f'<span class="count">{len(subset)}</span></div>',
                unsafe_allow_html=True,
            )
            if subset.empty:
                st.caption("Nobody here yet.")
            for _, row in subset.iterrows():
                card(row, status)


def tab_employee_numbers(df: pd.DataFrame) -> None:
    hires = df[df["Status"] == HIRE]
    numbers = dict(zip(df["Candidate"], df["Employee #"]))
    dupes = duplicate_numbers(numbers)
    have = int((hires["Employee #"].str.strip() != "").sum())
    m1, m2, m3 = st.columns(3)
    m1.markdown(kpi("Hires", len(hires), UI_COLORS[HIRE]), unsafe_allow_html=True)
    m2.markdown(kpi("Numbers assigned", have, CISCO_BLUE), unsafe_allow_html=True)
    m3.markdown(kpi("Still needed", len(hires) - have, UI_COLORS[STANDBY]), unsafe_allow_html=True)
    st.write("")

    for number, who in dupes.items():
        shown = next((numbers[w] for w in who), number)
        st.warning(f"Employee number **{shown}** is used by more than one candidate: {', '.join(who)}.")

    if hires.empty:
        st.info("Mark candidates as Hire on the first two tabs, then add their employee numbers here.")
    else:
        dup_names = {w for who in dupes.values() for w in who}
        table = hires.sort_values("Candidate")[["Candidate", "Country", "Overall %", "Employee #"]].copy()
        table["Check"] = [
            "Duplicate" if c in dup_names else ("Needed" if not n.strip() else "OK")
            for c, n in zip(table["Candidate"], table["Employee #"])
        ]
        table = table.reset_index(drop=True)

        def check_style(row: pd.Series) -> list[str]:
            color = {"OK": UI_COLORS[HIRE], "Needed": UI_COLORS[STANDBY], "Duplicate": UI_COLORS[NO_HIRE]}[row["Check"]]
            return [f"background-color: {UI_COLORS[HIRE]}22;"] * 3 + [f"background-color: {color}33; color: {color};"] * 2

        edited = st.data_editor(
            table.style.apply(check_style, axis=1),
            hide_index=True,
            width="stretch",
            key=f"emp_editor_{st.session_state.rev}",
            disabled=["Candidate", "Country", "Overall %", "Check"],
            column_config={
                "Overall %": st.column_config.ProgressColumn("Overall", min_value=0.0, max_value=1.0, format="percent"),
                "Employee #": st.column_config.TextColumn("Employee #", help="Type or paste the employee number"),
            },
        )
        changed = False
        for row in edited.to_dict("records"):
            changed |= set_field(row["Candidate"], "emp_no", clean_text(row["Employee #"]), "Employee #", commit=False)
        if changed:
            persist()
            st.rerun()

    kept = df[(df["Status"] != HIRE) & (df["Employee #"].str.strip() != "")]
    if not kept.empty:
        with st.expander(f"Numbers kept for candidates no longer on Hire ({len(kept)})"):
            st.caption("These numbers are retained and come back automatically if the candidate is moved to Hire again.")
            st.dataframe(
                kept[["Candidate", "Status", "Employee #"]].reset_index(drop=True),
                hide_index=True,
                width="stretch",
            )


def plotly_dark(fig: go.Figure, height: int = 320) -> go.Figure:
    fig.update_layout(
        height=height,
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color="#E8EEF7"),
        margin=dict(l=10, r=10, t=40, b=10),
        legend=dict(orientation="h", y=-0.3),
    )
    return fig


def tab_insights(df: pd.DataFrame) -> None:
    flagged_all = df[df["Flag"] != ""]
    c1, c2 = st.columns(2)
    counts = df["Status"].value_counts()
    donut = go.Figure(
        go.Pie(
            labels=ALL_STATUSES,
            values=[int(counts.get(s, 0)) for s in ALL_STATUSES],
            hole=0.62,
            marker=dict(colors=[UI_COLORS[s] for s in ALL_STATUSES], line=dict(color="#0A1220", width=3)),
            sort=False,
        )
    )
    donut.update_layout(title="Decision split", annotations=[dict(text=f"{len(df)}<br>candidates", showarrow=False, font=dict(size=16))])
    c1.plotly_chart(plotly_dark(donut), width="stretch")

    hist = go.Figure()
    for status in ALL_STATUSES:
        subset = df[df["Status"] == status]
        if len(subset):
            hist.add_trace(go.Histogram(x=subset["Overall %"] * 100, name=status, marker_color=UI_COLORS[status], xbins=dict(size=5)))
    hist.update_layout(barmode="stack", title="Score distribution (overall %)", xaxis_title="Overall %", yaxis_title="Candidates")
    hist.add_vline(x=st.session_state.hire_th * 100, line_dash="dash", line_color=UI_COLORS[HIRE])
    hist.add_vline(x=st.session_state.standby_th * 100, line_dash="dash", line_color=UI_COLORS[STANDBY])
    c2.plotly_chart(plotly_dark(hist), width="stretch")

    c3, c4 = st.columns(2)
    avg = go.Figure()
    for status in [HIRE, STANDBY, NO_HIRE]:
        subset = df[df["Status"] == status]
        if len(subset):
            avg.add_trace(
                go.Bar(
                    x=SECTION_LABELS,
                    y=[subset[s].mean() for s in SECTION_LABELS],
                    name=status,
                    marker_color=UI_COLORS[status],
                )
            )
    avg.update_layout(barmode="group", title="Average section score by status (max 16)", yaxis=dict(range=[0, 16]))
    c3.plotly_chart(plotly_dark(avg), width="stretch")

    with c4:
        st.markdown("**Standby re-evaluation queue**")
        standby = df[(df["Status"] == STANDBY)].copy()
        if standby.empty:
            st.caption("No one on standby.")
        else:
            today = date.today()
            standby["Due"] = standby["Re-evaluate On"].apply(
                lambda d: "No date set" if d is None else ("Overdue" if d < today else f"In {(d - today).days} days")
            )
            standby = standby.sort_values("Re-evaluate On", na_position="last")
            st.dataframe(
                standby[["Candidate", "Overall %", "Re-evaluate On", "Due"]].reset_index(drop=True),
                hide_index=True,
                width="stretch",
                column_config={"Overall %": st.column_config.ProgressColumn("Overall", min_value=0.0, max_value=1.0, format="percent")},
            )

    st.markdown("**Score vs decision**")
    order = [HIRE, STANDBY, NO_HIRE, UNASSIGNED]
    strip = go.Figure()
    jitter = pd.Series(range(len(df)), index=df.index).map(lambda i: ((i * 37) % 11 - 5) / 22).astype(float)
    row_of = {s_: float(i) for i, s_ in enumerate(order)}

    def strip_y(frame: pd.DataFrame) -> pd.Series:
        return frame["Status"].map(row_of).astype(float) + jitter.loc[frame.index]

    for status in order:
        subset = df[(df["Status"] == status) & (df["Flag"] == "")]
        strip.add_trace(go.Scatter(
            x=subset["Overall %"] * 100, y=strip_y(subset),
            mode="markers", name=status, text=subset["Candidate"],
            marker=dict(color=UI_COLORS[status], size=11, line=dict(color="#0A1220", width=1)),
            hovertemplate="%{text}<br>%{x:.1f}%<extra>" + status + "</extra>",
        ))
    odd = df[df["Flag"] != ""]
    if len(odd):
        strip.add_trace(go.Scatter(
            x=odd["Overall %"] * 100, y=strip_y(odd),
            mode="markers", name="Needs review", text=odd["Candidate"] + ": " + odd["Flag"],
            marker=dict(color=[UI_COLORS[x] for x in odd["Status"]], size=14, symbol="diamond",
                        line=dict(color=ALERT_COLOR, width=3)),
            hovertemplate="%{text}<extra></extra>",
        ))
    strip.add_vline(x=st.session_state.hire_th * 100, line_dash="dash", line_color=UI_COLORS[HIRE])
    strip.add_vline(x=st.session_state.standby_th * 100, line_dash="dash", line_color=UI_COLORS[STANDBY])
    strip.update_layout(
        xaxis_title="Overall %",
        yaxis=dict(tickvals=list(range(len(order))), ticktext=order, range=[-0.7, len(order) - 0.3]),
    )
    st.plotly_chart(plotly_dark(strip, 340), width="stretch")

    st.markdown("**Decisions that disagree with the score**")
    if flagged_all.empty:
        st.caption("Nothing to review. Every decision sits in the score band you would expect.")
    else:
        review_table(flagged_all)

    st.markdown("**Audit log**")
    audit = pd.DataFrame(st.session_state.audit[::-1], columns=["when", "by", "candidate", "field", "old", "new"])
    if audit.empty:
        st.caption("Changes you make will be listed here with a timestamp and your reviewer name.")
    else:
        st.dataframe(audit, hide_index=True, width="stretch")

    if PERSIST_WORKBOOK:
        history_section()
        access_section()


def history_section() -> None:
    st.markdown("**Version history**")
    snaps = history.list_snapshots(STORE_DIR, limit=100)
    if not snaps:
        st.caption("Every change creates a version here, with who made it. Nothing has been recorded yet.")
        return
    st.caption(
        f"Showing the latest {len(snaps)} version(s). Restoring one puts decisions, employee numbers, notes, score bands "
        "and the workbook back as they were. It is recorded as a new version, so nothing is lost."
    )
    table = pd.DataFrame(
        [
            {"When": snap["when"], "By": snap["by"], "Change": snap["reason"], "Workbook": (snap.get("workbook") or {}).get("name", "")}
            for snap in snaps
        ]
    )
    st.dataframe(table, hide_index=True, width="stretch")
    labels = {snap["id"]: f"{snap['when']} - {snap['by']} - {snap['reason']}" for snap in snaps}
    pick = st.selectbox("Version", list(labels), format_func=labels.get, label_visibility="collapsed")
    st.button("Restore this version", on_click=restore_version, args=(pick,))
    if st.session_state.get("history_msg"):
        st.success(st.session_state.history_msg)


def access_section() -> None:
    st.markdown("**Who has opened the dashboard**")
    entries = history.read_access_log(STORE_DIR, limit=300)
    header = identity_header_in_use()
    if header:
        st.caption(f"Identifying people from the `{header}` header sent by the sign-in layer.")
    else:
        seen = sorted(k for k in request_headers() if k not in {"cookie", "authorization"})
        st.warning(
            "No user identity header was found on this request, so visits are recorded as 'unknown'. "
            "Ask the CAE team which header carries the signed-in user, then set TRACKER_USER_HEADER to that name. "
            "Headers received: " + (", ".join(seen) or "none")
        )
    if not entries:
        st.caption("No visits recorded yet.")
        return
    frame = pd.DataFrame(entries, columns=["when", "user", "ip"])
    people = frame["user"].value_counts().rename_axis("user").reset_index(name="visits")
    left, right = st.columns([2, 3])
    left.dataframe(people, hide_index=True, width="stretch")
    right.dataframe(frame, hide_index=True, width="stretch")


# ---------------------------------------------------------------- files ---

PROTECTED_FILES = {"tracker_state.json", "saved_workbook.xlsx", "access_log.jsonl"}


def _visible(path: Path) -> bool:
    return not path.name.startswith(".") and path.suffix != ".tmp"


def storage_folders(root: Path) -> list[str]:
    """Relative folder paths under the storage root, two levels deep, root first."""
    found = [""]
    for level_one in sorted(p for p in root.iterdir() if p.is_dir() and _visible(p)):
        found.append(level_one.name)
        for level_two in sorted(p for p in level_one.iterdir() if p.is_dir() and _visible(p)):
            found.append(f"{level_one.name}/{level_two.name}")
    return found


def resolve_inside(root: Path, relative: str) -> Path | None:
    target = (root / relative).resolve()
    return target if target == root or root in target.parents else None


def unique_path(folder: Path, name: str) -> Path:
    safe = Path(name).name or "upload.xlsx"
    target = folder / safe
    counter = 2
    while target.exists():
        target = folder / f"{Path(safe).stem} ({counter}){Path(safe).suffix}"
        counter += 1
    return target


def open_stored_workbook(path_text: str) -> None:
    path = Path(path_text)
    st.session_state.loaded = {"name": path.name, "bytes": path.read_bytes(), "origin": str(path)}
    st.session_state.digest = None
    st.session_state.files_msg = f"Opened {path.name}. If it differs from the saved dashboard you will be asked above whether to save it."


def delete_stored_file(path_text: str) -> None:
    path = Path(path_text)
    path.unlink(missing_ok=True)
    st.session_state.files_msg = f"Deleted {path.name}."


def tab_files() -> None:
    root = STORE_DIR.resolve()
    st.caption(
        f"Everything the app keeps on the server lives under `{root}`. Pick a folder, download or open a file, "
        "or save new files into it."
    )
    folders = storage_folders(root)
    default = "workbooks" if "workbooks" in folders else ""
    if st.session_state.get("files_rel") not in folders:
        st.session_state.files_rel = default
    rel = st.selectbox("Folder", folders, key="files_rel", format_func=lambda f: f"{root}/{f}".rstrip("/") or str(root))
    folder = resolve_inside(root, rel)
    if folder is None or not folder.is_dir():
        st.warning("That folder is not available.")
        return

    entries = sorted((p for p in folder.iterdir() if p.is_file() and _visible(p)), key=lambda p: p.stat().st_mtime, reverse=True)
    subfolders = sorted(p.name for p in folder.iterdir() if p.is_dir() and _visible(p))
    if subfolders:
        st.caption("Sub-folders: " + ", ".join(f"`{n}`" for n in subfolders) + " (choose them in the Folder list above).")
    if entries:
        table = pd.DataFrame(
            [
                {
                    "Name": p.name,
                    "Size (KB)": round(p.stat().st_size / 1024, 1),
                    "Modified": datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
                }
                for p in entries[:300]
            ]
        )
        st.dataframe(table, hide_index=True, width="stretch")
        names = [p.name for p in entries[:300]]
        pick = st.selectbox("File", names, key=f"files_pick_{rel}")
        chosen = folder / pick
        a, b, c = st.columns([1, 1, 1])
        a.download_button("Download", chosen.read_bytes(), file_name=chosen.name, width="stretch", key=f"dl_{rel}_{pick}")
        if chosen.suffix.lower() == ".xlsx":
            b.button("Open as dashboard", on_click=open_stored_workbook, args=(str(chosen),), width="stretch")
        deletable = rel.split("/")[0] == "workbooks" or (rel == "" and chosen.name.endswith("_tracked.xlsx"))
        if deletable and chosen.name not in PROTECTED_FILES:
            with c:
                confirm = st.checkbox("Confirm delete", key=f"del_ok_{rel}_{pick}")
                st.button("Delete", disabled=not confirm, on_click=delete_stored_file, args=(str(chosen),), width="stretch")
    else:
        st.info("This folder has no files yet.")

    if st.session_state.get("files_msg"):
        st.success(st.session_state.files_msg)

    st.markdown("**Save files into this folder**")
    uploads = st.file_uploader(
        "Choose one or more files", accept_multiple_files=True, key=f"files_upload_{st.session_state.get('files_rev', 0)}",
        label_visibility="collapsed",
    )
    if uploads and st.button(f"Save {len(uploads)} file(s) to {rel or 'the storage root'}", type="primary"):
        saved = []
        for item in uploads:
            target = unique_path(folder, item.name)
            target.write_bytes(item.getvalue())
            saved.append(target.name)
        st.session_state.files_msg = "Saved " + ", ".join(saved) + "."
        st.session_state.files_rev = st.session_state.get("files_rev", 0) + 1
        st.rerun()


def review_table(frame: pd.DataFrame) -> None:
    show = frame.assign(Issue=frame["Flag"].str.replace(r"^[A-Z]+: ", "", regex=True))
    show = show.assign(Level=show["Flag Level"].map({FLAG_HIGH: "High"}).fillna("Review"))
    show = show.sort_values(["Level", "Overall %"], ascending=[True, False])
    st.dataframe(
        show[["Level", "Candidate", "Status", "Overall %", "Score Band", "Issue"]].reset_index(drop=True),
        hide_index=True,
        width="stretch",
        column_config={
            "Overall %": st.column_config.ProgressColumn("Overall", min_value=0.0, max_value=1.0, format="percent"),
            "Score Band": "Score says",
        },
    )


# ----------------------------------------------------------------- main ---

def list_workbooks(folder: str) -> list[Path]:
    path = Path(folder).expanduser()
    if not path.is_dir():
        return []
    files = [f for f in path.glob("*.xlsx") if not f.name.startswith("~$") and f.is_file()]
    return sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)


def load_from_disk(path: Path) -> None:
    try:
        st.session_state.loaded = {"name": path.name, "bytes": path.read_bytes(), "origin": str(path)}
    except OSError as exc:
        st.error(f"Could not open {path.name}: {exc}")
        return
    st.session_state.digest = None
    st.rerun()


def save_data_dir() -> None:
    st.session_state.data_dir = st.session_state.data_dir_widget.strip()
    persist()


def folder_picker() -> None:
    st.markdown("#### Open a workbook from your folder")
    c1, c2 = st.columns([5, 1])
    c1.text_input(
        "Folder", value=st.session_state.data_dir, key="data_dir_widget", on_change=save_data_dir,
        label_visibility="collapsed",
        help="Any folder on this Mac. Defaults to your OneDrive CSAP Learning folder.",
    )
    c2.button("Refresh", width="stretch")
    folder = Path(st.session_state.data_dir).expanduser()
    if not folder.is_dir():
        st.warning(
            f"Folder not found: `{folder}`. Check the path above, make sure OneDrive is synced, "
            "or upload a file from the sidebar."
        )
        return
    files = list_workbooks(st.session_state.data_dir)
    if not files:
        st.info("No .xlsx files in that folder yet.")
        return
    st.caption(f"{len(files)} workbook(s) found, newest first.")
    for f in files[:40]:
        info = f.stat()
        likely = "ase" in f.name.lower() and "score" in f.name.lower()
        with st.container(border=True):
            a, b, c = st.columns([6, 3, 1.4], vertical_alignment="center")
            a.markdown(f"**{html.escape(f.name)}**" + ("  \n:blue[matches ASE scores]" if likely else ""))
            b.caption(f"{datetime.fromtimestamp(info.st_mtime):%b %d, %Y %H:%M} &middot; {info.st_size / 1024:.0f} KB")
            if c.button("Open", key=f"open_{f.name}", type="primary" if likely else "secondary", width="stretch"):
                load_from_disk(f)


init_state()

with st.sidebar:
    st.markdown("### Workbook")
    upload = st.file_uploader(
        "Upload the ASE scores workbook, or a tracker archive (.zip) to restore", type=["xlsx", "zip"], label_visibility="collapsed"
    )
    include_examples = st.toggle("Include 'Example' rows", value=False)
    st.text_input("Reviewer name", key="reviewer", on_change=persist, help="Stamped on every change in the audit log.")
    st.markdown("### Score bands")
    st.slider("Hire at or above", 0.5, 1.0, key="hire_th", step=0.01, format="%.2f", on_change=persist)
    st.slider("Maybe at or above", 0.3, 1.0, key="standby_th", step=0.01, format="%.2f", on_change=persist)
    if st.session_state.standby_th > st.session_state.hire_th:
        st.warning("The Maybe line should not be above the Hire line.")
    st.caption(
        f"Hire: {st.session_state.hire_th:.0%} and up. Maybe: {st.session_state.standby_th:.0%} to just under "
        f"{st.session_state.hire_th:.0%}. No Hire: below {st.session_state.standby_th:.0%}. "
        "Decisions that disagree with these bands are flagged."
    )

st.markdown(
    '<div class="hero"><h1>ASE Candidate <span>Tracker</span></h1>'
    "<p>FY27Q3 AMER &middot; Hire, standby and no-hire decisions with employee numbers</p></div>",
    unsafe_allow_html=True,
)

save_prompt = st.container()

if upload is not None and upload.name.lower().endswith(".zip"):
    zip_bytes = upload.getvalue()
    zip_sha = hashlib.sha1(zip_bytes).hexdigest()
    if st.session_state.get("restored_sha") == zip_sha:
        upload = None
    else:
        try:
            archive = read_archive(zip_bytes)
        except ValueError as exc:
            st.error(str(exc))
            st.stop()
        info = archive["manifest"]
        with st.container(border=True):
            st.warning(
                f"Restore the archive made {info['created']}? It contains **{html.escape(info['source_workbook'])}** and "
                f"decisions for {info['candidates_with_decisions']} candidate(s). This replaces the current decisions, "
                "employee numbers, notes and audit log."
            )
            yes, no, _ = st.columns([2, 2, 5])
            yes.button("Restore archive", type="primary", width="stretch", on_click=restore_archive, args=(archive, zip_sha))
            no.caption("Remove the file from the uploader to cancel.")
        st.stop()

fresh_source = False
if upload is not None:
    raw, workbook_name = upload.getvalue(), upload.name
    st.session_state.loaded = None
    fresh_source = True
elif st.session_state.loaded:
    raw, workbook_name = st.session_state.loaded["bytes"], st.session_state.loaded["name"]
    fresh_source = st.session_state.loaded.get("origin") != "saved"
else:
    folder_picker()
    st.caption("Or upload a workbook from the sidebar.")
    st.stop()

active_mapping = mapping_for(raw)
if PERSIST_WORKBOOK and fresh_source and is_readable(raw, json.dumps(active_mapping) if active_mapping else ""):
    saved_info = st.session_state.get("saved_info")
    upload_sha = hashlib.sha1(raw).hexdigest()
    if saved_info is None or not SAVED_WORKBOOK.exists():
        if st.session_state.get("declined_sha") != upload_sha:
            save_workbook(raw, workbook_name)
            st.session_state.saved_msg = f"Saved {workbook_name} as the dashboard. It will load automatically next time."
    elif saved_info.get("sha1") != upload_sha and st.session_state.get("declined_sha") != upload_sha:
        with save_prompt:
            with st.container(border=True):
                st.warning(
                    f"**{html.escape(workbook_name)}** is different from the saved dashboard "
                    f"(**{html.escape(saved_info['name'])}**, saved {saved_info['saved_at']}). "
                    "Save this one instead? Your decisions and employee numbers are kept either way."
                )
                yes, no, _ = st.columns([2, 2, 5])
                if yes.button("Save as the dashboard", type="primary", width="stretch"):
                    save_workbook(raw, workbook_name)
                    st.session_state.saved_msg = f"Saved {workbook_name} as the dashboard."
                    st.rerun()
                if no.button("Just view it", width="stretch", help="Keep the saved dashboard. This file is only used until you reload."):
                    st.session_state.declined_sha = upload_sha
                    st.rerun()

digest = hashlib.sha1(raw).hexdigest() + str(include_examples) + json.dumps(active_mapping or {}, sort_keys=True)
if st.session_state.get("digest") != digest:
    try:
        parsed = parse_workbook(raw, include_examples=include_examples, mapping=active_mapping)
    except Exception as exc:  # surface parse problems to the user
        st.error(f"Could not read that workbook: {exc}")
        column_mapper(raw)
        if PERSIST_WORKBOOK and upload is None and st.session_state.get("saved_info"):
            st.caption("This is the saved dashboard workbook. You can forget it and upload a different one.")
            if st.button("Forget the saved workbook"):
                forget_saved_workbook()
                st.rerun()
        st.stop()
    st.session_state.base = parsed.df
    st.session_state.source_status = (
        dict(zip(parsed.df["Candidate"], parsed.df["Source Status"])) if not parsed.df.empty else {}
    )
    st.session_state.skipped = parsed.skipped_examples
    st.session_state.sheet = parsed.sheet
    st.session_state.competencies = parsed.competencies
    st.session_state.layout = parsed.layout
    st.session_state.entry_checks = parsed.checks
    st.session_state.layout_notes = parsed.layout_notes
    st.session_state.digest = digest

base: pd.DataFrame = st.session_state.base
if base.empty:
    hidden = st.session_state.get("skipped", 0)
    st.warning(
        "No candidates found on any sheet of this workbook. Either the sheet has a 'Candidate Name' column with the Interview, "
        "Role Play and Presentation TOTAL columns, or it is an assessor form export with 'Choose the candidate interviewed' and "
        "'Choose your Activity (Track)' columns."
        + (f" {hidden} row(s) named 'Example' are hidden; switch on 'Include Example rows' in the sidebar to see them." if hidden else "")
    )
    if st.session_state.loaded and st.button("Choose another workbook"):
        st.session_state.loaded = None
        st.session_state.digest = None
        st.rerun()
    column_mapper(raw)
    st.stop()

df = merged_frame(base)
suffix = "_tracked"
stem = Path(workbook_name).stem
stem = stem[: -len(suffix)] if stem.endswith(suffix) else stem
output_path = STORE_DIR / f"{stem}{suffix}.xlsx"

with st.sidebar:
    st.markdown("### Actions")
    if st.session_state.loaded:
        st.caption(f"Open: {workbook_name}" + (f" (sheet: {st.session_state.sheet})" if st.session_state.get("sheet") else ""))
        if st.button("Choose another workbook", width="stretch"):
            st.session_state.loaded = None
            st.session_state.digest = None
            st.rerun()
    unassigned_ready = df[(df["Status"] == UNASSIGNED) & df["Suggested"].isin([HIRE, STANDBY, NO_HIRE])]
    if st.button(f"Apply suggestions to {len(unassigned_ready)} unassigned", disabled=unassigned_ready.empty, width="stretch"):
        for name, suggestion in zip(unassigned_ready["Candidate"], unassigned_ready["Suggested"]):
            set_field(name, "status", suggestion, "Status (suggestion applied)", commit=False)
        persist()
        st.rerun()
    workbook_bytes = build_workbook(df, st.session_state.audit, st.session_state.hire_th, st.session_state.standby_th)
    if PERSIST_WORKBOOK:
        autosave_tracked_copy(workbook_bytes, output_path, include_examples)
    if st.button("Save to Excel", type="primary", width="stretch"):
        output_path.write_bytes(workbook_bytes)
        output_path.with_suffix(".json").write_text(json.dumps(state_payload(), indent=2))
        st.session_state.saved_msg = f"Saved {output_path.name} to {STORE_DIR} at {now_text()}"
    if st.session_state.get("saved_msg"):
        st.success(st.session_state.saved_msg)
    if PERSIST_WORKBOOK and st.session_state.get("autosaved"):
        st.caption(f"Updated copy kept on the server automatically: {output_path.name} ({st.session_state.autosaved}).")
    st.download_button(
        "Download .xlsx",
        workbook_bytes,
        file_name=output_path.name,
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        width="stretch",
    )
    if st.session_state.get("layout") == "responses":
        st.download_button(
            "Download as ASE scores sheet",
            scores_sheet_from_df(base, SCORES_TEMPLATE if SCORES_TEMPLATE.exists() else None),
            file_name=f"{stem}_scores_sheet.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            width="stretch",
            help="The latest entry for each candidate and activity, laid out like the FY27Q3 ASE Scores workbook.",
        )
    if active_mapping:
        st.caption("Using the columns you chose for this workbook.")
        if st.button("Clear my column choices", width="stretch"):
            store_mapping(raw, None)
            st.session_state.digest = None
            st.rerun()
    st.download_button(
        "Download archive (.zip)",
        build_archive(workbook_bytes, output_path.name, raw, workbook_name),
        file_name=f"{stem}_archive_{datetime.now():%Y%m%d_%H%M}.zip",
        mime="application/zip",
        width="stretch",
        help="The colour-coded Excel report, the decisions and audit log (JSON) and the source workbook, together. "
        "Upload the zip later to restore everything.",
    )
    if st.session_state.skipped and not include_examples:
        st.caption(f"{st.session_state.skipped} example row(s) hidden.")
    if PERSIST_WORKBOOK and st.session_state.get("saved_info"):
        info = st.session_state.saved_info
        st.caption(f"Saved dashboard: {info['name']} ({info['saved_at']}). It loads automatically on every visit.")
        if st.button("Forget the saved workbook", width="stretch"):
            forget_saved_workbook()
            st.session_state.declined_sha = hashlib.sha1(raw).hexdigest() if upload is not None else None
            st.rerun()
    with st.expander("Reset all decisions"):
        st.caption("Clears your changes (statuses go back to what the workbook says), employee numbers, notes and the audit log.")
        if st.button("Reset everything", width="stretch"):
            st.session_state.decisions = {}
            st.session_state.audit = []
            st.session_state.rev += 1
            persist()
            st.rerun()

counts = df["Status"].value_counts()
flagged_df = df[df["Flag"] != ""]
kpi_cols = st.columns(6)
kpi_data = (
    [("Candidates", len(df), CISCO_BLUE)]
    + [(s, int(counts.get(s, 0)), UI_COLORS[s]) for s in [HIRE, STANDBY, NO_HIRE, UNASSIGNED]]
    + [("Needs review", len(flagged_df), ALERT_COLOR)]
)
for col, (label, value, color) in zip(kpi_cols, kpi_data):
    col.markdown(kpi(label, value, color), unsafe_allow_html=True)
decided = len(df) - int(counts.get(UNASSIGNED, 0))
st.progress(decided / len(df), text=f"{decided} of {len(df)} candidates decided")

def entry_check_banner() -> None:
    """Say plainly when candidates lack an entry for an activity or have repeated entries."""
    if st.session_state.get("layout") != "responses":
        return
    checks = st.session_state.get("entry_checks", [])
    problems = [c for c in checks if c["Issue"] in ("Missing", "Unrecognised activity", "Scores")]
    repeats = [c for c in checks if c["Issue"] == "Repeated"]
    if not checks:
        st.success("Entry check passed: every candidate has exactly one entry for Interview, Role Play and Presentation.")
        return
    missing = [c for c in checks if c["Issue"] == "Missing"]
    parts = []
    if missing:
        parts.append(f"{len({c['Candidate'] for c in missing})} candidate(s) are missing an activity entry ({len(missing)} in total)")
    if repeats:
        parts.append(f"{len(repeats)} activity entries were submitted more than once (the latest by completion time is used)")
    other = [c for c in problems if c["Issue"] != "Missing"]
    if other:
        parts.append(f"{len(other)} other issue(s) with the entries")
    box = st.warning if problems else st.info
    box("Entry check: " + "; ".join(parts) + ". Open the details below.")
    with st.expander("Entry check details", expanded=bool(missing)):
        table = pd.DataFrame(checks)[["Candidate", "Activity", "Issue", "Entries", "Detail"]]
        st.dataframe(table, hide_index=True, width="stretch")
        st.caption("Candidates missing an activity are marked Incomplete, so their score is not compared with the Hire and Maybe lines.")


banner = st.container()
with banner:
    entry_check_banner()
    if not flagged_df.empty:
        high = int((flagged_df["Flag Level"] == FLAG_HIGH).sum())
        with st.expander(
            f"{len(flagged_df)} decision(s) disagree with the score ({high} high priority). Click to review.",
            expanded=False,
        ):
            st.caption(
                "High means a Hire below the Maybe line, or a No Hire above the Hire line. Review means a smaller gap, "
                "such as a Hire in the Maybe range."
            )
            review_table(flagged_df)

st.text_input("Search by name, country or employee number", key="search", placeholder="Start typing...")

tab_names = ["All Candidates", "Board", "Employee Numbers", "Insights & Log"] + (["Files"] if PERSIST_WORKBOOK else [])
all_tabs = st.tabs(tab_names)
t1, t2, t3, t4 = all_tabs[:4]
with t1:
    tab_all(df)
with t2:
    tab_board(df)
with t3:
    tab_employee_numbers(df)
with t4:
    tab_insights(df)
if PERSIST_WORKBOOK:
    with all_tabs[4]:
        tab_files()
