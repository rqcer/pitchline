"""Paths and persisted settings."""

from __future__ import annotations

import copy
import json
import os
import sys
import threading
from pathlib import Path

from . import APP_NAME


def default_home() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    if sys.platform == "win32":  # %LOCALAPPDATA%\Pitchline: big, machine-local files (models, stems) don't roam
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / APP_NAME
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / APP_NAME.lower()


class Paths:
    """All on-disk locations. Created on first use."""

    def __init__(self, data_dir: str | Path | None = None):
        data = data_dir or os.environ.get("PITCHLINE_DATA") or (default_home() / "data")
        self.data = Path(data).expanduser().resolve()
        self.songs = self.data / "songs"
        self.uploads = self.data / "uploads"
        self.cache = self.data / "cache"
        self.models = Path(os.environ.get("PITCHLINE_MODELS") or (self.data / "models")).expanduser()
        for p in (self.data, self.songs, self.uploads, self.cache, self.models):
            p.mkdir(parents=True, exist_ok=True)
        configure_model_cache(self.models)

    def song_dir(self, song_id: str) -> Path:
        return self.songs / song_id


def configure_model_cache(models_dir: str | Path):
    """Keep downloaded model weights inside the app's own folder (not ~/.cache).

    Must run before torch / huggingface_hub are imported.
    """
    models_dir = Path(models_dir)
    os.environ["HF_HOME"] = str(models_dir / "huggingface")
    os.environ["HF_HUB_CACHE"] = str(models_dir / "huggingface" / "hub")
    os.environ["TORCH_HOME"] = str(models_dir / "torch")
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")


DEFAULT_SETTINGS: dict = {
    # Spotify app Client ID (PKCE flow, no secret needed). Created at developer.spotify.com.
    "spotify_client_id": "",
    # Folders scanned for audio files that match your Spotify songs.
    "music_folders": [str(Path.home() / "Music")],
    # "mel_roformer_kim" = best vocal split (Mel-Band RoFormer), "htdemucs_ft" = good, "htdemucs" = fast.
    "separation_model": "mel_roformer_kim",
    # Experimental: take the melody from the lead singer (RoFormer karaoke model), so separate backing
    # singers aren't scored. Off by default: on songs where the singer stacks their own voice it can
    # pick the wrong layer (Why, Love To Lay), though it helps with separate backing singers (BLUE).
    "lead_vocals": False,
    # "auto" picks Apple GPU (mps) when available.
    "device": "auto",
    # Extra input+output latency compensation in ms, measured by the calibration tool.
    "latency_ms": None,
    # Score the note regardless of octave (lets low voices sing high songs an octave down).
    "octave_flexible": True,
    # Practice defaults.
    "guide_volume": 0.25,
    "instrumental_volume": 0.9,
    # Where Pitchline's sound plays (None = the Mac's default output); the name helps find it again.
    "output_device_id": None,
    "output_device_label": None,
    # Hearing yourself while you sing. "jack": headphones in the mic's own jack (the K670 has one), which
    # plays your dry voice with no delay, so Pitchline adds only a soft echo. "app": Pitchline plays
    # your voice (monitor_volume, 0 = off) plus the echo. monitor_reverb is the echo amount.
    "monitor_mode": "jack",
    "monitor_volume": 0.0,
    "monitor_reverb": 0.3,
    # Automatically start analysing liked songs that have a matching local file.
    "auto_prepare_matches": False,
    # Your comfortable singing range as MIDI notes {"low": 48, "high": 67}, from the range test.
    "vocal_range": None,
    # Recordings of your takes kept per song (plus your best full take); 0 = don't keep any.
    "take_audio_keep": 20,
    # Hearing yourself through the Mac's headphone jack with a few ms of delay (monitor.py, a CoreAudio helper).
    # Change it through PUT /api/monitor, which also starts and stops it. output/input "" = the Mac's headphone
    # jack / the default mic; frames = IO buffer size (32, 64 or 128).
    "native_monitor": {"on": False, "level": 0.8, "echo": 0.25, "frames": 16, "output": "", "input": ""},
}


class Settings:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._data = copy.deepcopy(DEFAULT_SETTINGS)
        if path.exists():
            try:
                saved = json.loads(path.read_text())
                if isinstance(saved, dict):
                    self._data.update({k: v for k, v in saved.items() if k in DEFAULT_SETTINGS})
            except (OSError, ValueError):
                pass

    def get(self, key, default=None):
        with self._lock:
            return copy.deepcopy(self._data.get(key, default))

    def all(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._data)

    def update(self, values: dict) -> dict:
        with self._lock:
            for k, v in values.items():
                if k in DEFAULT_SETTINGS:
                    self._data[k] = v
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, indent=2))
            tmp.replace(self.path)
            return copy.deepcopy(self._data)


def write_json_atomic(path: Path, data, indent=None):
    # One temp file per writer: two threads saving the same file at once (a hand fix while a background
    # update finishes) must not trip over each other's half-written temp file. Last replace wins.
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, indent=indent, separators=None if indent else (",", ":")))
    tmp.replace(path)
