# tests/

- Framework: pytest (`pythonpath = src` in `pyproject.toml`). Run `.venv/bin/python -m pytest -q`.
- `conftest.py` builds fixture docx/pptx/pdf files on the fly from **fake PII** (`FAKE_PII` list). Add any new fake
  string to that list so round-trip tests assert it never survives.
- `test_formats.py` re-opens each anonymized file (and raw zip XML) to prove the originals' PII is gone.
- `test_names.py` and `test_patterns.py` are pure-text detector tests: add a case for every false negative or
  false positive you fix.
- `test_offline.py` blocks sockets for a full run; keep it passing.
- `test_web.py` drives the Flask app with its test client (upload, findings, downloads, bad input, Host/Origin guards).
- `test_exclusions.py` covers schools/brands/places, the allowlist-only rules file and session-only anonymize choices, the rules file, CLI flags and the GUI decision endpoint.
