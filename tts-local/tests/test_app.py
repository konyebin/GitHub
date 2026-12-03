import io
import sys
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.app import app  # noqa: E402
from src.config import MAX_TEXT_CHARS, MODEL_CONFIG_PATH, MODEL_PATH  # noqa: E402

model_available = MODEL_PATH.exists() and MODEL_CONFIG_PATH.exists()


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


def test_health_reports_model_state(client):
    body = client.get("/api/health").json()
    assert body["model_loaded"] is model_available
    assert body["max_chars"] == MAX_TEXT_CHARS


def test_index_page_served(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "Text to Voice" in response.text


def test_empty_text_rejected(client):
    assert client.post("/api/speak", json={"text": "   "}).status_code == 400


def test_oversize_text_rejected(client):
    response = client.post("/api/speak", json={"text": "a" * (MAX_TEXT_CHARS + 1)})
    assert response.status_code == 413


def test_missing_text_field_rejected(client):
    assert client.post("/api/speak", json={}).status_code == 422


@pytest.mark.skipif(not model_available, reason="voice model not downloaded")
def test_speak_returns_valid_wav(client):
    response = client.post("/api/speak", json={"text": "Hello from a local voice."})
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    assert response.content[:4] == b"RIFF"
    with wave.open(io.BytesIO(response.content)) as wav_file:
        assert wav_file.getnframes() > 0
        assert wav_file.getnchannels() == 1
