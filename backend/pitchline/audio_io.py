"""Audio decoding / encoding helpers.

Decoding prefers the ffmpeg CLI (handles mp3, m4a/aac, alac, flac, ogg, opus, wav, ...),
falls back to soundfile and sphn when ffmpeg is missing.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import numpy as np
import soundfile as sf

AUDIO_EXTENSIONS = {".mp3", ".m4a", ".aac", ".flac", ".wav", ".aif", ".aiff", ".ogg", ".opus",
                    ".wma", ".alac", ".mp4", ".webm"}

_FFMPEG_CANDIDATES = ["/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg",
                      "/opt/local/bin/ffmpeg"]


def find_ffmpeg() -> str | None:
    path = shutil.which("ffmpeg")
    if path:
        return path
    for cand in _FFMPEG_CANDIDATES:
        if os.path.exists(cand):
            return cand
    return None


def resample(x: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    """Resample (channels, n) or (n,) float audio."""
    if sr_in == sr_out:
        return x.astype(np.float32, copy=False)
    import soxr

    if x.ndim == 1:
        return soxr.resample(x, sr_in, sr_out).astype(np.float32)
    return soxr.resample(x.T, sr_in, sr_out).T.astype(np.float32).copy()


def _fit_channels(x: np.ndarray, channels: int) -> np.ndarray:
    if x.shape[0] == channels:
        return x
    if channels == 1:
        return x.mean(axis=0, keepdims=True)
    if x.shape[0] == 1:
        return np.repeat(x, channels, axis=0)
    return x[:channels]


def decode(path: str | Path, sr: int = 44100, channels: int = 2) -> np.ndarray:
    """Decode any audio file to float32 array shaped (channels, samples) at `sr`."""
    path = str(path)
    errors = []
    ffmpeg = find_ffmpeg()
    if ffmpeg:
        cmd = [ffmpeg, "-nostdin", "-v", "error", "-i", path, "-map", "0:a:0", "-f", "f32le",
               "-acodec", "pcm_f32le", "-ac", str(channels), "-ar", str(sr), "-"]
        try:
            proc = subprocess.run(cmd, capture_output=True, check=True, timeout=600)
            data = np.frombuffer(proc.stdout, dtype=np.float32)
            if data.size >= channels * sr * 0.5:
                return data.reshape(-1, channels).T.copy()
            errors.append("ffmpeg: decoded audio is empty or too short")
        except subprocess.CalledProcessError as exc:
            errors.append("ffmpeg: " + exc.stderr.decode("utf-8", "replace").strip()[-300:])
        except subprocess.TimeoutExpired:
            errors.append("ffmpeg: timed out")
    try:
        data, file_sr = sf.read(path, dtype="float32", always_2d=True)
        return _fit_channels(resample(data.T, file_sr, sr), channels)
    except Exception as exc:  # noqa: BLE001 - try the next decoder
        errors.append(f"soundfile: {exc}")
    try:
        import sphn

        data, file_sr = sphn.read(path)
        data = np.asarray(data, dtype=np.float32)
        if data.ndim == 1:
            data = data[None]
        return _fit_channels(resample(data, int(file_sr), sr), channels)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"sphn: {exc}")
    hint = "" if ffmpeg else " Installing ffmpeg (brew install ffmpeg) adds support for more formats."
    raise RuntimeError("Could not decode audio file. " + " | ".join(errors) + hint)


def write_flac(path: str | Path, audio: np.ndarray, sr: int):
    """Write (channels, n) float audio as 16-bit FLAC (lossless, no encoder delay)."""
    audio = np.asarray(audio, dtype=np.float32)
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if peak > 0.999:  # avoid clipping after separation
        audio = audio * (0.999 / peak)
    data = audio.T if audio.ndim == 2 else audio
    sf.write(str(path), data, sr, format="FLAC", subtype="PCM_16")


def read_audio(path: str | Path) -> tuple[np.ndarray, int]:
    data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    return data.T.copy(), sr


def frame_rms_db(x: np.ndarray, sr: int, hop_s: float = 0.01, win_s: float = 0.04) -> np.ndarray:
    """RMS level in dBFS per hop for a mono signal, centered frames."""
    hop = int(round(sr * hop_s))
    win = int(round(sr * win_s))
    n_frames = 1 + len(x) // hop
    pad = np.pad(x.astype(np.float64), (win // 2, win // 2 + hop))
    sq = np.concatenate([[0.0], np.cumsum(pad * pad)])
    starts = np.arange(n_frames) * hop
    ends = np.minimum(starts + win, len(pad))
    energy = (sq[ends] - sq[starts]) / np.maximum(1, ends - starts)
    return (10.0 * np.log10(energy + 1e-12)).astype(np.float32)
