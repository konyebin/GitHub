import io
import threading
import wave
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .config import (
    MAX_TEXT_CHARS,
    MODEL_CONFIG_PATH,
    MODEL_PATH,
    STATIC_DIR,
    VOICE_NAME,
)

MISSING_MODEL_HINT = (
    "Voice model not found. Run: .venv/bin/python scripts/download_voice.py"
)


class SpeakRequest(BaseModel):
    text: str


class VoiceEngine:
    def __init__(self) -> None:
        self._voice = None
        self._lock = threading.Lock()

    @property
    def loaded(self) -> bool:
        return self._voice is not None

    def load(self) -> None:
        if not (MODEL_PATH.exists() and MODEL_CONFIG_PATH.exists()):
            return
        from piper import PiperVoice

        self._voice = PiperVoice.load(MODEL_PATH, config_path=MODEL_CONFIG_PATH)

    def synthesize(self, text: str) -> bytes:
        buffer = io.BytesIO()
        with self._lock, wave.open(buffer, "wb") as wav_file:
            self._voice.synthesize_wav(text, wav_file)
        return buffer.getvalue()


engine = VoiceEngine()


@asynccontextmanager
async def lifespan(_: FastAPI):
    engine.load()
    yield


app = FastAPI(title="tts-local", lifespan=lifespan)


@app.get("/api/health")
def health() -> dict:
    return {
        "status": "ok" if engine.loaded else "model_missing",
        "voice": VOICE_NAME,
        "model_loaded": engine.loaded,
        "max_chars": MAX_TEXT_CHARS,
    }


@app.post("/api/speak")
def speak(request: SpeakRequest) -> Response:
    text = request.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Text must not be empty.")
    if len(text) > MAX_TEXT_CHARS:
        raise HTTPException(
            status_code=413,
            detail=f"Text is too long ({len(text)} characters, max {MAX_TEXT_CHARS}).",
        )
    if not engine.loaded:
        raise HTTPException(status_code=503, detail=MISSING_MODEL_HINT)

    audio = engine.synthesize(text)
    return Response(content=audio, media_type="audio/wav")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
