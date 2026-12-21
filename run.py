#!/usr/bin/env python3
"""Start Pitchline in your browser: set up the audio engine the first time, then run it.

On Windows, double-click run.cmd, or run:  py run.py
It also works on macOS and Linux (on a Mac, the desktop app or ./run.sh do the same).

The first run creates a Python environment in .venv and installs backend/requirements.txt. That takes a few
minutes and about 1.5 GB, or about 4 GB with an NVIDIA graphics card, which gets PyTorch's CUDA build so the
engine can use it. Later runs start in seconds. Setup runs again only when requirements.txt changes.

Options (anything else goes to the engine, for example --port 8790):
  --cpu             don't install the NVIDIA (CUDA) build of PyTorch, even with an NVIDIA card
  --reinstall       set the environment up again
  --no-browser      don't open your browser
  --dry-run         show what would happen and change nothing
  --engine-python   run the engine with this Python instead of .venv, and skip setup

PITCHLINE_TORCH_INDEX picks another CUDA build of PyTorch (default: the cu132 index below).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"
REQS = BACKEND / "requirements.txt"
VENV = ROOT / ".venv"
STAMP_NAME = ".pitchline-requirements"
MIN_PYTHON = (3, 13)  # librosa 1.1 in requirements.txt needs Python 3.13 or newer
# PyTorch's NVIDIA builds live on their own index. cu132 has torch 2.15.0 for Windows and Linux.
DEFAULT_TORCH_INDEX = "https://download.pytorch.org/whl/cu132"
CORE_IMPORTS = "import torch, demucs, torchcrepe, fastapi, pedalboard"
DEFAULT_PORT = 8765


def venv_python(venv: Path = VENV, os_name: str = os.name) -> Path:
    """The environment's own Python: Scripts\\python.exe on Windows, bin/python elsewhere."""
    return venv / "Scripts" / "python.exe" if os_name == "nt" else venv / "bin" / "python"


def pinned(name: str, reqs: Path = REQS) -> str | None:
    """The exact version requirements.txt pins for a package ('torch' -> '2.15.0'), or None."""
    for line in reqs.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line.lower().startswith(name.lower() + "=="):
            return line.split("==", 1)[1].strip()
    return None


def has_nvidia_gpu() -> bool:
    """True when the NVIDIA driver's nvidia-smi lists a graphics card."""
    smi = shutil.which("nvidia-smi")
    if not smi:
        return False
    try:
        out = subprocess.run([smi, "-L"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return out.lstrip().startswith("GPU")


def torch_variant(platform: str, cpu: bool, nvidia: bool, index: str) -> str:
    """Which PyTorch to install: 'default' (from PyPI: Apple's GPU on a Mac, the processor elsewhere) or the URL
    of a CUDA index for an NVIDIA card."""
    if cpu or platform == "darwin" or not nvidia:
        return "default"
    return index


def cuda_requirement(version: str, index: str) -> str:
    """torch==2.15.0+cu132 for the cu132 index. Naming the CUDA build replaces a processor-only torch 2.15.0
    that pip would otherwise keep."""
    tag = re.search(r"(cu\d+|rocm[\d.]+)/?$", index)
    return f"torch=={version}+{tag.group(1)}" if tag else f"torch=={version}"


def stamp_text(reqs: Path, variant: str) -> str:
    """What the environment was set up from: requirements.txt's hash and the PyTorch build."""
    return hashlib.sha256(reqs.read_bytes()).hexdigest() + " " + variant


def setup_steps(base_python: Path, venv: Path, variant: str, torch_version: str | None, fresh: bool,
                os_name: str = os.name) -> list[tuple[list[str], bool, str]]:
    """The setup commands in order, each as (command, optional, what it does)."""
    vpy = str(venv_python(venv, os_name))
    steps: list[tuple[list[str], bool, str]] = []
    if fresh:
        steps.append(([str(base_python), "-m", "venv", "--clear", str(venv)], False,
                      "Creating a private Python environment in .venv"))
    steps.append(([vpy, "-m", "pip", "install", "--disable-pip-version-check", "--upgrade", "pip"], False,
                  "Updating pip"))
    if variant != "default" and torch_version:
        # Before requirements.txt, which then finds torch==X already met by X+cuNNN and keeps it.
        steps.append(([vpy, "-m", "pip", "install", "--disable-pip-version-check",
                       cuda_requirement(torch_version, variant), "--index-url", variant], True,
                      "Installing PyTorch for your NVIDIA graphics card (about 3 GB, so this can take a while)"))
    steps.append(([vpy, "-m", "pip", "install", "--disable-pip-version-check", "-r", str(REQS)], False,
                  "Installing the audio engine's packages"))
    return steps


def works(cmd: list[str]) -> bool:
    try:
        return subprocess.run(cmd, capture_output=True, timeout=300).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def engine_port(engine_args: list[str]) -> int:
    for i, a in enumerate(engine_args):
        try:
            if a == "--port" and i + 1 < len(engine_args):
                return int(engine_args[i + 1])
            if a.startswith("--port="):
                return int(a.split("=", 1)[1])
        except ValueError:
            break
    try:
        return int(os.environ.get("PITCHLINE_PORT", DEFAULT_PORT))
    except ValueError:
        return DEFAULT_PORT


def ensure_environment(args) -> Path | None:
    """Set .venv up if it is missing, broken or older than requirements.txt. Returns its Python, or None."""
    vpy = venv_python()
    index = os.environ.get("PITCHLINE_TORCH_INDEX") or DEFAULT_TORCH_INDEX
    variant = torch_variant(sys.platform, args.cpu, has_nvidia_gpu(), index)
    want = stamp_text(REQS, variant)
    stamp = VENV / STAMP_NAME
    have = stamp.read_text(encoding="utf-8").strip() if stamp.is_file() else ""
    if not args.reinstall and have == want and works([str(vpy), "-c", CORE_IMPORTS]):
        return vpy

    fresh = args.reinstall or not works([str(vpy), "-c", "import sys"])  # --reinstall starts from scratch
    print("Setting up Pitchline's audio engine. This happens once and takes a few minutes.", flush=True)
    cuda_failed = False
    for cmd, optional, label in setup_steps(Path(sys.executable), VENV, variant, pinned("torch"), fresh):
        print(f"- {label}", flush=True)
        if args.dry_run:
            print("    " + subprocess.list2cmdline(cmd), flush=True)
            continue
        if subprocess.call(cmd) != 0:
            if optional:
                cuda_failed = True
                print("  Couldn't install PyTorch's NVIDIA build, so the engine will use the processor instead.\n"
                      "  To try again later, start Pitchline with --reinstall.", flush=True)
                continue
            print("\nSetup stopped because the step above failed. Check your internet connection and the "
                  "messages above, then try again.", file=sys.stderr)
            return None
    if args.dry_run:
        return vpy
    if not works([str(vpy), "-c", CORE_IMPORTS]):
        print("\nThe audio engine's packages still don't load. Run again with --reinstall to start over.",
              file=sys.stderr)
        return None
    stamp.write_text(want + "\n", encoding="utf-8")
    if variant != "default" and not cuda_failed:
        if works([str(vpy), "-c", "import torch, sys; sys.exit(0 if torch.cuda.is_available() else 1)"]):
            print("The engine will use your NVIDIA graphics card.", flush=True)
        else:
            print("PyTorch can't reach your NVIDIA card (its driver may be too old for CUDA 13.2), so the engine "
                  "will use the processor. Updating the driver and running with --reinstall may fix it.",
                  flush=True)
    return vpy


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="run.py", description="Start Pitchline in your browser.")
    ap.add_argument("--cpu", action="store_true", help="don't install PyTorch's NVIDIA (CUDA) build")
    ap.add_argument("--reinstall", action="store_true", help="set the Python environment up again")
    ap.add_argument("--no-browser", action="store_true", help="don't open your browser")
    ap.add_argument("--dry-run", action="store_true", help="show what would happen and change nothing")
    ap.add_argument("--engine-python", metavar="PATH", help="use this Python for the engine and skip setup")
    args, engine_args = ap.parse_known_args(argv)

    if args.engine_python:
        py = Path(args.engine_python)
    else:
        if sys.version_info < MIN_PYTHON:
            need = ".".join(map(str, MIN_PYTHON))
            print(f"Pitchline needs Python {need} or newer, and this is Python {sys.version.split()[0]}.\n"
                  "Install the latest Python from https://www.python.org/downloads/ and start Pitchline again.",
                  file=sys.stderr)
            return 1
        py = ensure_environment(args)
        if py is None:
            return 1

    if not shutil.which("ffmpeg"):
        how = "winget install Gyan.FFmpeg" if os.name == "nt" else "brew install ffmpeg"
        print(f"Note: FFmpeg isn't installed, so MP3 and M4A files may not open. To install it: {how}", flush=True)

    env = dict(os.environ)
    env["PYTHONPATH"] = str(BACKEND) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"  # the engine's files are UTF-8; Windows would otherwise use its code page
    cmd = [str(py), "-m", "pitchline", *([] if args.no_browser else ["--open"]), *engine_args]
    if args.dry_run:
        print("Would start the engine: " + subprocess.list2cmdline(cmd))
        return 0

    port = engine_port(engine_args)
    print(f"Starting Pitchline at http://127.0.0.1:{port}/  (press Ctrl+C here to stop it)", flush=True)
    try:
        proc = subprocess.Popen(cmd, env=env, cwd=str(ROOT))
    except OSError as e:
        print(f"Couldn't start the engine: {e}", file=sys.stderr)
        return 1
    stopped = False
    while True:
        try:
            code = proc.wait()
            break
        except KeyboardInterrupt:  # Ctrl+C reaches the engine too; wait while it shuts down
            stopped = True
    if code == 3:
        print(f"Pitchline is already running. Open http://127.0.0.1:{port}/ or close the other copy first.",
              file=sys.stderr)
    return 0 if stopped else code


if __name__ == "__main__":
    sys.exit(main())
