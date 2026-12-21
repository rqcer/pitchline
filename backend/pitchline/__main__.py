"""Run the Pitchline server:  python -m pitchline [--port 8765] [--data DIR] [--open]"""

from __future__ import annotations

import argparse
import logging
import os
import socket
import sys
import threading
import webbrowser
from pathlib import Path


def port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def main(argv=None):
    ap = argparse.ArgumentParser(prog="pitchline")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PITCHLINE_PORT", 8765)))
    ap.add_argument("--data", default=None, help="data folder (default: ~/Library/Application Support/Pitchline/data)")
    ap.add_argument("--web", default=None, help="folder with the web UI")
    ap.add_argument("--open", action="store_true", help="open the UI in your browser")
    ap.add_argument("--log-level", default="info")
    args = ap.parse_args(argv)

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print("Pitchline only listens on this computer (127.0.0.1).", file=sys.stderr)
        args.host = "127.0.0.1"

    logging.basicConfig(level=getattr(logging, args.log_level.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    # Set model cache locations before anything imports torch / huggingface_hub.
    from .config import Paths

    paths = Paths(args.data)
    web_dir = Path(args.web) if args.web else Path(__file__).resolve().parents[2] / "web"

    if not port_free(args.host, args.port):
        print(f"PORT_IN_USE {args.port}", file=sys.stderr, flush=True)
        sys.exit(3)

    import uvicorn

    from .server import cleanup_uploads, create_app

    cleanup_uploads(paths)
    app = create_app(paths, web_dir, args.port)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"PITCHLINE_READY {url}", flush=True)
    if args.open:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
