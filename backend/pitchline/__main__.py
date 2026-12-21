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
        if os.name != "nt":  # on Windows SO_REUSEADDR lets a second program bind a port that is in use
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def utf8_relaunch_cmd(os_name: str | None = None, utf8_mode: int | None = None, env=None,
                      executable: str | None = None, orig_argv: list[str] | None = None) -> list[str] | None:
    """On Windows, Python reads and writes text in the locale's code page unless UTF-8 mode is on, which garbles
    or crashes on accented lyrics and titles (the engine's files are UTF-8). Returns the command that restarts
    this process in UTF-8 mode, or None when no restart is needed. run.py turns UTF-8 mode on already."""
    os_name = os.name if os_name is None else os_name
    utf8_mode = sys.flags.utf8_mode if utf8_mode is None else utf8_mode
    env = os.environ if env is None else env
    orig_argv = getattr(sys, "orig_argv", None) if orig_argv is None else orig_argv
    if os_name != "nt" or utf8_mode or env.get("PITCHLINE_UTF8_RELAUNCHED") == "1" or not orig_argv:
        return None
    return [executable or sys.executable, "-X", "utf8", *orig_argv[1:]]


def main(argv=None):
    if argv is None:
        cmd = utf8_relaunch_cmd()
        if cmd:
            import subprocess

            proc = subprocess.Popen(cmd, env={**os.environ, "PYTHONUTF8": "1", "PITCHLINE_UTF8_RELAUNCHED": "1"})
            while True:
                try:
                    sys.exit(proc.wait())
                except KeyboardInterrupt:  # Ctrl+C reaches both processes; the engine shuts itself down
                    continue

    ap = argparse.ArgumentParser(prog="pitchline")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PITCHLINE_PORT", 8765)))
    ap.add_argument("--data", default=None, help="data folder (default: ~/Library/Application Support/Pitchline/data "
                                                  "on a Mac, %%LOCALAPPDATA%%\\Pitchline\\data on Windows)")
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
