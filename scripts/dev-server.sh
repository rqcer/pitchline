#!/bin/bash
# Development server: keeps test data inside the project folder (.devdata/appdata).
cd "$(dirname "$0")/.."
export PITCHLINE_DATA="$PWD/.devdata/appdata"
export PYTHONPATH="$PWD/backend"
export PITCHLINE_DEV_DIR="$PWD/.devdata/testsong"
exec .venv/bin/python -m pitchline --port "${PORT:-8765}" "$@"
