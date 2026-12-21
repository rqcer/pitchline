"""Hear yourself in tune: your own take, with each sung note moved onto the melody.

Why: people imitate recordings of their own singing more accurately than recordings of other
singers, and the gain is largest for less accurate singers; it survives a neutral timbre and a
transposition, so it comes from the pitch-time pattern being your own (Pfordresher & Mantell 2014,
"Singing with yourself", Cognitive Psychology 70, 31-57). A guide in your own voice that lands every
note is the closest thing we can give you to that.

How: TD-PSOLA, driven by the take's CREPE-full pitch line (`user_refined`, voice.py).
- The sung line is cut into notes, each matched to the melody note it was aiming at: a left-to-right
  Viterbi over the nearby melody notes that weighs pitch closeness (any octave) against time.
  Boundaries therefore fall where your pitch actually moved, not where the original singer's did.
- Each sung note's centre (median of its middle half) moves onto its target, in the octave you sang
  it, with the take's key change applied. Only the centre moves: vibrato, scoops, slides and the
  little drifts inside a note stay yours.
- The correction changes between notes with a ~50 ms raised-cosine glide, centred where your pitch
  was moving anyway, so the change hides inside your own transition.
- Unvoiced sound (consonants, breaths, silence) is copied sample for sample. The output has exactly
  the recording's length and timing, so it plays in sync with the original take and the song.
- Notes more than CAP_SEMIS (3 semitones) from every octave of their target are left as sung: at that
  distance it's almost always a different melody choice, an ad-lib or a misread note rather than a
  note sung out of tune, and moving a voice that far by PSOLA starts to sound processed.

Why PSOLA (Rubber Band per note with crossfades was also tried; numbers in the selftune report):
PSOLA can change the pitch smoothly inside a voiced stretch, keeps the formants for small shifts,
needs no crossfade between two differently shifted copies (which beat against each other), and runs
in well under a second per take on the CPU. Rubber Band still moves the finished take to another key
or speed for the practice page (render_variant), as render.py does for the song's vocal.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

VERSION = 1
HOP = 0.01
CAP_SEMIS = 3.0          # notes further than this from their target are left as sung
MIN_NOTE_FRAMES = 6      # a sung "note" shorter than 60 ms is a transition: it gets its neighbours' correction
TOL_FRAMES = 20          # melody notes within 200 ms of a sung stretch can claim it
GLIDE_FRAMES = 5         # ~50 ms raised-cosine glide between two notes' corrections
STEADY = 0.0             # share of a long note's slow drift taken out as well (0 = centre only)
STEADY_MIN_FRAMES = 30   # only notes of 300 ms or more drift
EDGE_S = 0.012           # handover between the original and the shifted voice at each end of a voiced stretch
DIP_DB = 24.0            # a frame this far below its stretch's loud part is a gap, not singing: copied


def fold(d):
    """Semitone difference to the nearest octave, in [-6, 6]."""
    return d - 12.0 * np.round(np.asarray(d, dtype=np.float64) / 12.0)


def _runs(mask) -> list[tuple[int, int]]:
    m = np.concatenate([[False], np.asarray(mask, dtype=bool), [False]])
    d = np.diff(m.astype(np.int8))
    return list(zip(np.flatnonzero(d == 1).tolist(), np.flatnonzero(d == -1).tolist()))


# ---- files --------------------------------------------------------------------------------------
def tuned_path(take_json: Path) -> Path:
    return take_json.with_name(f"{take_json.stem}.tuned.flac")


def variant_path(take_json: Path, dshift: int, stretch: float) -> Path:
    return take_json.with_name(f"{take_json.stem}.tuned_s{dshift:+d}_r{int(round(stretch * 1000))}.flac")


def remove_tuned(take_dir: Path, take_id: str) -> int:
    """Delete a take's tuned renders (the take or its recording went away, or the recording changed)."""
    n = 0
    for p in take_dir.glob(f"{take_id}.tuned*.flac"):
        p.unlink(missing_ok=True)
        n += 1
    return n


# ---- what to correct ----------------------------------------------------------------------------
def targets(analysis: dict, shift: int = 0) -> np.ndarray:
    """Melody notes as rows (start s, end s, target MIDI): the same target the scorer uses."""
    tune = (analysis.get("tuning_cents") or 0) / 100.0
    rows = [(float(nt["s"]), float(nt["e"]), float(nt["n"]) + shift + tune)
            for nt in analysis.get("notes") or [] if nt["e"] > nt["s"]]
    return np.array(rows, dtype=np.float64).reshape(-1, 3)


def sung_line(take: dict) -> tuple[int, np.ndarray, int] | None:
    """(first song frame, MIDI per 10 ms frame with NaN = not singing, frames the line was shifted by
    after measuring) from the precise re-measure, or None if the take has none yet."""
    ur = take.get("user_refined")
    if not ur or not ur.get("cents"):
        return None
    midi = np.array([c / 100.0 if c and c > 0 else np.nan for c in ur["cents"]], dtype=np.float64)
    return int(ur.get("start") or 0), midi, int(ur.get("shift") or 0)


@dataclass
class Seg:
    a: int            # line frames [a, b)
    b: int
    note: int         # melody note index, -1 if none
    corr: float       # semitones to add
    status: str       # tuned | kept (beyond the cap) | short (gets its neighbours') | free (no melody near)
    median: float = float("nan")


def _viterbi(m: np.ndarray, j: np.ndarray, ns: np.ndarray, ne: np.ndarray, tg: np.ndarray) -> np.ndarray:
    """Melody note (index into the candidates) for each frame of one sung stretch: notes in order,
    each frame near one in pitch (any octave) and in time; moving on costs a little, skipping more."""
    T, K = len(m), len(tg)
    cost = np.minimum(np.abs(fold(m[:, None] - tg[None, :])), 2.0)
    outside = np.maximum(0, np.maximum(ns[None, :] - j[:, None], j[:, None] - (ne[None, :] - 1)))
    cost = cost + 0.05 * outside
    if K == 1:
        return np.zeros(T, dtype=np.int64)
    D = cost[0].copy()
    back = np.zeros((T, K), dtype=np.int8)
    inf = np.full(2, np.inf)
    cols = np.arange(K)
    for t in range(1, T):
        stack = np.vstack([D, np.concatenate([inf[:1], D[:-1] + 0.5]), np.concatenate([inf, D[:-2] + 2.0])])
        arg = np.argmin(stack, axis=0)
        D = stack[arg, cols] + cost[t]
        back[t] = arg
    path = np.empty(T, dtype=np.int64)
    s = int(np.argmin(D))
    for t in range(T - 1, -1, -1):
        path[t] = s
        s -= int(back[t, s])
    return path


def plan(midi: np.ndarray, j0: int, notes: np.ndarray, lag: int = 0, cap: float = CAP_SEMIS) -> list[Seg]:
    """Sung notes and the correction for each. Line frame k is song frame j0 + k; the scorer's `lag`
    says your frame j was aimed at melody time (j - lag) * HOP."""
    voiced = np.isfinite(midi)
    segs: list[Seg] = []
    if not len(notes):
        return [Seg(a, b, -1, 0.0, "free") for a, b in _runs(voiced)]
    ns = np.round(notes[:, 0] / HOP).astype(np.int64) + lag - j0
    ne = np.round(notes[:, 1] / HOP).astype(np.int64) + lag - j0
    tg = notes[:, 2]
    for a, b in _runs(voiced):
        cand = np.flatnonzero((ne > a - TOL_FRAMES) & (ns < b + TOL_FRAMES))
        if not cand.size:
            segs.append(Seg(a, b, -1, 0.0, "free"))
            continue
        path = _viterbi(midi[a:b], np.arange(a, b), ns[cand], ne[cand], tg[cand])
        cuts = np.flatnonzero(np.diff(path)) + 1
        for p, q in zip(np.concatenate([[0], cuts]), np.concatenate([cuts, [b - a]])):
            k = int(cand[path[p]])
            seg = midi[a + p: a + q]
            L = len(seg)
            core = seg[L // 4: L - L // 4] if L >= 8 else seg   # the note's centre, not its scoop or fall
            med = float(np.median(core))
            goal = tg[k] + 12.0 * round((med - tg[k]) / 12.0)
            corr = float(goal - med)
            status = "tuned"
            if L < MIN_NOTE_FRAMES:
                status = "short"
            elif abs(corr) > cap:
                status, corr = "kept", 0.0
            segs.append(Seg(int(a + p), int(a + q), k, corr, status, med))
    return segs


def _slow(m: np.ndarray) -> np.ndarray:
    """The slow part of a note's pitch: two passes of a 190 ms box (vibrato at 4-8 Hz cancels out)."""
    k = np.ones(19) / 19
    p = np.pad(m, 18, mode="edge")
    return np.convolve(np.convolve(p, k, "same"), k, "same")[18:-18]


def correction_curve(n: int, segs: list[Seg], midi: np.ndarray | None = None, steady: float = 0.0) -> np.ndarray:
    """Semitones to add per line frame: each note's correction, glides between notes, short
    transitions take their neighbours' values, unvoiced frames hold the nearest note's.

    steady > 0 also takes that share of the slow drift out of long notes (a held note that sinks),
    leaving vibrato, the first and last 80 ms (scoops, falls) and anything faster alone."""
    val = np.full(n, np.nan)
    voiced = np.zeros(n, dtype=bool)
    for s in segs:
        voiced[s.a:s.b] = True
        if s.status != "short":
            val[s.a:s.b] = s.corr
        L = s.b - s.a
        if steady > 0 and midi is not None and s.status == "tuned" and L >= STEADY_MIN_FRAMES:
            dev = np.clip(_slow(midi[s.a:s.b]) - s.median, -0.6, 0.6)
            e = min(8, L // 4)
            w = np.ones(L)
            ramp = 0.5 - 0.5 * np.cos(np.pi * np.arange(1, e + 1) / (e + 1))
            w[:e], w[L - e:] = 0.0, 0.0
            w[e:2 * e], w[L - 2 * e:L - e] = ramp, ramp[::-1]
            val[s.a:s.b] -= steady * dev * w
    known = np.flatnonzero(np.isfinite(val))
    if not known.size:
        return np.zeros(n)
    # Short transitions: linear between the notes either side (within the stretch or across a gap).
    gap = voiced & ~np.isfinite(val)
    if gap.any():
        val[gap] = np.interp(np.flatnonzero(gap), known, val[known])
    # Unvoiced frames hold the nearest voiced value, so a note's onset starts fully corrected.
    have = np.flatnonzero(np.isfinite(val))
    if have.size < n:
        idx = np.arange(n)
        pos = np.clip(np.searchsorted(have, idx), 1, len(have) - 1) if len(have) > 1 else np.zeros(n, dtype=np.int64)
        if len(have) > 1:
            left, right = have[pos - 1], have[pos]
            near = np.where(idx - left <= right - idx, left, right)
        else:
            near = np.full(n, have[0])
        val = val[near]
    k = np.hanning(2 * GLIDE_FRAMES + 3)[1:-1]
    k /= k.sum()
    pad = np.pad(val, (GLIDE_FRAMES + 0, GLIDE_FRAMES + 0), mode="edge")
    return np.convolve(pad, k, mode="valid")[:n]


# ---- TD-PSOLA -----------------------------------------------------------------------------------
def _marks(y: np.ndarray, f0: np.ndarray, sr: int) -> np.ndarray:
    """Pitch marks of one voiced stretch (sample indices within it): one per period from the pitch
    line's phase, placed on the waveform's main peak of each cycle (smoothly, so marks never jitter
    between two peaks of one cycle)."""
    phase = np.cumsum(f0 / sr)
    best, best_idx, sign = -np.inf, None, 1.0
    for sg in (1.0, -1.0):
        for phi in np.linspace(0, 1, 12, endpoint=False):
            idx = np.flatnonzero(np.diff(np.floor(phase + phi)) > 0) + 1
            if idx.size < 3:
                continue
            sc = sg * float(y[idx].sum())
            if sc > best:
                best, best_idx, sign = sc, idx, sg
    if best_idx is None:
        return np.zeros(0, dtype=np.int64)
    idx = best_idx
    P = sr / f0[idx]
    off = np.zeros(len(idx))
    for i, (c, p) in enumerate(zip(idx, P)):
        h = max(1, int(p * 0.2))
        lo, hi = max(0, c - h), min(len(y), c + h + 1)
        off[i] = lo + int(np.argmax(sign * y[lo:hi])) - c
    if len(off) >= 5:
        from scipy.ndimage import median_filter
        off = median_filter(off, size=5, mode="nearest")
    m = np.round(idx + off).astype(np.int64)
    m = np.clip(m, 0, len(y) - 1)
    keep = np.concatenate([[True], np.diff(m) >= np.maximum(2, 0.5 * P[1:])])
    return m[keep]


def psola(x: np.ndarray, sr: int, regions: list[tuple[int, int]], f0_at: Callable[[np.ndarray], np.ndarray],
          ratio_at: Callable[[np.ndarray], np.ndarray]) -> np.ndarray:
    """Pitch-shift the voiced regions [a, b) of x (samples) by ratio_at(t) (frequency multiplier, t in
    samples) and copy everything else. Same length as x."""
    from scipy.signal import butter, sosfiltfilt

    n = len(x)
    num = np.zeros(n, dtype=np.float64)
    den = np.zeros(n, dtype=np.float64)
    # Weight of the untouched original: 1 outside the shifted stretches, crossfading to 0 inside them,
    # over a span where the shifted voice is fully covered by grains (no fading in and out at once).
    u = np.ones(n, dtype=np.float64)
    e = max(1, int(EDGE_S * sr))
    sos = butter(2, min(0.45, 1000.0 / (sr / 2)), output="sos")
    for a, b in regions:
        seg = x[a:b].astype(np.float64)
        t = np.arange(a, b)
        f0 = np.clip(f0_at(t), 50.0, 1500.0)
        y = sosfiltfilt(sos, seg) if len(seg) > 15 else seg
        marks = _marks(y, f0, sr)
        if len(marks) < 3:
            continue
        am = marks + a                                   # analysis marks, absolute samples
        spacing = np.diff(am).astype(np.float64)
        half = np.round(np.concatenate([[spacing[0]], np.maximum(spacing[:-1], spacing[1:]), [spacing[-1]]])).astype(np.int64)
        windows: dict[int, np.ndarray] = {}
        ts = float(am[0])
        end = float(am[-1])
        while ts <= end:
            i = int(np.searchsorted(am, ts))
            if i >= len(am) or (i > 0 and ts - am[i - 1] < am[i] - ts):
                i -= 1
            h = int(half[i])
            w = windows.get(h)
            if w is None:
                w = windows[h] = np.hanning(2 * h + 3)[1:-1]
            c = int(round(ts))
            s0, s1 = c - h, c + h + 1
            g0, g1 = am[i] - h, am[i] + h + 1
            lo = max(0, -s0, -g0)
            hi = 2 * h + 1 - max(0, s1 - n, g1 - n)
            if hi > lo:
                num[s0 + lo: s0 + hi] += x[g0 + lo: g0 + hi] * w[lo:hi]
                den[s0 + lo: s0 + hi] += w[lo:hi]
            last = c
            j = min(int(np.searchsorted(am, ts, side="right")) - 1, len(spacing) - 1)
            r = float(ratio_at(np.array([ts]))[0])
            ts += spacing[max(0, j)] / r
        # Fully covered from the first analysis mark (where the shifted voice still equals the
        # original: same grain, same place) to the last synthesis mark.
        lo, hi = int(am[0]), int(last)
        if hi - lo < 4:
            continue
        r = min(e, (hi - lo) // 2)
        u[lo:hi] = 0.0
        u[lo:lo + r] = 0.5 + 0.5 * np.cos(np.linspace(0, np.pi, r))
        u[hi - r:hi] = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, r))
    fill = np.maximum(0.0, 0.1 - den)        # never divide by ~0: thin coverage leans on the original
    shifted = (num + x * fill) / (den + fill)
    out = u * x + (1.0 - u) * shifted
    return out.astype(np.float32)


# ---- the whole take -----------------------------------------------------------------------------
def tune(x: np.ndarray, sr: int, j0: int, midi: np.ndarray, notes: np.ndarray, *, offset: float = 0.0,
         speed: float = 1.0, lag: int = 0, rshift: int = 0, cap: float = CAP_SEMIS,
         steady: float | None = None) -> tuple[np.ndarray, dict]:
    """x: the take's recording; its first sample is at `offset` s on the played timeline, which runs
    at `speed` x song time. midi: the sung line on song frames j0.. (NaN = not singing), measured
    `rshift` frames earlier than where it now sits. Returns (tuned audio, stats)."""
    t_start = time.perf_counter()
    x = np.asarray(x, dtype=np.float32)
    n = len(midi)
    segs = plan(midi, j0, notes, lag=lag, cap=cap)
    curve = correction_curve(n, segs, midi, STEADY if steady is None else steady)
    # Line frame k was measured at recording second ((j0 + k - rshift) * HOP) / speed - offset.
    def frame_of(samples):
        return (samples / sr + offset) * speed / HOP - j0 + rshift

    kk = np.arange(n)
    voiced = np.isfinite(midi)
    vi = np.flatnonzero(voiced)

    def f0_at(samples):
        k = frame_of(samples)
        return 440.0 * 2.0 ** ((np.interp(k, vi, midi[vi]) - 69.0) / 12.0)

    def ratio_at(samples):
        return 2.0 ** (np.interp(frame_of(samples), kk, curve) / 12.0)

    # Voiced regions in samples: frames that are sung and part of a note we move (others are copied).
    move = np.zeros(n, dtype=bool)
    for s in segs:
        if s.status != "free":
            move[s.a:s.b] = True
    move &= voiced
    # Deep dips inside a sung stretch (a stop consonant's closure the pitch line bridged) are copied
    # too: PSOLA would smear the next onset a few ms early into the gap, and each part re-syncs.
    centres = np.round((((j0 + kk - rshift) * HOP) / speed - offset) * sr).astype(np.int64)
    w = max(1, int(0.01 * sr))
    cs = np.concatenate([[0.0], np.cumsum(x.astype(np.float64) ** 2)])
    lo, hi = np.clip(centres - w, 0, len(x)), np.clip(centres + w, 0, len(x))
    level = 10 * np.log10((cs[hi] - cs[lo]) / np.maximum(hi - lo, 1) + 1e-12)
    for a, b in _runs(move):
        move[a:b] &= level[a:b] > np.percentile(level[a:b], 90) - DIP_DB
    half = HOP / speed / 2
    regions = []
    for a, b in _runs(move):
        ta = ((j0 + a - rshift) * HOP) / speed - offset - half
        tb = ((j0 + b - 1 - rshift) * HOP) / speed - offset + half
        sa, sb = max(0, int(round(ta * sr))), min(len(x), int(round(tb * sr)))
        if sb - sa > int(0.03 * sr):
            regions.append((sa, sb))
    y = psola(x, sr, regions, f0_at, ratio_at) if regions and vi.size else x.copy()
    np.clip(y, -1.0, 1.0, out=y)
    tuned = [s for s in segs if s.status == "tuned"]
    corr = np.abs([s.corr for s in tuned]) * 100 if tuned else np.zeros(0)
    stats = {
        "version": VERSION, "cap_cents": int(cap * 100),
        "notes_tuned": len(tuned), "notes_kept": sum(s.status == "kept" for s in segs),
        "notes_short": sum(s.status == "short" for s in segs),
        "frames_free": int(sum(s.b - s.a for s in segs if s.status == "free")),
        "median_shift_cents": round(float(np.median(corr)), 1) if corr.size else 0.0,
        "p90_shift_cents": round(float(np.percentile(corr, 90)), 1) if corr.size else 0.0,
        "seconds": round(time.perf_counter() - t_start, 2),
    }
    return y, stats


def render(take_json: Path, analysis: dict, *, out: Path | None = None, cap: float = CAP_SEMIS,
           line: tuple[int, np.ndarray, int] | None = None) -> dict:
    """Write the take's tuned recording (same rate, length and timing as its .flac). `line` overrides
    the take's precise pitch line (the engine measures one first when a take has none)."""
    import soundfile as sf

    take = json.loads(take_json.read_text())
    src = take_json.with_suffix(".flac")
    x, sr = sf.read(str(src), dtype="float32", always_2d=True)
    x = x.mean(axis=1)
    line = line or sung_line(take)
    if line is None:
        raise ValueError("this take has no pitch line yet")
    j0, midi, rshift = line
    audio = take.get("audio") or {}
    y, stats = tune(x, sr, j0, midi, targets(analysis, int(take.get("shift") or 0)),
                    offset=float(audio.get("offset") or 0.0), speed=float(audio.get("speed") or take.get("speed") or 1.0),
                    lag=int(take.get("lag") or 0), rshift=rshift, cap=cap)
    out = out or tuned_path(take_json)
    tmp = out.with_name(out.name + ".tmp")
    sf.write(str(tmp), y, sr, format="FLAC", subtype="PCM_16")
    tmp.replace(out)
    return {**stats, "sr": sr, "samples": len(y), "source_bytes": src.stat().st_size}


def render_variant(take_json: Path, dshift: int, stretch: float, keep: int = 2) -> Path:
    """The tuned take moved by dshift semitones and played at `stretch` x its speed (Rubber Band via
    pedalboard, formants kept, as render.py does for the song's vocal). Keeps the `keep` newest."""
    from pedalboard import time_stretch

    from .audio_io import read_audio, write_flac

    out = variant_path(take_json, dshift, stretch)
    if out.exists():
        return out
    audio, sr = read_audio(tuned_path(take_json))
    y = time_stretch(audio, sr, stretch_factor=float(stretch), pitch_shift_in_semitones=float(dshift),
                     high_quality=True, preserve_formants=True)
    tmp = out.with_name(out.stem + ".tmp.flac")
    write_flac(tmp, y, sr)
    tmp.replace(out)
    olds = sorted(take_json.parent.glob(f"{take_json.stem}.tuned_*.flac"), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in olds[keep:]:
        p.unlink(missing_ok=True)
    return out


def _span(t: dict) -> float:
    """Seconds of the song a take covers (its scored range)."""
    r = t.get("range") or []
    try:
        return max(0.0, float(r[1]) - float(r[0]))
    except (IndexError, TypeError, ValueError):
        return 0.0


def pick_guide(take_dir: Path, recent: int = 5) -> dict | None:
    """The take to use as your in-tune guide: the best of your `recent` latest full takes that still
    have a recording (a loop take only if there is no full one)."""
    rows = []
    for p in take_dir.glob("*.json"):
        if not p.with_suffix(".flac").exists():
            continue
        try:
            t = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if t.get("overall") is None:
            continue
        rows.append(t)
    if not rows:
        return None
    full = [t for t in rows if t.get("mode") != "loop"]
    pool = sorted(full or rows, key=lambda t: t.get("created") or 0, reverse=True)[:recent]
    # A take that stopped after a verse guides only that verse (silent elsewhere): among the recent ones,
    # only those covering most of the longest count (review4: a 29 s take at 75 beat a whole-song 68).
    longest = max(_span(t) for t in pool)
    pool = [t for t in pool if _span(t) >= 0.6 * longest] or pool
    t = max(pool, key=lambda t: t.get("overall") or 0)
    audio = t.get("audio") or {}
    return {"id": t.get("id"), "created": t.get("created"), "overall": t.get("overall"), "mode": t.get("mode"),
            "range": t.get("range"), "shift": int(t.get("shift") or 0),
            "speed": float(audio.get("speed") or t.get("speed") or 1.0), "offset": float(audio.get("offset") or 0.0),
            "octave": t.get("octave")}
