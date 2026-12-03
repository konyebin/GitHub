# tts-local

A local text-to-voice web app with a single fixed voice. Text is converted to speech on your machine by the [Piper](https://github.com/OHF-Voice/piper1-gpl) neural TTS engine. Nothing leaves your computer after the one-time voice download.

## Quickstart

```bash
cd tts-local
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python scripts/download_voice.py     # one-time, about 60 MB
.venv/bin/uvicorn src.app:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000, type some text, and press Speak. You can play the result in the page or download it as a WAV file.

## Changing the voice

The voice is a single constant, `VOICE_NAME`, in `src/config.py`. Pick another name from the [Piper voice list](https://huggingface.co/rhasspy/piper-voices), then re-run `scripts/download_voice.py`.

## Tests

```bash
.venv/bin/python -m pytest tests
```
