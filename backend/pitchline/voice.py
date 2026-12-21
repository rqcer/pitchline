"""Your own pitch, measured precisely after a take from its recording.

The live tracker (web/js/audio/yin.js) must answer within milliseconds. After the take there is
time for a much stronger model: CREPE 'full' on the recorded voice, decoded with Viterbi (no
octave flips inside a phrase) and read off with a weighted average of the bins around the path
(about 2-3 cents precise; torchcrepe's own decoder snaps to 20-cent bins and adds random dither,
which is too coarse to judge intonation).

Frames are computed at the exact centres of the song's 10 ms frames, so the line lands on the
same timeline (latency-compensated, any practice speed) as the live line it replaces.

A different tracker can be dropped in: anything with the `Tracker` signature in TRACKERS.
"""

from __future__ import annotations

import copy
import threading
from pathlib import Path
from typing import Callable, Protocol

import numpy as np

from .audio_io import resample

HOP_S = 0.01
SR = 16000
WIN = 1024
# Saved recordings keep the whole audible band (to 20 kHz), so "Hear your take" sounds like your
# voice, not a duller copy of it. Older takes saved at 22.05 kHz still play: the page decodes any rate.
AUDIO_SR = 44100


class Tracker(Protocol):
    """frames (T, 1024) at 16 kHz, normalised -> activations (T, 360) on CREPE's 20-cent bins."""

    def __call__(self, frames: np.ndarray, device: str,
                 progress: Callable[[float], None] | None = None) -> np.ndarray: ...


# ---- CREPE full, as 1-D convolutions ------------------------------------------------------------
# torchcrepe runs its (k, 1) Conv2d layers through a slow path on Apple GPUs; the same weights as
# Conv1d give identical outputs (max diff 4e-7) about 2.3x faster (0.12x realtime on MPS).
_models: dict = {}
_lock = threading.Lock()


def _crepe1d(device: str):
    import torch
    import torch.nn.functional as F
    import torchcrepe

    with _lock:
        if device in _models:
            return _models[device]
        torchcrepe.load.model("cpu", "full")
        src = torchcrepe.infer.model.eval()

        class Crepe1d(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.convs = torch.nn.ModuleList()
                for i in range(1, 7):
                    c2, bn = getattr(src, f"conv{i}"), getattr(src, f"conv{i}_BN")
                    c1 = torch.nn.Conv1d(c2.in_channels, c2.out_channels, c2.kernel_size[0], c2.stride[0])
                    c1.weight.data = c2.weight.data[..., 0].clone()
                    c1.bias.data = c2.bias.data.clone()
                    self.convs.append(c1)
                    scale = bn.weight.data / torch.sqrt(bn.running_var + bn.eps)
                    self.register_buffer(f"s{i}", scale[None, :, None].clone())
                    self.register_buffer(f"b{i}", (bn.bias.data - bn.running_mean * scale)[None, :, None].clone())
                self.classifier = copy.deepcopy(src.classifier)

            def forward(self, x):
                x = x[:, None, :]
                for i, conv in enumerate(self.convs, 1):
                    x = F.pad(x, (254, 254) if i == 1 else (31, 32))
                    x = F.relu(conv(x)) * getattr(self, f"s{i}") + getattr(self, f"b{i}")
                    x = F.max_pool1d(x, 2, 2)
                return torch.sigmoid(self.classifier(x.permute(0, 2, 1).reshape(x.shape[0], -1)))

        m = Crepe1d().eval().to(device)
        _models[device] = m
        return m


def crepe_full(frames: np.ndarray, device: str, progress=None) -> np.ndarray:
    import torch

    model = _crepe1d(device)
    out = np.zeros((len(frames), 360), dtype=np.float32)
    batch = 1024
    with torch.no_grad():
        for s in range(0, len(frames), batch):
            x = torch.from_numpy(frames[s:s + batch]).to(device)
            out[s:s + batch] = model(x).cpu().numpy()
            if progress:
                progress(min(1.0, (s + batch) / max(1, len(frames))))
    return out


TRACKERS: dict[str, Tracker] = {"crepe_full": crepe_full}


def pick_device(pref: str = "auto") -> str:
    from .separation import pick_device as pick

    return pick(pref)


# ---- decoding -----------------------------------------------------------------------------------
def _bin_cents():
    return 20.0 * np.arange(360) + 1997.3794084376191  # torchcrepe's bin centres (cents above 10 Hz)


def _transition():
    # CREPE's: a pitch moves at most 11 bins (220 cents) per 10 ms inside a phrase.
    xx, yy = np.meshgrid(range(360), range(360))
    t = np.maximum(12 - abs(xx - yy), 0).astype(np.float64)
    return t / t.sum(axis=1, keepdims=True)


def decode(act: np.ndarray, fmin: float = 55.0, fmax: float = 1400.0):
    """Viterbi path through one phrase's activations, refined to sub-bin precision.

    Returns (midi, periodicity) per frame."""
    import librosa

    cents_of = _bin_cents()
    hz = 10.0 * 2 ** (cents_of / 1200.0)
    allowed = (hz >= fmin) & (hz <= fmax)
    a = np.where(allowed[None, :], act, 0.0)
    obs = a / np.maximum(a.sum(axis=1, keepdims=True), 1e-9)
    path = librosa.sequence.viterbi(obs.T.astype(np.float64), _transition())
    # Weighted average of the 9 bins around the path bin (the original CREPE's local average).
    idx = np.clip(path[:, None] + np.arange(-4, 5)[None, :], 0, 359)
    w = np.take_along_axis(a, idx, axis=1)
    cents = (w * cents_of[idx]).sum(axis=1) / np.maximum(w.sum(axis=1), 1e-9)
    midi = 69.0 + (cents - 1200.0 * np.log2(440.0 / 10.0)) / 100.0
    return midi, act[np.arange(len(path)), path]


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    m = np.concatenate([[False], np.asarray(mask, dtype=bool), [False]])
    d = np.diff(m.astype(np.int8))
    return list(zip(np.flatnonzero(d == 1).tolist(), np.flatnonzero(d == -1).tolist()))


def analyze(x: np.ndarray, sr: int, i0: int, i1: int, offset: float = 0.0, speed: float = 1.0,
            vocal_range: dict | None = None, device: str = "auto", tracker: str = "crepe_full",
            progress: Callable[[float], None] | None = None) -> dict:
    """Pitch line of a recorded take on song frames [i0, i1).

    x: mono recording; its first sample sits at `offset` seconds on the played (buffer) timeline,
    which runs at `speed` x song time. Returns {midi (NaN = not singing), conf, rms_db}."""
    x16 = resample(np.asarray(x, dtype=np.float32), sr, SR)
    pad = np.pad(x16, (WIN // 2, WIN // 2 + 1))
    n = max(0, i1 - i0)
    centres = np.round((np.arange(i0, i1) * HOP_S / speed - offset) * SR).astype(np.int64)
    ok = (centres >= 0) & (centres < len(x16))
    frames = np.zeros((n, WIN), dtype=np.float32)
    if ok.any():
        frames[ok] = pad[centres[ok, None] + np.arange(WIN)[None, :]]
    # Level of each frame's middle 40 ms; the voice gate is relative to this take (mic gain varies).
    mid = frames[:, WIN // 2 - 320: WIN // 2 + 320]
    rms_db = 10 * np.log10(np.mean(mid.astype(np.float64) ** 2, axis=1) + 1e-12)
    rms_db[~ok] = -120.0
    live = rms_db[ok]
    peak = float(np.percentile(live, 97)) if live.size else -20.0
    floor = float(np.percentile(live, 10)) if live.size else -90.0
    # Quiet bits (and music leaking from headphones) stay unvoiced: well above the room's noise
    # and within 35 dB of your loudest singing.
    gate = max(peak - 35.0, floor + 8.0, -65.0)
    active = ok & (rms_db > gate)
    midi = np.full(n, np.nan)
    conf = np.zeros(n)
    sel = np.flatnonzero(active)
    if sel.size:
        fr = frames[sel]
        fr = fr - fr.mean(axis=1, keepdims=True)
        fr = fr / np.maximum(fr.std(axis=1, keepdims=True), 1e-10)
        dev = pick_device(device)
        run = TRACKERS[tracker]
        try:
            act = run(fr.astype(np.float32), dev, progress)
        except Exception:  # noqa: BLE001 - the GPU path can fail; the CPU always works
            if dev == "cpu":
                raise
            act = run(fr.astype(np.float32), "cpu", progress)
        full = np.zeros((n, 360), dtype=np.float32)
        full[sel] = act
        fmin, fmax = 55.0, 1400.0
        if vocal_range and vocal_range.get("low") is not None and vocal_range.get("high") is not None:
            # A generous octave beyond your measured range either way: rules out only readings
            # no voice of yours makes.
            fmin = max(fmin, 440.0 * 2 ** ((vocal_range["low"] - 12 - 69) / 12))
            fmax = min(fmax, 440.0 * 2 ** ((vocal_range["high"] + 12 - 69) / 12))
        for s, e in _runs(active):  # each phrase decoded on its own: a new phrase may start anywhere
            m, p = decode(full[s:e], fmin, fmax)
            midi[s:e], conf[s:e] = m, p
    voiced = active & (conf >= 0.5)
    # Hold through tiny dips (a consonant, a crack), drop blips too short to be a sung note.
    for s, e in _runs(~voiced):
        if 0 < s and e < n and e - s <= 3 and active[s:e].all():
            voiced[s:e] = True
    for s, e in _runs(voiced):
        if e - s < 4:
            voiced[s:e] = False
    midi[~voiced] = np.nan
    return {"midi": midi, "conf": conf, "rms_db": rms_db, "gate_db": gate}


def align_lag(refined: np.ndarray, live: np.ndarray, max_lag: int = 12) -> tuple[int, float, float]:
    """Frames the live line trails the refined one by: the lag where the two lines differ least
    (any octave), counting frames voiced in only one of them as a miss.

    Returns (lag, agreement at that lag, agreement at 0), agreement = share of frames voiced in both
    whose pitch is within half a semitone."""
    def pair(lag):
        a = refined[max(0, -lag): len(refined) - max(0, lag)]
        b = live[max(0, lag): len(live) - max(0, -lag)]
        va, vb = ~np.isnan(a), ~np.isnan(b)
        both = va & vb
        if both.sum() < 50:
            return 9.0, 0.0
        d = a[both] - b[both]
        d = np.abs(d - 12 * np.round(d / 12))
        cost = (np.minimum(d, 1.0).sum() + (va ^ vb).sum()) / max(1, (va | vb).sum())
        return float(cost), float(np.mean(d < 0.5))

    res = {lag: pair(lag) for lag in range(-max_lag, max_lag + 1)}
    best = min(res, key=lambda k: (res[k][0], abs(k)))
    return best, res[best][1], res[0][1]


def held_summary(analysis: dict, take: dict, adlib: np.ndarray | None = None) -> dict | None:
    """Per-held-note drift, vibrato and loudness slope of a take (heldnotes.py), measured on the
    re-measured line just saved in take["user_refined"]. Stored as take["held"]; None if there is nothing
    to say. Never raises: a failed fit must not cost the take its re-measure."""
    from . import heldnotes
    try:
        return heldnotes.held_for_take(analysis, take, adlib)
    except Exception:  # noqa: BLE001
        return None


# ---- saved recordings ---------------------------------------------------------------------------
def save_recording(path: Path, x: np.ndarray, sr: int) -> dict:
    """Mono 16-bit FLAC at 44.1 kHz (lossless, about 6-10 MB for a 3-4 minute take).

    A recording made below 44.1 kHz keeps its own rate: upsampling adds no detail, only bytes."""
    import soundfile as sf

    out_sr = min(int(sr), AUDIO_SR)
    y = resample(np.asarray(x, dtype=np.float32), sr, out_sr)
    peak = float(np.max(np.abs(y))) if y.size else 0.0
    if peak > 0.999:
        y = y * (0.999 / peak)
    tmp = path.with_name(path.name + ".tmp")
    sf.write(str(tmp), y, out_sr, format="FLAC", subtype="PCM_16")
    tmp.replace(path)
    return {"sr": out_sr, "duration": round(len(y) / out_sr, 3), "bytes": path.stat().st_size}


def prune_recordings(take_dir: Path, keep: int) -> list[str]:
    """Keep the recordings of your last `keep` takes of a song plus your best full take.

    Returns the take ids whose recordings were removed."""
    import json

    if keep is None or keep < 0:
        return []
    takes = []
    for p in take_dir.glob("*.flac"):
        if "." in p.stem:  # <take>.tuned*.flac (selftune.py): goes with its recording, below
            if not (take_dir / f"{p.stem.split('.')[0]}.flac").exists():
                p.unlink(missing_ok=True)
            continue
        try:
            t = json.loads((take_dir / f"{p.stem}.json").read_text())
        except (OSError, ValueError):
            t = {}
        takes.append((p, t))
    takes.sort(key=lambda pt: pt[1].get("created") or 0, reverse=True)
    full = [pt for pt in takes if pt[1].get("mode") != "loop" and pt[1].get("overall") is not None]
    best = max(full, key=lambda pt: pt[1]["overall"])[0] if full else None
    removed = []
    for k, (p, _t) in enumerate(takes):
        if k >= keep and p != best:
            p.unlink(missing_ok=True)
            for q in take_dir.glob(f"{p.stem}.tuned*.flac"):
                q.unlink(missing_ok=True)
            removed.append(p.stem)
    return removed
