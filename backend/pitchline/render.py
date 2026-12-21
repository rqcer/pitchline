"""Key change and practice-speed renders of the separated stems (Rubber Band via pedalboard)."""

from __future__ import annotations

import threading
from pathlib import Path

from .audio_io import read_audio, write_flac

STEMS = ("instrumental", "vocals")
MAX_SHIFT = 7
SPEEDS = (0.5, 0.6, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95, 1.0)
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def normalize(shift, speed) -> tuple[int, float]:
    shift = max(-MAX_SHIFT, min(MAX_SHIFT, int(round(float(shift)))))
    speed = float(speed)
    speed = min(SPEEDS, key=lambda s: abs(s - speed))
    return shift, speed


def variant_path(song_dir: Path, stem: str, shift: int, speed: float) -> Path:
    if shift == 0 and speed == 1.0:
        return song_dir / f"{stem}.flac"
    return song_dir / "renders" / f"{stem}_s{shift:+d}_r{int(round(speed * 100))}.flac"


def render(song_dir: Path, stem: str, shift: int, speed: float) -> Path:
    if stem not in STEMS:
        raise ValueError("unknown stem")
    shift, speed = normalize(shift, speed)
    out = variant_path(song_dir, stem, shift, speed)
    if out.exists():
        return out
    with _locks_guard:
        lock = _locks.setdefault(str(out), threading.Lock())
    with lock:
        if out.exists():
            return out
        from pedalboard import time_stretch

        audio, sr = read_audio(song_dir / f"{stem}.flac")
        y = time_stretch(audio, sr, stretch_factor=speed, pitch_shift_in_semitones=float(shift),
                         high_quality=True, preserve_formants=(stem == "vocals"))
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.stem + ".tmp.flac")
        write_flac(tmp, y, sr)
        tmp.replace(out)
        _prune(out.parent)
    return out


def _prune(folder: Path, keep: int = 12):
    files = sorted(folder.glob("*.flac"), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in files[keep:]:
        try:
            p.unlink()
        except OSError:
            pass
