"""``pii-anonymizer-gui``: start the local web app and open it in the browser."""

from __future__ import annotations

import argparse
import logging
import socket
import threading
import webbrowser

from ..engine import Engine
from .app import create_app, purge_stale_sessions

HOST = "127.0.0.1"  # never exposed to the network


def _free_port(preferred: int) -> int:
    for port in range(preferred, preferred + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex((HOST, port)) != 0:
                return port
    raise SystemExit(f"no free port found near {preferred}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pii-anonymizer-gui", description="Local web GUI for the PII anonymizer.")
    ap.add_argument("--port", type=int, default=8765, help="preferred port (default 8765; next free one is used)")
    ap.add_argument("--no-browser", action="store_true", help="do not open a browser tab automatically")
    ap.add_argument("--no-ner", action="store_true", help="skip spaCy NER (faster start, weaker name detection)")
    args = ap.parse_args(argv)

    print("Loading name models (one-time, a few seconds)...")
    engine = Engine(use_ner=not args.no_ner)
    app = create_app(engine)
    port = _free_port(args.port)
    url = f"http://{HOST}:{port}/"

    purge_stale_sessions()
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    print(f"PII Anonymizer GUI running at {url}  (local only; press Ctrl+C to quit)")
    if not args.no_browser:
        threading.Timer(0.8, webbrowser.open, args=(url,)).start()
    app.run(host=HOST, port=port, threaded=True, debug=False, use_reloader=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
