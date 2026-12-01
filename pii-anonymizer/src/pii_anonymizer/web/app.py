"""Local web GUI backend.

Runs only on this machine (bound to 127.0.0.1). Uploaded files live in a private temp folder, are processed
with the same engine as the CLI, and are deleted when you clear the session or quit the server.
"""

from __future__ import annotations

import atexit
import filecmp
import io
import os
import re
import secrets
import shutil
import tempfile
import threading
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from flask import Flask, Response, abort, jsonify, request, send_file, send_from_directory

from ..cli import discover, run, start_fresh
from ..engine import Engine
from ..extractors import registry
from ..paths import default_input_dir, default_output_dir, open_in_file_manager
from ..models import PLACEHOLDERS
from ..extractors.dedupe import find_duplicate
from ..extractors.base import candidate_name, next_number, number_of, anonymized_path, used_numbers, uses_anonymized_name
from ..linking import CandidateLinker
from ..policy import REASON_TEXT, Policy, default_rules_path, phrase_key, save_rules
from ..report import FileResult

STATIC_DIR = Path(__file__).resolve().parent / "static"
ALLOWED_HOSTNAMES = {"127.0.0.1", "localhost", "[::1]", "::1"}
MAX_JOBS = 20
MAX_UPLOAD_BYTES = 1024 * 1024 * 1024  # 1 GiB per request


@dataclass
class Entry:
    id: int
    name: str  # the name the user uploaded
    result: FileResult
    out_path: Path | None = None
    src_path: Path | None = None  # the stored upload, kept (in the private temp folder) so decisions can re-run it
    assigned: str | None = None  # the candidateN.<ext> name this file keeps for its whole session

    @property
    def output_name(self) -> str:
        return self.out_path.name if self.out_path else ""


@dataclass
class Job:
    id: str
    root: Path
    entries: list[Entry] = field(default_factory=list)
    used_names: set[str] = field(default_factory=set)
    rules: dict[str, tuple[str, str, str]] = field(default_factory=dict)  # key -> (phrase, "allow"|"anonymize", category)
    # In-memory only, gone with the session: which resume and spreadsheet share a candidate (see ``linking``).
    linker: CandidateLinker = field(default_factory=CandidateLinker)
    link_cache: dict[Path, set[str]] = field(default_factory=dict)
    cleared: bool = False  # the earlier resume copies were removed from the saved folder for this session

    @property
    def in_dir(self) -> Path:
        return self.root / "in"

    @property
    def out_dir(self) -> Path:
        return self.root / "out"


TEMP_PREFIX = "pii-anonymizer-"


def purge_stale_sessions() -> None:
    """Remove temp folders left behind by a server that was killed (their owning process is gone)."""
    for d in Path(tempfile.gettempdir()).glob(f"{TEMP_PREFIX}*"):
        pid = d.name[len(TEMP_PREFIX):].split("-", 1)[0]
        alive = False
        if pid.isdigit():
            try:
                os.kill(int(pid), 0)
                alive = True
            except ProcessLookupError:
                pass
            except PermissionError:
                alive = True
        if not alive and d.is_dir():
            shutil.rmtree(d, ignore_errors=True)


def clean_filename(raw: str | None) -> str:
    """Browser-supplied names are untrusted: keep only a plain file name, no paths or control characters."""
    name = (raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r"[\x00-\x1f\x7f<>:\"|?*]", "_", name).strip(" .")
    return name[:180] or "file"


def _hostname(value: str) -> str:
    if value.startswith("["):  # [::1]:8765
        return value.split("]")[0] + "]"
    return value.split(":")[0]


def create_app(engine: Engine | None = None, save_dir: Path | None = None, opener=open_in_file_manager) -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES
    app.config["MAX_FORM_MEMORY_SIZE"] = 16 * 1024 * 1024
    app.config["MAX_FORM_PARTS"] = 10_000

    saved_dir = Path(save_dir) if save_dir else default_output_dir()
    jobs: dict[str, Job] = {}
    state = {"engine": engine}
    engine_lock = threading.Lock()
    process_lock = threading.Lock()  # spaCy pipelines are not thread-safe: process one file at a time
    tmp_root = Path(tempfile.mkdtemp(prefix=f"{TEMP_PREFIX}{os.getpid()}-"))

    def get_engine() -> Engine:
        with engine_lock:
            if state["engine"] is None:
                state["engine"] = Engine(use_ner=True)
            return state["engine"]

    def cleanup() -> None:
        shutil.rmtree(tmp_root, ignore_errors=True)

    atexit.register(cleanup)

    # ------------------------------------------------------------------ guards

    @app.before_request
    def guard():
        if _hostname(request.host) not in ALLOWED_HOSTNAMES:  # blocks DNS-rebinding
            abort(403)
        origin = request.headers.get("Origin")
        if origin and request.method not in ("GET", "HEAD"):
            if (urlparse(origin).hostname or "") not in {h.strip("[]") for h in ALLOWED_HOSTNAMES}:
                abort(403)  # blocks cross-site requests from other web pages

    @app.after_request
    def headers(resp: Response):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        )
        return resp

    # ------------------------------------------------------------------ helpers

    def get_job(job_id: str) -> Job:
        job = jobs.get(job_id)
        if job is None:
            abort(404)
        return job

    def entry_json(job: Job, e: Entry) -> dict:
        r = e.result
        return {
            "id": e.id,
            "name": e.name,
            "status": r.status,
            "output_name": e.output_name,
            # a resume with a number of its own, or a file whose names were replaced by [CANDIDATE N]
            "linked": bool(e.src_path and job.linker.number_for_file(e.src_path) is not None)
            or any("CANDIDATE" in f.placeholder.upper() for f in r.findings),
            "counts": r.counts(),
            "notes": r.notes,
            "kept": [
                {
                    "category": f.category,
                    "original": f.original,
                    "location": f.location,
                    "reason": f.detector,
                    "reason_text": REASON_TEXT.get(f.detector, f.detector),
                }
                for f in r.kept
            ],
            "findings": [
                {
                    "category": f.category,
                    "original": f.original,
                    "location": f.location,
                    "placeholder": f.placeholder,
                    "detector": f.detector,
                }
                for f in r.findings
            ],
        }

    def job_policy(job: Job) -> Policy:
        """Rules file (re-read each time, so edits apply) plus this session's decisions."""
        allow = [p for p, action, _c in job.rules.values() if action == "allow"]
        force = [(p, c) for p, action, c in job.rules.values() if action == "anonymize"]
        return Policy.load().derive(allow=allow, force=force)

    def release(job: Job, entry: Entry) -> None:
        """Take back the numbered copy this session saved for ``entry`` so its number counts as free again."""
        if entry.assigned:
            (saved_dir / entry.assigned).unlink(missing_ok=True)
            (job.out_dir / entry.assigned).unlink(missing_ok=True)
            entry.assigned = None

    def process_entry(job: Job, entry: Entry) -> None:
        """Run one file and save the result as candidateN in the anonymized files folder.

        Everything happens under one lock so two uploads can never be handed the same number. Nothing is
        remembered about a file's number: a re-run takes back its own earlier copy and the number is chosen again from
        the file names in the saved folder (a workbook keeps its ``anonymized_<name>`` name).
        """

        def namer(_src: Path, ext: str) -> Path:
            if uses_anonymized_name(ext):  # a workbook: anonymized_<its own name>, kept across re-runs
                if not entry.assigned or not entry.assigned.lower().endswith(ext.lower()) or not entry.assigned.startswith("anonymized_"):
                    others = {e.assigned.lower() for e in job.entries if e is not entry and e.assigned}
                    entry.assigned = anonymized_path(saved_dir, entry.src_path, ext, others).name
                return job.out_dir / entry.assigned
            # the number comes from the file names in the saved folder right now (plus the numbers a link has reserved)
            entry.assigned = candidate_name(next_number(used_numbers(saved_dir) | job.linker.reserved_numbers), ext)
            return job.out_dir / entry.assigned

        with process_lock:
            if entry.assigned and not uses_anonymized_name(Path(entry.assigned).suffix):
                release(job, entry)  # a numbered copy is chosen again from the folder's file names, never from memory
            elif entry.assigned and not (saved_dir / entry.assigned).exists():
                entry.assigned = None  # a workbook whose saved copy was deleted: nothing to replace
            previous = entry.assigned
            results = run(
                [entry.src_path], out_dir=job.out_dir, engine=get_engine().with_policy(job_policy(job)), namer=namer,
                linker=job.linker,
            )
            entry.result = results[0] if results else FileResult(str(entry.src_path), status="skipped", notes=["not processed"])
            entry.out_path = Path(entry.result.output) if entry.result.output and Path(entry.result.output).exists() else None
            if entry.out_path:
                saved_dir.mkdir(parents=True, exist_ok=True)
                if previous is None and not uses_anonymized_name(entry.out_path.suffix) and job.linker.number_for_file(entry.src_path) is None:
                    twin = find_duplicate(entry.out_path, saved_dir, exclude={entry.out_path.name})
                    if twin is not None:  # the same document as an earlier one: take over its number and replace it
                        renamed = job.out_dir / twin.name
                        os.replace(entry.out_path, renamed)
                        entry.out_path = renamed
                        entry.result.output = str(renamed)
                        entry.result.notes = [*entry.result.notes, f"same document as {twin.name}: replaced it instead of saving a duplicate"]
                shutil.copy2(entry.out_path, saved_dir / entry.out_path.name)
                if previous and previous != entry.out_path.name:  # a link gave this file a new number: drop the old copy
                    (saved_dir / previous).unlink(missing_ok=True)
                    (job.out_dir / previous).unlink(missing_ok=True)
                entry.assigned = entry.out_path.name
                for other in job.entries:  # a name belongs to one file (its old holder's copy was deleted and the number reused)
                    if other is not entry and other.assigned == entry.assigned:
                        other.assigned = None
            else:
                entry.assigned = None  # nothing was produced: do not hold on to a number

    def relink(job: Job) -> bool:
        """Recompute which resumes and spreadsheets of this session share a candidate. In memory only. True if it changed."""
        files = [e.src_path for e in job.entries if e.src_path is not None and e.src_path.exists() and registry.handler_for(e.src_path.suffix)]
        mine = {n for e in job.entries if e.assigned and not uses_anonymized_name(Path(e.assigned).suffix)
                and (n := number_of(Path(e.assigned))) is not None}  # copies this session saved: about to be replaced
        new = CandidateLinker()
        with process_lock:  # detection uses the spaCy pipeline
            engine_plain = get_engine().with_policy(job_policy(job)).with_linker(None)
            new.plan(files, engine_plain, saved_dir, set(), cache=job.link_cache, ignore=mine)
        changed = new.state_id() != job.linker.state_id()
        job.linker = new
        return changed

    def rerunnable(e: Entry) -> bool:
        return e.src_path is not None and e.src_path.exists() and e.result.status in ("anonymized", "clean")

    def rerun(job: Job, first: Entry | None = None) -> int:
        """Redo every processed file (a link or a rule changed what they should look like); ``first`` is always run."""
        todo = [e for e in job.entries if e is first or rerunnable(e)]
        for e in todo:  # take back this session's own numbered copies first, so no new file lands on an old one
            if e.assigned and not uses_anonymized_name(Path(e.assigned).suffix):
                release(job, e)
        for e in todo:
            process_entry(job, e)
        return len(todo)

    def add_entry(job: Job, name: str, store) -> tuple[Entry, str]:
        """Store a file in the job's private folder (``store(path)`` writes it), process it and register it.

        A workbook with the same name again is the same workbook (they are updated in place, not renamed): it replaces
        the earlier upload, its saved copy is rewritten under the same name, and an identical file is left alone.
        Any other file with the same name is a different file (two candidates can both call theirs ``resume.docx``) and
        is added next to it, unless it is byte for byte the same file, which is left alone instead of being copied.
        Returns the entry and ``"new"``, ``"updated"`` or ``"unchanged"``.
        """
        same_name = [e for e in job.entries if e.name.lower() == name.lower() and e.src_path is not None]
        existing = next(iter(same_name), None) if uses_anonymized_name("." + name.rpartition(".")[2]) else None
        if existing is None and same_name:  # not a workbook: only a byte-identical file is "the same file again"
            probe = same_name[0].src_path.with_name(f".new-{same_name[0].src_path.name}")
            store(probe)
            twin = next((e for e in same_name if e.src_path.exists() and filecmp.cmp(probe, e.src_path, shallow=False)), None)
            if twin is not None:
                probe.unlink(missing_ok=True)
                return twin, "unchanged"
            stored_probe = probe  # a different file with the same name: it is added below under a numbered name
        else:
            stored_probe = None
        if existing is not None:
            fresh = existing.src_path.with_name(f".new-{existing.src_path.name}")
            store(fresh)
            if existing.src_path.exists() and filecmp.cmp(fresh, existing.src_path, shallow=False):
                fresh.unlink(missing_ok=True)
                return existing, "unchanged"
            os.replace(fresh, existing.src_path)
            job.link_cache.pop(existing.src_path, None)  # what was learned from the old contents is out of date
            job.link_cache.pop((existing.src_path, "roles"), None)
            if relink(job):
                rerun(job, first=existing)
            else:
                process_entry(job, existing)
            return existing, "updated"
        base, dot, ext = name.rpartition(".")
        n = 1
        stored = name
        while stored.lower() in job.used_names:
            n += 1
            stored = f"{base} ({n}).{ext}" if dot else f"{name} ({n})"
        job.used_names.add(stored.lower())
        path = job.in_dir / stored
        if stored_probe is not None:
            os.replace(stored_probe, path)  # already written while checking for an identical file
        else:
            store(path)
        entry = Entry(id=len(job.entries), name=name, result=FileResult(str(path), status="skipped"), src_path=path)
        job.entries.append(entry)
        if not job.cleared and registry.handler_for(path.suffix):
            with process_lock:  # the session's first file: whatever an earlier run saved is deleted, numbering starts afresh
                start_fresh(saved_dir, [default_input_dir()] if default_input_dir() else [])
            job.cleared = True
        if relink(job):  # a new file can complete a link (or break one): everything else is redone to match
            rerun(job, first=entry)
        else:
            process_entry(job, entry)
        return entry, "new"

    def reset_job(job: Job) -> None:
        """Start the session over, as a brand-new run: forget every file, link and number (the decisions you made in
        the session stay). The saved folder's old Word and Excel files are deleted when the first file is saved afterwards (see ``start_fresh``)."""
        for folder in (job.in_dir, job.out_dir):
            for p in folder.iterdir():
                if p.is_file() or p.is_symlink():
                    p.unlink(missing_ok=True)
        job.entries.clear()
        job.used_names.clear()
        job.link_cache.clear()
        job.linker = CandidateLinker()
        job.cleared = False

    def new_job() -> Job:
        while len(jobs) >= MAX_JOBS:  # bound disk use: evict the oldest session
            oldest = next(iter(jobs))
            shutil.rmtree(jobs.pop(oldest).root, ignore_errors=True)
        job_id = secrets.token_urlsafe(16)
        root = tmp_root / job_id
        (root / "in").mkdir(parents=True)
        (root / "out").mkdir()
        job = Job(job_id, root)
        jobs[job_id] = job
        return job

    # ------------------------------------------------------------------ pages

    @app.get("/")
    def index():
        return send_from_directory(STATIC_DIR, "index.html")

    @app.get("/static/<path:name>")
    def static_files(name: str):
        return send_from_directory(STATIC_DIR, name)

    # ------------------------------------------------------------------ API

    @app.get("/api/info")
    def info():
        return jsonify(
            extensions=registry.supported_extensions(),
            unsupported=registry.UNSUPPORTED,
            rules_file=str(default_rules_path()),
            saved_dir=str(saved_dir),
            input_dir=str(default_input_dir()) if default_input_dir() else None,
            reasons=REASON_TEXT,
        )

    @app.post("/api/jobs")
    def create_job():
        return jsonify(job=new_job().id)

    @app.post("/api/jobs/<job_id>/files")
    def upload(job_id: str):
        job = get_job(job_id)
        uploads = request.files.getlist("files")
        if not uploads:
            abort(400, "no files in request")
        added = []
        for up in uploads:
            name = clean_filename(up.filename)
            entry, _how = add_entry(job, name, lambda path, up=up: up.save(path))
            added.append(entry_json(job, entry))
        return jsonify(files=added, all=[entry_json(job, e) for e in job.entries])

    @app.post("/api/jobs/<job_id>/from-input-folder")
    def from_input_folder(job_id: str):
        """Anonymize every supported file in the configured input folder (the path comes from the settings file,
        never from the browser). Files already inside the output folder are skipped."""
        job = get_job(job_id)
        source = default_input_dir()
        if source is None:
            abort(400, "PII_ANONYMIZER_INPUT is not set in the settings file")
        if not source.is_dir():
            abort(400, f"input folder not found: {source}")
        found, skipped = discover([source], skip_dir=saved_dir)
        with process_lock:  # every click is a new run over the folder as it is now
            reset_job(job)
        added = []
        for path in found:
            entry, _how = add_entry(job, clean_filename(path.name), lambda dst, path=path: shutil.copyfile(path, dst))
            added.append(entry_json(job, entry))
        return jsonify(files=added, all=[entry_json(job, e) for e in job.entries], found=len(found), skipped=len(skipped), input_dir=str(source))

    @app.get("/api/jobs/<job_id>")
    def job_state(job_id: str):
        job = get_job(job_id)
        return jsonify(job=job.id, files=[entry_json(job, e) for e in job.entries])

    @app.post("/api/jobs/<job_id>/rules")
    def add_rules(job_id: str):
        """Save decisions. Body: ``{"rules": [{"phrase", "action": "allow"|"anonymize", "category"}, ...]}``.

        ``allow`` = never anonymize this text: it is added to the allowlist file. ``anonymize`` = anonymize it: this applies to
        this session only and is never written anywhere (an allowlist entry for it is removed). Every file is re-run
        once, so choosing many items costs the same as choosing one. With ``"rerun": false`` the files are not re-run
        here: the response lists them (``pending_files``) and the page re-runs them one at a time through
        ``POST /api/jobs/<id>/files/<n>/rerun`` so it can show real progress.
        """
        job = get_job(job_id)
        body = request.get_json(silent=True) or {}
        raw = body.get("rules")
        if raw is None and "phrase" in body:  # single-rule form
            raw = [body]
        if not isinstance(raw, list) or not raw or len(raw) > 1000:
            abort(400, "invalid rules")
        rules: list[tuple[str, str, str]] = []
        for item in raw:
            if not isinstance(item, dict):
                abort(400, "invalid rules")
            phrase = " ".join(str(item.get("phrase", "")).split())
            action, category = item.get("action"), item.get("category", "NAME")
            if not phrase or len(phrase) > 200 or not phrase_key(phrase) or action not in ("allow", "anonymize") or category not in PLACEHOLDERS:
                abort(400, "invalid rule")
            rules.append((phrase, action, category))
        saved = False
        if body.get("remember", True):
            try:
                save_rules(default_rules_path(), rules)
                saved = True
            except (ValueError, OSError) as exc:
                abort(400, f"could not save rules: {exc}")
        for phrase, action, category in rules:
            job.rules[phrase_key(phrase)] = (phrase, action, category)  # in memory only; gone with the session
        job.link_cache.clear()  # the decisions change what counts as a name, so look at every file again
        relink(job)
        defer = body.get("rerun") is False
        updated = 0 if defer else rerun(job)  # re-run everything once so every file reflects the decisions
        return jsonify(
            job=job.id, saved=saved, count=len(rules), allowed=sum(1 for r in rules if r[1] == "allow"),
            pending_files=[e.id for e in job.entries if rerunnable(e)] if defer else [],
            session_only=sum(1 for r in rules if r[1] == "anonymize"), updated=updated, rules_file=str(default_rules_path()),
            saved_dir=str(saved_dir), files=[entry_json(job, e) for e in job.entries],
        )

    @app.post("/api/jobs/<job_id>/files/<int:file_id>/rerun")
    def rerun_file(job_id: str, file_id: int):
        """Re-check one file with the session's current decisions (the page calls this once per file to show progress)."""
        job = get_job(job_id)
        if not 0 <= file_id < len(job.entries):
            abort(404)
        entry = job.entries[file_id]
        if not rerunnable(entry):
            abort(400, "this file cannot be re-checked")
        process_entry(job, entry)
        return jsonify(file=entry_json(job, entry))

    @app.post("/api/open-folder")
    def open_folder():
        """Show the anonymized files folder in Finder / Explorer (the path is fixed server-side, never from the browser)."""
        opener(saved_dir)
        return jsonify(ok=True, path=str(saved_dir))

    @app.post("/api/jobs/<job_id>/files/<int:file_id>/reveal")
    def reveal_file(job_id: str, file_id: int):
        job = get_job(job_id)
        if not 0 <= file_id < len(job.entries) or job.entries[file_id].out_path is None:
            abort(404)
        opener(saved_dir, saved_dir / job.entries[file_id].out_path.name)
        return jsonify(ok=True)

    @app.get("/api/jobs/<job_id>/files/<int:file_id>/download")
    def download_file(job_id: str, file_id: int):
        job = get_job(job_id)
        if not 0 <= file_id < len(job.entries) or job.entries[file_id].out_path is None:
            abort(404)
        e = job.entries[file_id]
        return send_file(e.out_path, as_attachment=True, download_name=e.output_name)

    @app.get("/api/jobs/<job_id>/download.zip")
    def download_zip(job_id: str):
        job = get_job(job_id)
        files = [e for e in job.entries if e.out_path and e.out_path.exists()]
        if not files:
            abort(404)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            seen: set[str] = set()
            for e in files:
                if e.output_name not in seen:  # two uploads of the same document share one saved file
                    seen.add(e.output_name)
                    z.write(e.out_path, e.output_name)
        buf.seek(0)
        return send_file(buf, as_attachment=True, download_name="anonymized-files.zip", mimetype="application/zip")

    @app.delete("/api/jobs/<job_id>")
    @app.post("/api/jobs/<job_id>/discard")  # used by navigator.sendBeacon when the tab closes or reloads
    def delete_job(job_id: str):
        job = jobs.pop(job_id, None)
        if job:
            shutil.rmtree(job.root, ignore_errors=True)
        return jsonify(ok=True)

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def http_error(err):
        return jsonify(error=getattr(err, "description", str(err))), getattr(err, "code", 500)

    return app
