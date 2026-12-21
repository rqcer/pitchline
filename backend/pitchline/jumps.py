"""Your jumps: how far you really move when the melody jumps, by direction and size.

Untrained singers sing intervals smaller than written. In Pfordresher & Brown 2007 the sung
interval was 0.88 of the written one for good singers and 0.69 for poor-pitch singers, and that
compression is why a jump down lands sharp ("short"). Measuring the interval itself, between the
steady middles of its two notes, separates it from singing the whole phrase sharp or flat: a
constant offset cancels out.

For each saved full take, every pair of consecutive melody notes less than half a second apart,
both sung and neither marked unsure (`u`). Each note's pitch is the median of its stable middle:
the first and last max(120 ms, 15%) are attack and release transients (Dai & Dixon 2019). The
pitch line is the CREPE re-measure (`user_refined`) when the take has one, else the live line,
read in the take's key (`shift`) and shifted by its measured timing lag. A pair where you changed
octave between the two notes (from the take's usual octave) isn't a jump you sang: it's counted
as a flip and left out.

Per pair: landing error = sung interval - written interval (cents, + = landed higher) and
coverage = sung / written (jumps of 3+ semitones). Binned by direction x size, with each bin's
median, a trend (each song's latest take against its earlier ones) and its worst real spots in
drill.js's spot shape, so the Profile can open drill-this-spot on them.
"""

from __future__ import annotations

import json
import math
import threading
from pathlib import Path

import numpy as np

STABLE_S = 0.12        # transients at each end of a note: drop max(120 ms, 15%)...
STABLE_FRAC = 0.15
MIN_FRAMES = 4         # ...and need at least 40 ms of voice in what's left
MIN_VOICED = 0.5       # with at least half of the middle voiced ("sung")
MAX_GAP_S = 0.5        # notes further apart than this are separate gestures, not a jump
RATIO_MIN_SEMIS = 3    # coverage (sung / written) only means something for real jumps
SIZES = ((1, 2), (3, 4), (5, 7), (8, 12))
NEUTRAL_CENTS = 25     # the map shows a bin as "right distance" within this
MIN_BIN = 5            # pairs a bin needs before it gets a median
MIN_TREND = 4          # pairs each side of a trend needs
TREND_CENTS = 10       # a change smaller than this is "about the same"
WORST = 5
WORST_MAX = 200        # a spot to drill missed by less than this (and half the jump's size): further
                       # off, you sang a different jump or stayed put, which is a different job


def size_bin(semis: int) -> int | None:
    """Index into SIZES for a jump of this many semitones (either direction), None outside 1-12."""
    a = abs(int(semis))
    for i, (lo, hi) in enumerate(SIZES):
        if lo <= a <= hi:
            return i
    return None


def wrong_limit(semis: int) -> float:
    """Cents off beyond which you sang a different note (or stayed put), not a short or long jump:
    250 cents, or 60% of the jump for big ones (an octave sung at 0.69 is still a jump, -370)."""
    return max(250.0, 60.0 * abs(semis))


def sung_line(take: dict) -> tuple[int, np.ndarray, int]:
    """(first song frame, MIDI per 10 ms frame with NaN = silent, frames it trails the live line by)
    from the CREPE re-measure when there is one, else the live pitch line."""
    ur = take.get("user_refined") or {}
    if ur.get("cents"):
        src, resid = ur, int(ur.get("lag") or 0) - int(ur.get("shift") or 0)
    else:
        src, resid = take.get("user") or {}, 0
    c = np.asarray(src.get("cents") or [], dtype=float)
    return int(src.get("start") or 0), np.where(c > 0, c / 100.0, np.nan), resid


def stable_pitch(start: int, midi: np.ndarray, s: float, e: float, hop: float = 0.01, lag: int = 0) -> float | None:
    """Median pitch of a note's stable middle (MIDI), or None if too little of it was sung."""
    trim = max(STABLE_S, STABLE_FRAC * (e - s))
    a = int(round((s + trim) / hop)) + lag - start
    b = int(round((e - trim) / hop)) + lag - start
    if b - a < MIN_FRAMES:
        return None
    seg = midi[max(0, a):max(0, min(len(midi), b))]
    v = seg[np.isfinite(seg)]
    if len(v) < MIN_FRAMES or len(v) < MIN_VOICED * (b - a):
        return None
    return float(np.median(v))


def take_pairs(analysis: dict, take: dict, lag: int = 0, octave: int | None = None) -> tuple[list[dict], dict]:
    """Every jump measured in one take: (pairs, counts of what was left out). lag: frames the live
    line trails the song (profile.measure_take); octave: the take's usual octave."""
    notes = analysis.get("notes") or []
    hop = float(analysis.get("hop") or 0.01)
    tune = float(analysis.get("tuning_cents") or 0) / 100
    shift = int(take.get("shift") or 0)
    if octave is None:
        octave = int(take.get("octave") or 0)
    start, midi, resid = sung_line(take)
    lag = int(lag) - resid
    rng = take.get("range") or [0, math.inf]
    lo_t = float(rng[0] or 0)
    hi_t = float(rng[1]) if len(rng) > 1 and rng[1] is not None else math.inf
    skipped = {"flip": 0, "wrong": 0}
    pitch: dict[int, float | None] = {}

    def sung(k):
        if k not in pitch:
            nt = notes[k]
            pitch[k] = stable_pitch(start, midi, float(nt["s"]), float(nt["e"]), hop, lag)
        return pitch[k]

    out = []
    for k in range(1, len(notes)):
        a, b = notes[k - 1], notes[k]
        if a.get("u") or b.get("u"):
            continue
        semis = int(round(float(b["n"]) - float(a["n"])))
        if size_bin(semis) is None or float(b["s"]) - float(a["e"]) >= MAX_GAP_S:
            continue
        if float(a["s"]) < lo_t or float(b["e"]) > hi_t:
            continue
        m1, m2 = sung(k - 1), sung(k)
        if m1 is None or m2 is None:
            continue
        t1, t2 = float(a["n"]) + shift + tune, float(b["n"]) + shift + tune
        o1 = octave + int(round((m1 - t1 - 12 * octave) / 12))
        o2 = octave + int(round((m2 - t2 - 12 * octave) / 12))
        if o1 != o2:
            skipped["flip"] += 1
            continue
        moved = m2 - m1
        err = (moved - semis) * 100
        if abs(err) > wrong_limit(semis):
            skipped["wrong"] += 1
            continue
        out.append({"k": k, "ps": float(a["s"]), "pe": float(a["e"]), "s": float(b["s"]), "e": float(b["e"]),
                    "semis": semis, "moved": round(moved, 3), "err": round(err, 1),
                    "ratio": round(moved / semis, 3) if abs(semis) >= RATIO_MIN_SEMIS else None,
                    "from": int(round(float(a["n"]))) + shift + 12 * o1,
                    "to": int(round(float(b["n"]))) + shift + 12 * o2, "oct": o2})
    return out, skipped


# ---- pooling ------------------------------------------------------------------------------------
def _median(xs):
    return float(np.median(xs)) if len(xs) else None


def _reach(x: dict) -> float:
    """The error along the jump: negative = fell short of it, positive = went past it."""
    return x["err"] * (1 if x["semis"] > 0 else -1)


def _trend(recent: list[dict], older: list[dict]) -> dict | None:
    """Your latest take of each song against that song's earlier takes, in the jump's direction."""
    if len(recent) < MIN_TREND or len(older) < MIN_TREND:
        return None
    r, o = _median([_reach(x) for x in recent]), _median([_reach(x) for x in older])
    d = abs(o) - abs(r)
    return {"recent": round(r, 1), "older": round(o, 1), "n_recent": len(recent), "n_older": len(older),
            "change": "better" if d >= TREND_CENTS else "worse" if d <= -TREND_CENTS else "same"}


def _note_name(m: int) -> str:
    names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
    return f"{names[m % 12]}{m // 12 - 1}"


def _worst(items: list[tuple[dict, dict]]) -> list[dict]:
    """The bin's worst real spots: each jump (song, note) once, judged by its median over your
    takes, biggest miss first; only spots that missed by more than the neutral band."""
    by_spot: dict = {}
    for t, x in items:
        by_spot.setdefault((t["song_id"], x["k"]), []).append((t, x))
    spots = []
    for (sid, _k), xs in by_spot.items():
        err = _median([x["err"] for _, x in xs])
        if not NEUTRAL_CENTS < abs(err) <= min(WORST_MAX, 50 * abs(xs[0][1]["semis"])):
            continue
        t, x = max(xs, key=lambda p: p[0]["created"])   # name it as your latest take sang it
        ratios = [r for r in (x2["ratio"] for _, x2 in xs) if r is not None]
        up = x["semis"] > 0
        spots.append({
            "song_id": sid, "take": t["id"], "t": round(x["s"], 2), "semis": x["semis"],
            "err": round(err, 1), "reach": round(err if up else -err, 1),
            "ratio": round(_median(ratios), 3) if ratios else None, "takes": len(xs), "shift": t.get("shift") or 0,
            "spot": {"kind": "jump", "ps": round(x["ps"], 3), "pe": round(x["pe"], 3), "s": round(x["s"], 3),
                     "e": round(x["e"], 3), "midi": x["to"] - 12 * x["oct"], "semis": x["semis"],
                     "label": f"jump {'up' if up else 'down'} to {_note_name(x['to'])}"}})
    spots.sort(key=lambda s: (-abs(s["err"]), -s["takes"]))
    return spots[:WORST]


def summarize(window: list[tuple[dict, list[dict]]], history: list[tuple[dict, list[dict]]] | None = None,
              skipped: dict | None = None) -> dict:
    """The profile's `jumps` section. window: (take, pairs) for the takes your level uses; history:
    (take, pairs) for every full take, oldest first (for the trend). take needs id, song_id, created."""
    history = history if history is not None else window
    latest: dict = {}
    count: dict = {}
    for t, _ in history:
        count[t["song_id"]] = count.get(t["song_id"], 0) + 1
        if t["song_id"] not in latest or t["created"] >= latest[t["song_id"]]["created"]:
            latest[t["song_id"]] = t
    bins = []
    for dirn in ("up", "down"):
        for i, (lo, hi) in enumerate(SIZES):
            pick = lambda x: (x["semis"] > 0) == (dirn == "up") and size_bin(x["semis"]) == i  # noqa: E731
            items = [(t, x) for t, xs in window for x in xs if pick(x)]
            errs = [x["err"] for _, x in items]
            ratios = [x["ratio"] for _, x in items if x["ratio"] is not None]
            enough = len(items) >= MIN_BIN
            err = _median(errs) if enough else None
            recent = [x for t, xs in history if count[t["song_id"]] >= 2 and latest[t["song_id"]] is t for x in xs if pick(x)]
            older = [x for t, xs in history if count[t["song_id"]] >= 2 and latest[t["song_id"]] is not t for x in xs if pick(x)]
            bins.append({
                "dir": dirn, "size": i, "lo": lo, "hi": hi, "n": len(items),
                "err": None if err is None else round(err, 1),
                "reach": None if err is None else round(err if dirn == "up" else -err, 1),
                "ratio": round(_median(ratios), 3) if enough and len(ratios) >= MIN_BIN else None,
                "landed": round(100 * sum(abs(e) <= 50 for e in errs) / len(errs), 1) if enough else None,
                "trend": _trend(recent, older),
                "worst": _worst(items) if enough else [],
            })
    # The compression slope for each direction (least squares through zero, jumps of 3+ semitones):
    # the number the research reports (0.88 for good singers, 0.69 for poor-pitch singers).
    slope = {}
    for dirn in ("up", "down"):
        xs = [x for _, ys in window for x in ys if (x["semis"] > 0) == (dirn == "up") and abs(x["semis"]) >= RATIO_MIN_SEMIS]
        if len(xs) >= MIN_BIN:
            st = np.array([x["semis"] for x in xs], dtype=float)
            sm = np.array([x["moved"] for x in xs], dtype=float)
            slope[dirn] = {"value": round(float((sm * st).sum() / (st * st).sum()), 3), "n": len(xs)}
    return {"version": 1, "bins": bins, "slope": slope, "pairs": sum(len(xs) for _, xs in window),
            "takes": len(window), "skipped": skipped or {"flip": 0, "wrong": 0},
            "neutral": NEUTRAL_CENTS, "sizes": [list(s) for s in SIZES]}


# ---- from the data folder (cached on the files' times, like profile.load_takes) -------------------
class _Cache:
    def __init__(self):
        self.lock = threading.Lock()
        self.items: dict = {}

    def get(self, key):
        with self.lock:
            return self.items.get(key)

    def put(self, key, value):
        with self.lock:
            if len(self.items) > 2000:
                self.items.clear()
            self.items[key] = value


_cache = _Cache()


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def _load(p: Path):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def pairs_for(data_dir: Path, t: dict, analyses: dict) -> tuple[list[dict], dict]:
    """The jumps in one measured take (profile.load_takes record), from its file."""
    data_dir = Path(data_dir)
    p = data_dir / "takes" / t["song_id"] / f"{t['id']}.json"
    a_path = data_dir / "songs" / t["song_id"] / "analysis.json"
    key = (str(p), _mtime(p), str(a_path), _mtime(a_path), int(t.get("lag") or 0), int(t.get("octave") or 0))
    hit = _cache.get(key)
    if hit is not None:
        return hit
    take = _load(p)
    if t["song_id"] not in analyses:
        analyses[t["song_id"]] = _load(a_path)
    analysis = analyses[t["song_id"]]
    res: tuple[list[dict], dict] = ([], {"flip": 0, "wrong": 0})
    if take and analysis and analysis.get("notes"):
        try:
            res = take_pairs(analysis, take, int(t.get("lag") or 0), int(t.get("octave") or 0))
        except (KeyError, TypeError, ValueError, IndexError):
            pass
    _cache.put(key, res)
    return res


def in_range(x: dict, lo: int | None, hi: int | None) -> bool:
    """Both notes, in the octave you sang them, within your range (a semitone of slack, like the
    profile's intervals): a jump to a note you can't reach there is a range problem, not a jump one."""
    return lo is None or hi is None or (lo - 1 <= min(x["from"], x["to"]) and max(x["from"], x["to"]) <= hi + 1)


def build(data_dir: Path, window: list[dict], full: list[dict], lo: int | None = None, hi: int | None = None) -> dict:
    """profile.build_profile's `jumps`: window = the takes your level uses, full = every full take,
    lo/hi = your range (measured, else what you sing)."""
    analyses: dict = {}
    key = lambda t: (t["song_id"], t["id"])  # noqa: E731
    measured = {}
    skipped = {"flip": 0, "wrong": 0, "range": 0}
    win_keys = {key(t) for t in window}
    for t in full:
        pairs, skip = pairs_for(data_dir, t, analyses)
        keep = [x for x in pairs if in_range(x, lo, hi)]
        measured[key(t)] = keep
        if key(t) in win_keys:
            for k, v in skip.items():
                skipped[k] += v
            skipped["range"] += len(pairs) - len(keep)
    win = [(t, measured[key(t)]) for t in window if key(t) in measured]
    return summarize(win, [(t, measured[key(t)]) for t in full], skipped)
