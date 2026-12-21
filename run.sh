#!/bin/bash
# Run Pitchline in your web browser (no desktop app needed).
# First run creates a Python environment in .venv (a few minutes, ~1.5 GB).
set -e
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"
if [ ! -x .venv/bin/python ] || ! .venv/bin/python -c "import torch, demucs, torchcrepe, fastapi" 2>/dev/null; then
  echo "Setting up Pitchline's audio engine (one time)…"
  "$PY" -m venv .venv
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -r backend/requirements.txt
fi
export PYTHONPATH="$PWD/backend"
exec .venv/bin/python -m pitchline --open "$@"
