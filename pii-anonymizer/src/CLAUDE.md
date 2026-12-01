# src/

`pii_anonymizer/` layout:
- `detectors/patterns.py` regexes for email/phone/LinkedIn; `detectors/names.py` name logic and word lists
  (`NOT_NAMES`, cue regexes); `detectors/ner.py` optional spaCy backend (runs per line).
- `engine.py` combines detectors, merges overlapping spans, learns document-wide names (`prepare`).
- `extractors/` one handler per format. A handler turns a file into `Unit`s (text + location + `apply`), then calls
  `base.process_units`. `ooxml.py` is shared by docx, pptx and xlsx (`xlsx_handler.py` edits the zip/XML directly, no spreadsheet library, so everything not anonymized survives byte for byte; it needs openpyxl only in tests); `docx_out.py` writes the clean docx for converted formats (pdf, txt/md). Add a format by adding a handler and registering it
  in `registry.py`.
- `data/*.txt` generated name lists; do not edit by hand, rebuild with `scripts/build_name_lists.py`.
- `web/` local GUI: `app.py` (Flask API: create job, upload files, findings JSON, downloads), `server.py` (launcher),
  `static/` (index.html, style.css, app.js). It reuses `cli.run`, so CLI and GUI behave identically.
- `linking.py` in-memory `CandidateLinker` (also numbers spreadsheet-only candidates and recruiters from their column headers, see `xlsx_handler.role_names`): pass-0 dry run finds names shared by spreadsheets and resumes, reserves a
  candidate number per linked resume, and `Engine.relabel` turns matching NAME spans into `[CANDIDATE N]`. `cli.run`
  builds it (or the GUI `Job` does, re-planning on every upload with a per-job cache); nothing is stored on disk.
- `policy.py` exclusions (bundled lists, org shapes) + allowlist (the rules file is allowlist-only; session-only anonymize choices live in memory); used by `Engine`.
- `report.py` on-screen summary only (never writes files); `cli.py` argument handling and file discovery.

Keep detectors pure (text in, spans out) so they stay unit-testable without any document.
