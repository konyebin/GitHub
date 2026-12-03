# tts-local

Local-only text-to-speech webapp with one fixed voice. FastAPI backend runs the Piper neural TTS model (ONNX, offline) and serves a vanilla HTML/JS page.

## Stack
Python 3.12+ venv at `tts-local/.venv`, FastAPI, uvicorn, `piper-tts` (pinned in `requirements.txt`). No frontend build step.

## Run
```bash
cd tts-local
.venv/bin/python scripts/download_voice.py
.venv/bin/uvicorn src.app:app --host 127.0.0.1 --port 8000
```

## Test
`.venv/bin/python -m pytest tests` (the real synthesis test is skipped if the voice is not downloaded).

## Conventions and gotchas
- The voice name lives only in `src/config.py` (`VOICE_NAME`). Models are downloaded to `models/`, which is gitignored.
- The server binds to `127.0.0.1` only. Do not expose it publicly: there is no auth or rate limiting.
- Input is capped at `MAX_TEXT_CHARS` (see `src/config.py`).
- This project has its own venv. It is separate from the root Python 3.14 venv and the `wxops` Python 3.13 venv.
- On a bare Ubuntu image, `python3 -m venv` needs the `python3-venv` apt package.
