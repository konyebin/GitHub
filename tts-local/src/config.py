from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

VOICE_NAME = "en_US-lessac-medium"
MODELS_DIR = ROOT / "models"
MODEL_PATH = MODELS_DIR / f"{VOICE_NAME}.onnx"
MODEL_CONFIG_PATH = MODELS_DIR / f"{VOICE_NAME}.onnx.json"

STATIC_DIR = Path(__file__).resolve().parent / "static"

MAX_TEXT_CHARS = 5000
