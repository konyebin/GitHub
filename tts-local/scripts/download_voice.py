"""Download the single Piper voice used by the app into models/."""

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import MODEL_CONFIG_PATH, MODEL_PATH, MODELS_DIR, VOICE_NAME  # noqa: E402


def main() -> int:
    if MODEL_PATH.exists() and MODEL_CONFIG_PATH.exists():
        print(f"Voice '{VOICE_NAME}' already present in {MODELS_DIR}")
        return 0

    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Downloading voice '{VOICE_NAME}' to {MODELS_DIR} ...")
    result = subprocess.run(
        [sys.executable, "-m", "piper.download_voices", "--download-dir", str(MODELS_DIR), VOICE_NAME]
    )
    if result.returncode != 0 or not MODEL_PATH.exists():
        print("Download failed.", file=sys.stderr)
        return 1
    print("Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
