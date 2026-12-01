# pii-redactor

Local, offline PII redactor (emails, phone numbers, LinkedIn, first/last names) for docx, pptx, xlsx, pdf, txt/md.
Inherits the workspace root `~/Documents/GitHub/CLAUDE.md`.

## Stack and run
- Python **3.13** venv at `.venv` (spaCy deps do not build on 3.14). Deps: python-docx, python-pptx, pymupdf (pinned `<2`: 2.x drags in onnxruntime), spaCy, Flask.
- spaCy models are installed separately: `en_core_web_md`, `xx_ent_wiki_sm`.
- CLI: `.venv/bin/pii-redactor <paths> [--dry-run] [--show-values] [-o DIR]`.
- GUI: `.venv/bin/pii-redactor-gui` (Flask on 127.0.0.1 only; opens the browser). Backend `src/pii_redactor/web/app.py`,
  front end in `web/static/` (plain JS, strict CSP: no inline scripts, insert document text with `textContent` only).
- Tests: `.venv/bin/python -m pytest -q`.
- Rebuild name lists: `.venv/bin/python scripts/build_name_lists.py` (dev extra `names-dataset`).

## Conventions that are easy to miss
- Output goes to `redacted files/`: outputs are named `candidateN.<ext>` (workbooks: `redacted_<original name>.xlsx`, see `base.redacted_path`, original name kept as is; re-running an updated workbook replaces its `redacted_` copy (GUI: the input-folder button calls `reset_job` first, so every click is a brand-new run; for hand uploads `add_entry` swaps a same-named workbook's upload and re-runs it; identical re-uploads of any file are ignored; a deleted saved copy simply frees its number), only same-named sources in one run get ` (2)`; inputs starting `redacted_` are skipped) (lowest free N, see `base.candidate_path`; each CLI run (`run(fresh=True)`, `--keep-old` opts out) and each GUI session's first file / input-folder click first deletes every `.docx`/`.xlsx` (and `candidateN.pptx`) in the configured redacted folder (`cli.start_fresh` -> `base.wipe_folder`: also inside subfolders, which themselves stay; no `~$` lock files, links never followed; a `-o` folder only loses `candidateN` copies via `clear_resume_copies`; dry runs delete too; not with `--in-place`; skipped if an input lives in the folder); numbers are never remembered: the CLI and the GUI both read only the file names in the output folder; a GUI re-run first takes back the session's own numbered copy (`release`) and picks again, linked numbers are planned from the folder names too); docx/pptx/xlsx are edited in place; pdf/txt/md are converted to a fresh docx (`extractors/docx_out.py`, handler attr `output_extension`); never copy anything from the source file into those outputs except redacted text (see `paths.py`; `--in-place` for next to the original); inputs ending in `__` are skipped. Never modify originals.
- **De-duplication** (`extractors/dedupe.py`): a new `candidateN` (not linked, not a workbook) with the same type, size within 5% and identical first five real sentences as a saved one overwrites it and keeps its number; run in `cli.run` and the GUI's `process_entry`. Never compare originals (they are not kept).
- **Candidate linking** (`linking.py`): when a run/session holds a spreadsheet and other files, a person whose exact name
  (same words and order; case, accents, separators ignored; 2+ words) is in a spreadsheet and is a resume's own name (its
  filename or the first full name in its body) gets one number: the resume is saved as `candidateN` and the name becomes
  `[CANDIDATE N]` (`Span.label`) in both. The name -> number table is in memory only (`CandidateLinker`, per CLI run or
  per GUI `Job`), never written or logged: that is how it stays within the "never persist what was removed" rule. Pass 0
  is a dry run of every handler (`handler.process(src, None, engine)`); do not add persistence to the linker. `--no-link`
  turns it off. A name that matches two resumes is not linked. `resume`/`cv` words in a filename are ignored for matching and
  kept on the output (`candidateN_resume.docx`; `base.TAG_WORDS`, and `is_redacted_output` knows them). A bare first/last
  name is resolved by an *owner*: the file's candidate for a resume, the row's candidate for a spreadsheet row
  (`Unit.owner`, `Engine.relabel/owner_words`; shared strings used on such a row are copied inline so rows can differ).
- **Spreadsheet-only candidates and recruiters** (`xlsx_handler.role_names`, `CandidateLinker._number_sheet_people`): cells under a `Full name`/`Candidate`/`Applicant` header are forced to NAME and numbered `[CANDIDATE N]` even without a resume (numbers reserved in `taken` / `linker.sheet_numbers` so no `candidateN` file reuses them; not persisted, so they can differ between runs); cells under a `Recruiter` header become `[RECRUITER N]` by first appearance. `--no-link` turns both off.
- Everything must work offline. Never add network calls; `tests/test_offline.py` enforces this.
- **Never persist what was removed**: no report/log files, no always-redact rules in the rules file (it is an allowlist only), console prints no original values unless `--show-values`. Don't add logging of findings. `*__.*` outputs are git-ignored. Use only fake PII in tests.
- Bias is toward over-redaction. When a change reduces recall, add a test for what it must still catch.
- Detection flow: regex detectors -> name detector (dict + NER + cues + known + chain) -> `engine.merge_spans`
  (priority LINKEDIN > EMAIL > PHONE > NAME) -> handler `Unit.apply`.
- python-pptx caches `target_ref`; hyperlink edits must clear it (see `ooxml.hyperlink_units`).
- GUI guards (Host/Origin checks, filename cleaning, per-session temp dir) are covered by `tests/test_web.py`; keep them when touching `web/app.py`.
- `policy.py` owns exclusions and user rules; `Engine.detect_full` returns `(spans, omissions)`; kept rows travel as `Finding(status="kept")` and end up in `FileResult.kept`. Bundled lists in `data/` are generated by `scripts/build_exclusion_lists.py` (network once; Wikidata is rate-limited to ~1 query/min). Tests must not touch the real rules file: `tests/conftest.py` sets `PII_REDACTOR_RULES`.
