"""Version history and access log stored on the persistent volume. No Streamlit imports."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

MAX_SNAPSHOTS = 500
SNAPSHOT_KEYS = ("decisions", "hire_th", "standby_th")
FIELD_LABELS = {"status": "status", "emp_no": "employee #", "notes": "notes", "reeval": "re-evaluate date"}


def _history_dir(root: Path) -> Path:
    return Path(root) / "history"


def _snapshot_files(root: Path) -> list[Path]:
    folder = _history_dir(root)
    if not folder.is_dir():
        return []
    return sorted(folder.glob("*.json"), reverse=True)


def _read(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    data["id"] = path.stem
    return data


def list_snapshots(root: Path, limit: int | None = 100) -> list[dict[str, Any]]:
    """Newest first."""
    out: list[dict[str, Any]] = []
    for path in _snapshot_files(root):
        snap = _read(path)
        if snap:
            out.append(snap)
        if limit and len(out) >= limit:
            break
    return out


def load_snapshot(root: Path, snapshot_id: str) -> dict[str, Any] | None:
    if not snapshot_id or "/" in snapshot_id or "\\" in snapshot_id:
        return None
    return _read(_history_dir(root) / f"{snapshot_id}.json")


def workbook_for(root: Path, sha1: str) -> bytes | None:
    if not sha1 or not sha1.isalnum():
        return None
    path = _history_dir(root) / "workbooks" / f"{sha1}.xlsx"
    try:
        return path.read_bytes()
    except OSError:
        return None


def _digest(state: dict[str, Any], workbook: dict[str, Any] | None) -> str:
    body = {key: state.get(key) for key in SNAPSHOT_KEYS}
    body["workbook"] = (workbook or {}).get("sha1")
    return hashlib.sha1(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def describe_change(prev: dict[str, Any] | None, state: dict[str, Any], workbook: dict[str, Any] | None) -> str:
    if prev is None:
        return "First saved version"
    parts: list[str] = []
    if (prev.get("workbook") or {}).get("sha1") != (workbook or {}).get("sha1") and workbook:
        parts.append(f"Workbook set to {workbook.get('name', '?')}")
    old, new = prev["state"].get("decisions", {}), state.get("decisions", {})
    changed = [n for n in sorted(set(old) | set(new)) if (old.get(n) or {}) != (new.get(n) or {})]
    if len(changed) == 1:
        name = changed[0]
        before, after = old.get(name) or {}, new.get(name) or {}
        bits = []
        for field in sorted(set(before) | set(after)):
            if before.get(field) != after.get(field):
                label = FIELD_LABELS.get(field, field)
                value = after.get(field)
                bits.append(f"{label} {value}" if value else f"{label} cleared")
        parts.append(f"{name}: " + ", ".join(bits))
    elif changed:
        parts.append(f"{len(changed)} candidates updated")
    if any(prev["state"].get(k) != state.get(k) for k in ("hire_th", "standby_th")):
        parts.append("Score bands changed")
    return "; ".join(parts) or "No visible change"


def write_snapshot(
    root: Path,
    state: dict[str, Any],
    workbook: dict[str, Any] | None,
    workbook_bytes: bytes | None,
    by: str,
    reason: str = "",
) -> dict[str, Any] | None:
    """Record a version unless nothing changed since the newest one. Returns the snapshot or None."""
    folder = _history_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    kept = {key: state.get(key) for key in SNAPSHOT_KEYS}
    digest = _digest(kept, workbook)
    files = _snapshot_files(root)
    prev = _read(files[0]) if files else None
    if prev and prev.get("digest") == digest:
        return None
    if workbook and workbook_bytes:
        store = folder / "workbooks"
        store.mkdir(exist_ok=True)
        target = store / f"{workbook['sha1']}.xlsx"
        if not target.exists():
            tmp = target.with_suffix(".tmp")
            tmp.write_bytes(workbook_bytes)
            os.replace(tmp, target)
    now = datetime.now()
    snap = {
        "when": now.strftime("%Y-%m-%d %H:%M:%S"),
        "by": by or "unknown",
        "reason": reason or describe_change(prev, kept, workbook),
        "digest": digest,
        "workbook": {"name": workbook["name"], "sha1": workbook["sha1"]} if workbook else None,
        "state": kept,
    }
    path = folder / f"{now:%Y%m%d-%H%M%S-%f}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(snap, indent=1))
    os.replace(tmp, path)
    snap["id"] = path.stem
    _prune(root)
    return snap


def _prune(root: Path) -> None:
    files = _snapshot_files(root)
    if len(files) <= MAX_SNAPSHOTS:
        return
    for path in files[MAX_SNAPSHOTS:]:
        path.unlink(missing_ok=True)
    used = set()
    for path in _snapshot_files(root):
        snap = _read(path)
        if snap and snap.get("workbook"):
            used.add(snap["workbook"]["sha1"])
    store = _history_dir(root) / "workbooks"
    if store.is_dir():
        for path in store.glob("*.xlsx"):
            if path.stem not in used:
                path.unlink(missing_ok=True)


def log_access(root: Path, user: str, ip: str = "") -> None:
    entry = {"when": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "user": user or "unknown", "ip": ip}
    log = Path(root) / "access_log.jsonl"
    with log.open("a") as handle:
        handle.write(json.dumps(entry) + "\n")


def read_access_log(root: Path, limit: int = 300) -> list[dict[str, str]]:
    """Newest first."""
    log = Path(root) / "access_log.jsonl"
    try:
        lines = log.read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
        if len(out) >= limit:
            break
    return out
