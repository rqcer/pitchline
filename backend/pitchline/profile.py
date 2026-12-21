"""Your singing profile: level, strengths, weak spots and a practice plan, built from your takes.

Every number is recomputed from the pitch line saved with each take and the song's current
analysis, with the same rules as web/js/scoring.js. Takes scored by older versions of the app
(or against an older analysis of the song) count the same as new ones, and an improved melody
analysis improves the profile too.

The take's saved summary is only used for what can't be rebuilt from the pitch line: how your
loudness followed the original (dynamics), since loudness isn't saved.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
from collections import Counter
from pathlib import Path

import numpy as np

from . import heldnotes

ATTACK_FRAMES = 6      # first 60 ms of a note is the attack, judged separately (scoring.js)
SMOOTH_FRAMES = 13     # ~130 ms moving average removes most vibrato for accuracy judgments
IN_TUNE_CENTS = 50     # "in tune": within a quarter tone of the note
# Notes marked unsure (analysis `u: 1`) count half in a take's pitch, coverage and in-tune share (scoring.js
# UNSURE_WEIGHT: the target there is in doubt; review4).
UNSURE_WEIGHT = 0.5
STEADY_CENTS = 25      # a long note is "held steady" when it wobbles less than this
ON_TIME_S = 0.15       # an entrance within 150 ms of the original's counts as on time
LAND_FRAMES = 25       # how a note is landed: the 250 ms right after its attack

SHARP_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def note_name(midi) -> str:
    if midi is None or not math.isfinite(midi):
        return "–"
    n = int(math.floor(midi + 0.5))
    return f"{SHARP_NAMES[n % 12]}{n // 12 - 1}"


def _jsround(x):
    """Math.round (halves go up), so frame indices match the scorer's."""
    return np.floor(np.asarray(x, dtype=float) + 0.5)


def _iround(x: float) -> int:
    return int(math.floor(x + 0.5))


def _fold(d):
    """A pitch difference in semitones folded into [-6, 6) (any octave counts)."""
    return d - 12 * _jsround(d / 12)


def moving_average_nan(arr: np.ndarray, k: int) -> np.ndarray:
    """Centered mean over k frames that skips gaps; NaN where the input is NaN (scoring.js)."""
    half = k >> 1
    ok = np.isfinite(arr)
    vals = np.where(ok, arr, 0.0)
    cs = np.concatenate([[0.0], np.cumsum(vals)])
    cc = np.concatenate([[0], np.cumsum(ok)])
    n = len(arr)
    lo = np.clip(np.arange(n) - half, 0, n)
    hi = np.clip(np.arange(n) + half + 1, 0, n)
    cnt = cc[hi] - cc[lo]
    with np.errstate(invalid="ignore", divide="ignore"):
        out = (cs[hi] - cs[lo]) / cnt
    out[~ok | (cnt == 0)] = np.nan
    return out


def _median(a) -> float | None:
    return float(np.median(a)) if len(a) else None


def _mean(a) -> float | None:
    return float(np.mean(a)) if len(a) else None


def _std(a) -> float:
    return float(np.std(a, ddof=1)) if len(a) >= 2 else 0.0


def _clamp01(x: float) -> float:
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def frame_score(abs_cents: np.ndarray) -> np.ndarray:
    """Full credit within 25 cents, none past 100 (scoring.js framePitchScore)."""
    return np.clip(1 - (abs_cents - 25) / 75, 0, 1)


def entrance_score(delta: float) -> float:
    d = abs(delta)
    return 1.0 if d <= 0.06 else _clamp01(1 - (d - 0.06) / 0.24)


# ---- the song (port of web/js/analysis.js) --------------------------------------------------
INTERJECTIONS = {"yeah", "yea", "yeh", "yah", "ya", "yuh", "uh", "huh", "hey", "ay", "ayy", "ayo",
                 "yo", "woo", "whoo", "ha", "haha", "mhm", "uh-huh", "mm-hmm", "skrrt", "brr"}
_BRACKETS = re.compile(r"\([^)]*\)|\[[^\]]*\]")
_WORD = re.compile(r"[^\W_]+(?:-[^\W_]+)*")
_PLAIN_WORD = re.compile(r"[^\W_]+")


def is_adlib(text) -> bool:
    """A lyric line that's all in brackets or only an interjection or two: not the melody."""
    t = str(text or "").strip()
    if not t:
        return False
    words = _WORD.findall(_BRACKETS.sub(" ", t).lower().replace("’", "").replace("'", ""))
    if not words:
        return True
    return len(words) <= 2 and all(w in INTERJECTIONS for w in words)


class Song:
    """The song on the 10 ms frame grid, in the key the take was sung in (buildSongModel)."""

    def __init__(self, analysis: dict, shift: int = 0):
        self.hop = hop = float(analysis.get("hop") or 0.01)
        cents = np.asarray(analysis["ref"]["cents"], dtype=float)
        self.n = n = len(cents)
        self.shift = shift
        self.duration = float(analysis.get("duration") or n * hop)
        self.ref_midi = np.where(cents > 0, cents / 100 + shift, np.nan)
        self.tune = float(analysis.get("tuning_cents") or 0) / 100
        raw = analysis.get("notes") or []
        self.ns = np.array([float(nt["s"]) for nt in raw])
        self.ne = np.array([float(nt["e"]) for nt in raw])
        self.nn = np.array([float(nt["n"]) + shift for nt in raw])          # note, in this key
        self.np_ = np.array([float(nt.get("p", nt["n"])) + shift for nt in raw])
        self.ntarget = self.nn + self.tune
        self.nunsure = np.array([bool(nt.get("u")) for nt in raw], dtype=bool)  # marked unsure (UNSURE_WEIGHT)
        self.nstart = _jsround(self.ns / hop).astype(int) if len(raw) else np.zeros(0, int)
        self.target = np.full(n, np.nan)
        self.note_idx = np.full(n, -1, dtype=int)
        for k in range(len(raw)):
            a = max(0, _iround(self.ns[k] / hop))
            b = min(n, _iround(self.ne[k] / hop))
            if b > a:
                self.target[a:b] = self.ntarget[k]
                self.note_idx[a:b] = k
        lines = [ln for ln in (analysis.get("lines") or []) if ln.get("text")]
        self.has_lyrics = bool(lines)
        if not lines:
            lines = [{"t": p["s"], "end": p["e"], "text": "", "label": f"Phrase {i + 1}"}
                     for i, p in enumerate(analysis.get("phrases") or [])]
        self.lines = [{**ln, "i": i, "label": ln.get("label") or ln.get("text"),
                       "adlib": self.has_lyrics and is_adlib(ln.get("text"))} for i, ln in enumerate(lines)]
        # Frames an ad-lib line covers aren't judged as melody, capped by the line's length in words.
        self.adlib = np.zeros(n, dtype=bool)
        for k, ln in enumerate(self.lines):
            if not ln["adlib"]:
                continue
            words = len(_PLAIN_WORD.findall(str(ln.get("text") or "")))
            nxt = self.lines[k + 1]["t"] if k + 1 < len(self.lines) else math.inf
            end = min(self._end(ln), nxt, ln["t"] + 1.5 + 0.6 * words)
            self.adlib[max(0, _iround(ln["t"] / hop)):max(0, min(n, _iround(end / hop)))] = True
        self.key = analysis.get("key")
        self.tempo = analysis.get("tempo")

    @staticmethod
    def _end(ln) -> float:
        return float(ln["end"]) if ln.get("end") is not None else float(ln["t"]) + 4


def take_line(take: dict, n: int):
    """Your saved pitch line on the song's grid: MIDI per frame (NaN = silent) and which frames
    were played during the take (results.js rebuilds it the same way)."""
    user = take.get("user") or {}
    start = int(user.get("start") or 0)
    cents = np.asarray(user.get("cents") or [], dtype=float)
    midi = np.full(n, np.nan)
    sung = np.zeros(n, dtype=bool)
    a, b = max(0, start), min(n, start + len(cents))
    if b > a:
        seg = cents[a - start:b - start]
        midi[a:b] = np.where(seg > 0, seg / 100, np.nan)
        sung[a:b] = True
    return midi, sung


# ---- one take (port of scoreTake, plus the profile's extra measurements) --------------------
def _vibrato(raw: np.ndarray):
    """Vibrato in a stretch of raw pitch (semitones), as scoring.js vibratoOf."""
    if len(raw) < 40 or not np.all(np.isfinite(raw)):
        return None
    sm = moving_average_nan(raw, SMOOTH_FRAMES)
    x = (raw - sm) * 100
    x = x - x.mean()
    e0 = float(np.dot(x, x))
    if e0 <= 1e-6:
        return {"present": False, "rate": 0.0, "extent": 0.0}
    best, best_lag = -1.0, 0
    L = len(x)
    for lag in range(12, 30):
        rho = float(np.dot(x[:L - lag], x[lag:])) / e0 * (L / (L - lag))
        if rho > best:
            best, best_lag = rho, lag
    extent = 2 * math.sqrt(2) * _std(x)
    present = best >= 0.35 and extent >= 30
    return {"present": present, "rate": 1 / (best_lag * 0.01) if present else 0.0,
            "extent": extent if present else 0.0}


def measure_take(song: Song, take: dict, flexible: bool = True, voice: dict | None = None) -> dict | None:
    """Recompute a take's measurements from its pitch line. None when there's too little singing."""
    hop, n = song.hop, song.n
    user, sung = take_line(take, n)
    rng = take.get("range") or [0, song.duration]
    i0 = max(0, int(math.floor((rng[0] or 0) / hop)))
    i1 = min(n, int(math.ceil((rng[1] if rng[1] is not None else song.duration) / hop)))
    if i1 <= i0:
        return None
    user_sm = moving_average_nan(user, SMOOTH_FRAMES)
    target = song.target

    def err(u, t):
        d = u - t
        return (_fold(d) if flexible else d) * 100

    # Judged frames: inside a melody note (not an ad-lib), past its attack, played in this take.
    idx = np.arange(i0, i1)
    k_at = song.note_idx[idx]
    judged = sung[idx] & np.isfinite(target[idx]) & ~song.adlib[idx] & (k_at >= 0)
    judged &= (idx - song.nstart[np.maximum(k_at, 0)]) >= ATTACK_FRAMES
    jidx = idx[judged]
    if len(jidx) < 30:
        return None

    # The octave you chose: the most common octave offset from the melody.
    uj = user[jidx]
    okj = np.isfinite(uj)
    octs = _jsround((uj[okj] - target[jidx][okj]) / 12).astype(int)
    octave = Counter(octs.tolist()).most_common(1)[0][0] if len(octs) else 0

    # Global lag (consistently early/late, or latency left over): best pitch match within ±250 ms.
    tj = target[jidx]
    best_lag, best_hit, hit0 = 0, -1, 0
    for L in range(-25, 26):
        j = jidx + L
        valid = (j >= 0) & (j < n)
        u = np.full(len(jidx), np.nan)
        u[valid] = user_sm[j[valid]]
        e = np.abs(err(u - 12 * (0 if flexible else octave), tj))
        hits = int(np.count_nonzero(e <= 50))
        if L == 0:
            hit0 = hits
        if hits > best_hit or (hits == best_hit and abs(L) < abs(best_lag)):
            best_hit, best_lag = hits, L
    if (best_hit - hit0) / len(jidx) < 0.02:
        best_lag = 0
    lag = best_lag

    def at(frames):
        j = frames + lag
        out = np.full(len(frames), np.nan)
        valid = (j >= 0) & (j < n)
        out[valid] = user_sm[j[valid]]
        return out

    # Pitch accuracy and coverage.
    u_al = at(jidx)
    voiced = np.isfinite(u_al)
    errs = np.full(n, np.nan)
    errs[jidx[voiced]] = err(u_al[voiced], tj[voiced])
    ev = errs[jidx[voiced]]
    if len(ev) < 20:
        return None
    absv = np.abs(ev)
    w = np.where(song.nunsure[song.note_idx[jidx]], UNSURE_WEIGHT, 1.0) if len(song.nunsure) else np.ones(len(jidx))
    wv = w[voiced]
    res = {
        "range": [i0 * hop, i1 * hop], "judged": int(len(jidx)), "voiced": int(len(ev)),
        "octave": int(octave), "lag": int(lag),
        "pitch": 100 * float(np.sum(wv * frame_score(absv)) / np.sum(wv)),
        "coverage": 100 * float(np.sum(wv) / np.sum(w)),
        "inTune": 100 * float(np.sum(wv * (absv <= IN_TUNE_CENTS)) / np.sum(wv)),
        "bias": float(np.median(ev)), "meanAbs": float(absv.mean()),
    }

    # Entrances: notes that follow a rest in the original.
    onsets = []
    fin = np.isfinite(user)
    for k in range(len(song.ns)):
        a = int(song.nstart[k])
        if a < i0 or a >= i1 or song.ne[k] - song.ns[k] < 0.12 or not sung[a] or song.adlib[a]:
            continue
        rest = 0
        for i in range(a - 1, max(-1, a - 13), -1):
            if np.isnan(song.ref_midi[i]):
                rest += 1
            else:
                break
        if rest < 8:
            continue
        found = None
        for j in range(max(0, a - 30), min(n - 5, a + 35) + 1):
            if not (fin[j] and fin[j + 1] and fin[j + 2] and fin[j + 3]):
                continue
            if abs(err(user[j + 3], song.ntarget[k])) > 150:
                continue
            found = j
            break
        # A clean entrance: you were silent just before it, so it's a real start. Otherwise you
        # were still singing through the original's rest (or the search window's edge cut it off),
        # and the "entrance" says nothing about your timing. Same rule as scoring.js.
        clean = found is not None and found > max(0, a - 30) and not fin[max(0, found - 8):found].any()
        onsets.append({"t": float(song.ns[k]), "k": k, "delta": None if found is None else (found - a) * hop,
                       "clean": bool(clean)})
    deltas = [o["delta"] for o in onsets if o["clean"]]
    res["timing"] = 100 * float(np.mean([entrance_score(d) for d in deltas])) if len(deltas) >= 2 else None
    res["timingBias"] = _median(deltas) if deltas else 0.0
    res["onsets"] = onsets

    # Attack: how long it takes to settle on the pitch you end up holding (scoops / slides),
    # measured against your own settled pitch so being flat isn't mistaken for scooping.
    lands, scoops = [], 0
    for o in onsets:
        if o["delta"] is None:
            continue
        k = o["k"]
        if song.ne[k] - song.ns[k] < 0.3:
            continue
        d = _iround(o["delta"] / hop)
        start = int(song.nstart[k]) + d
        end = min(n - 3, _iround(song.ne[k] / hop) + d)
        mid = user[start + _iround(0.4 * (end - start)):start + _iround(0.9 * (end - start))]
        mid = mid[np.isfinite(mid)]
        if len(mid) < 8:
            continue
        settled = float(np.median(mid))
        landed = None
        for j in range(start, end):
            seg = user[j:j + 3]
            if len(seg) == 3 and np.all(np.isfinite(seg)) and np.all(np.abs((seg - settled) * 100) <= 30):
                landed = j
                break
        if landed is not None:
            lands.append((landed - start) * hop)
            o["land"] = (landed - start) * hop
            o["scoop"] = bool(landed - start >= 6 and np.isfinite(user[start]) and (user[start] - settled) * 100 < -40)
            scoops += o["scoop"]
    res["landTime"] = _median(lands)
    res["lands"] = len(lands)
    res["scoops"] = scoops

    # Long notes: steadiness and vibrato.
    sustains, vib_user, vib_ref = [], [], []
    for k in range(len(song.ns)):
        dur = song.ne[k] - song.ns[k]
        if dur < 0.45:
            continue
        a = _iround(song.ns[k] / hop) + 15
        b = _iround(song.ne[k] / hop) - 8
        if a < i0 or b > i1 or b - a < 15 or not sung[a] or song.adlib[a]:
            continue
        fr = np.arange(a, b)
        j = fr + lag
        inr = (j >= 0) & (j < n)
        u = user_sm[j[inr]]
        vals = err(u[np.isfinite(u)], song.ntarget[k])
        raw = user[j[inr]]
        if len(vals) < 0.6 * (b - a):
            continue
        t = np.arange(len(vals)) * hop
        slope = float(np.polyfit(t, vals, 1)[0]) if len(vals) > 1 else 0.0
        wobble = _std(vals)
        sustains.append({"k": k, "t": float(song.ns[k]), "dur": float(dur), "wobble": wobble, "drift": slope,
                         "offset": float(np.median(vals)),
                         "score": 1.0 if wobble <= 10 else _clamp01(1 - (wobble - 10) / 35)})
        if dur >= 0.6:
            vu, vr = _vibrato(raw), _vibrato(song.ref_midi[a:b])
            if vu:
                vib_user.append(vu)
            if vr:
                vib_ref.append(vr)
    res["sustains"] = sustains
    res["stability"] = 100 * float(np.mean([s["score"] for s in sustains])) if sustains else None
    res["wobble"] = _mean([s["wobble"] for s in sustains])
    present = [v for v in vib_user if v["present"]]
    res["vibrato"] = {
        "userShare": len(present) / len(vib_user) if vib_user else None,
        "refShare": sum(v["present"] for v in vib_ref) / len(vib_ref) if vib_ref else None,
        "rate": _mean([v["rate"] for v in present]), "extent": _mean([v["extent"] for v in present]),
        "notes": len(vib_user),
    }

    # Each melody note you sang: how close you were, and the octave you sang it in (named the
    # way the results screen names it: noteAccuracy in scoring.js).
    notes = _note_records(song, errs, at, i0, i1, voice)
    res["notes"] = notes
    by_k = {nt["k"]: nt for nt in notes}
    for s in sustains:
        s["midi"] = by_k[s["k"]]["midi"] if s["k"] in by_k else None
    res["usualOctave"] = Counter({o: sum(nt["frames"] for nt in notes if nt["oct"] == o)
                                  for o in {nt["oct"] for nt in notes}}).most_common(1)[0][0] if notes else 0
    res["intervals"] = _intervals(song, notes)
    res["lines"] = _line_records(song, sung, errs, onsets, notes, i0, i1)
    line_of = _line_index(song)
    for rec in (*onsets, *sustains, *res["intervals"]):
        rec["line"] = line_of(rec["t"])
    # Where each note sits in its line: the first and last notes are where breath runs short.
    by_line: dict[int, list] = {}
    for nt in notes:
        nt["line"] = line_of(nt["s"])
        if nt["line"] is not None and nt["frames"] >= 8:
            by_line.setdefault(nt["line"], []).append(nt)
    for group in by_line.values():
        if len(group) >= 3:
            group[0]["pos"], group[-1]["pos"] = "first", "last"

    # Expression: vibrato habits from the pitch line, dynamics from the take's saved summary.
    parts = []
    dyn_r = (take.get("stats") or {}).get("dynR")
    if isinstance(dyn_r, (int, float)) and math.isfinite(dyn_r):
        parts.append((0.6, 100 * _clamp01((dyn_r + 0.2) / 0.9)))
    vib = res["vibrato"]
    if vib["userShare"] is not None and vib["refShare"] is not None and len(vib_user) >= 3:
        parts.append((0.4, 100 * (1 - abs(vib["userShare"] - vib["refShare"]))))
    res["dynR"] = dyn_r if isinstance(dyn_r, (int, float)) else None
    res["expression"] = sum(w * v for w, v in parts) / sum(w for w, _ in parts) if parts else None

    weights = {"pitch": 0.45, "timing": 0.15, "stability": 0.15, "coverage": 0.15, "expression": 0.10}
    have = {k: res[k] for k in weights if res.get(k) is not None}
    wsum = sum(weights[k] for k in have)
    res["overall"] = round(sum(weights[k] * v for k, v in have.items()) / wsum) if wsum else None
    return res


def _note_records(song: Song, errs: np.ndarray, at, i0: int, i1: int, voice: dict | None) -> list[dict]:
    """Per melody note: frames judged, in-tune share, bias, how it was landed, and the octave you
    sang it in. A note whose octave would put it outside what you sang in this take (5th-95th
    percentile plus 4 semitones) or more than 3 semitones past your measured range keeps the
    octave you mostly used: that's the tracker misreading a strained note, not a real choice."""
    fr = np.arange(i0, i1)
    e = errs[fr]
    ok = np.isfinite(e)
    fr, e = fr[ok], e[ok]
    if not len(fr):
        return []
    u = at(fr)
    keep = np.isfinite(u)
    fr, e, u = fr[keep], e[keep], u[keep]
    k = song.note_idx[fr]
    octs = _jsround((u - song.target[fr] - e / 100) / 12).astype(int)
    total = Counter(octs.tolist())
    usual = total.most_common(1)[0][0]
    srt = np.sort(u)
    pct = lambda f: srt[min(len(srt) - 1, int(math.floor(f * len(srt))))]  # noqa: E731
    lo, hi = pct(0.05) - 4, pct(0.95) + 4
    if voice and voice.get("low") is not None and voice.get("high") is not None:
        lo, hi = max(lo, voice["low"] - 3), min(hi, voice["high"] + 3)
    out = []
    for kk in np.unique(k):
        sel = k == kk
        ek = e[sel]
        own = Counter(octs[sel].tolist()).most_common(1)[0][0]
        m = _iround(song.ntarget[kk] - song.tune) + 12 * own
        oc = own if lo <= m <= hi else usual
        start = int(song.nstart[kk])
        land = ek[(fr[sel] - start) < ATTACK_FRAMES + LAND_FRAMES]
        out.append({
            "k": int(kk), "s": float(song.ns[kk]), "e": float(song.ne[kk]),
            "n": int(round(song.nn[kk])),                      # the melody note, in this key
            "midi": _iround(song.ntarget[kk] - song.tune) + 12 * oc,   # the note as you sang it
            "oct": int(oc), "own": int(own),
            "frames": int(len(ek)), "inTune": float(np.mean(np.abs(ek) <= IN_TUNE_CENTS)),
            "bias": float(np.median(ek)), "meanAbs": float(np.mean(np.abs(ek))),
            "land": float(np.median(land)) if len(land) >= 5 else None, "landFrames": int(len(land)),
        })
    return out


MAX_LEGATO_GAP = 0.35  # notes closer than this belong to one phrase: moving between them is an interval
WRONG_NOTE = 150       # further off than this is a different note (or a wrong target), not sharp or flat
NEAR_MISS = WRONG_NOTE


def interval_class(semis: int) -> str:
    a = abs(semis)
    return "repeat" if a == 0 else "step" if a <= 2 else "skip" if a <= 4 else "leap" if a <= 7 else "wide"


def _intervals(song: Song, notes: list[dict]) -> list[dict]:
    """How you landed each note reached from the note just before it within a phrase. The
    interval is the original melody's; `flip` marks a note you took in a different octave from
    the one before (you changed octave instead of singing the jump)."""
    out = []
    by_k = {nt["k"]: nt for nt in notes}
    for nt in notes:
        prev = by_k.get(nt["k"] - 1)
        if prev is None or nt["land"] is None or prev["frames"] < 5:
            continue
        if song.ns[nt["k"]] - song.ne[prev["k"]] > MAX_LEGATO_GAP:
            continue
        semis = int(round(song.nn[nt["k"]] - song.nn[prev["k"]]))
        # Still on the note before (any octave): you moved late or skipped the jump, rather than
        # jumping and missing. Only meaningful for jumps, where the two notes are far apart.
        stayed = abs(semis) >= 3 and abs(float(_fold(nt["land"] / 100 + semis))) * 100 <= IN_TUNE_CENTS
        out.append({"k": nt["k"], "t": nt["s"], "e": nt["e"], "ps": prev["s"], "pe": prev["e"], "n": nt["n"],
                    "semis": semis, "cls": interval_class(semis),
                    "land": nt["land"], "inTune": nt["inTune"], "frames": nt["landFrames"],
                    "from": prev["midi"], "to": nt["midi"], "flip": nt["oct"] != prev["oct"], "stayed": bool(stayed)})
    return out


def _line_index(song: Song):
    starts = np.array([ln["t"] for ln in song.lines]) if song.lines else np.zeros(0)

    def line_of(t: float):
        if not len(starts):
            return None
        i = int(np.searchsorted(starts, t, side="right")) - 1
        if i < 0:
            return None
        ln = song.lines[i]
        return None if ln["adlib"] or t >= Song._end(ln) + 0.5 else ln["i"]

    return line_of


def _line_records(song: Song, sung: np.ndarray, errs: np.ndarray, onsets: list, notes: list,
                  i0: int, i1: int) -> list[dict]:
    """Per lyric line (or phrase): the same line score as the results screen, plus its in-tune
    share, bias and the note that went most wrong."""
    hop = song.hop
    by_k = {nt["k"]: nt for nt in notes}
    out = []
    for ln in song.lines:
        if ln["adlib"]:
            continue
        end = Song._end(ln)
        a = max(i0, _iround(ln["t"] / hop))
        b = min(i1, _iround(end / hop))
        if b - a < 20:
            continue
        sung_frames = int(sung[a:b].sum())
        fr = np.arange(a, b)
        kk = song.note_idx[fr]
        judged = sung[fr] & np.isfinite(song.target[fr]) & ~song.adlib[fr] & (kk >= 0)
        judged &= (fr - song.nstart[np.maximum(kk, 0)]) >= ATTACK_FRAMES
        sc = int(judged.sum())
        if sung_frames < 0.5 * (b - a) or sc < 10:
            continue
        e = errs[fr[judged]]
        e = e[np.isfinite(e)]
        lp = 100 * float(frame_score(np.abs(e)).mean()) if len(e) >= 5 else 0.0
        lc = 100 * len(e) / sc
        ld = [o["delta"] for o in onsets if o.get("clean") and ln["t"] <= o["t"] < end]
        lt = 100 * float(np.mean([entrance_score(d) for d in ld])) if ld else None
        parts = [(0.65, lp), (0.2, lc)] + ([(0.15, lt)] if lt is not None else [])
        score = round(sum(w * v for w, v in parts) / sum(w for w, _ in parts))
        line_notes = [by_k[k] for k in sorted(set(kk[judged].tolist())) if k in by_k]
        worst = max((nt for nt in line_notes if nt["frames"] >= 10 and abs(nt["bias"]) <= WRONG_NOTE),
                    key=lambda nt: abs(nt["bias"]), default=None)
        wrong_notes = sum(1 for nt in line_notes if nt["frames"] >= 10 and abs(nt["bias"]) > WRONG_NOTE)
        out.append({
            "i": ln["i"], "t": float(ln["t"]), "end": end, "text": ln.get("text") or "", "label": ln.get("label") or "",
            "score": score, "pitch": round(lp), "coverage": round(lc), "timing": None if lt is None else round(lt),
            "timingBias": _median(ld) if ld else None,
            "inTune": 100 * float(np.mean(np.abs(e) <= IN_TUNE_CENTS)) if len(e) else None,
            "bias": _median(e) if len(e) else None, "frames": int(len(e)),
            "worst": None if worst is None else {"midi": worst["midi"], "bias": worst["bias"], "inTune": worst["inTune"]},
            "wrongNotes": wrong_notes,
        })
    return out


# ---- fitting songs to your voice (port of web/js/music.js) ----------------------------------
def melody_profile(notes: list[dict]):
    """Where a melody spends its time: notes weighted by how long each lasts (original key)."""
    pts = sorted((float(nt.get("p", nt["n"])), float(nt["e"]) - float(nt["s"])) for nt in notes or []
                 if float(nt["e"]) - float(nt["s"]) >= 0.08 and math.isfinite(float(nt.get("p", nt["n"]))))
    if len(pts) < 8:
        return None
    total = sum(d for _, d in pts)

    def at(f):
        acc = 0.0
        for p, d in pts:
            acc += d
            if acc >= f * total:
                return p
        return pts[-1][0]

    return {"pts": pts, "total": total, "p10": at(0.1), "p50": at(0.5), "p90": at(0.9)}


def steady_zone(voice: dict) -> dict:
    """The part of your range you can sing a whole song in (music.js steadyZone)."""
    span = max(8, voice["high"] - voice["low"])
    return {"lo": voice["low"] + max(1, _iround(span * 0.05)), "hi": voice["high"] - max(3, _iround(span * 0.28))}


def suggest_key(profile, voice, allow_octave=True, prefer_octave=None, habit_octave=None):
    """Best key change (-7..+7) and octave for a melody and your voice (music.js suggestKey)."""
    if not profile or not voice or voice.get("low") is None or voice.get("high") is None:
        return None
    zone = steady_zone(voice)
    centre = (zone["lo"] + zone["hi"]) / 2

    def outside(lo, hi, off):
        return sum(d for p, d in profile["pts"] if p + off < lo - 0.5 or p + off > hi + 0.5) / profile["total"]

    best = None
    for k in ((-1, 0, 1) if allow_octave else (0,)):
        for s in range(-7, 8):
            off = s + 12 * k
            out_range = outside(voice["low"], voice["high"], off)
            out_zone = outside(zone["lo"], zone["hi"], off)
            cost = (12 * out_range + 4 * out_zone + 0.05 * abs(profile["p50"] + off - centre)
                    + 0.12 * abs(s) + 0.3 * max(0, abs(s) - 4))
            if prefer_octave is not None:
                cost += 0.35 if k != prefer_octave else 0
            elif habit_octave is not None and k != habit_octave:
                cost += 0.08
            if k != 0:
                cost += 0.04
            if best is None or cost < best["cost"] - 1e-9:
                best = {"shift": s, "octave": k, "cost": cost, "outRange": out_range, "outZone": out_zone,
                        "p10": profile["p10"] + off, "p50": profile["p50"] + off, "p90": profile["p90"] + off}
    best["zone"] = zone
    return best


# ---- the profile ---------------------------------------------------------------------------
LEVELS = ("Beginner", "Developing", "Intermediate", "Advanced")
LEVEL_MEANING = {
    "Beginner": "Finding the notes. You follow the shape of the tune, but most notes land a semitone or more away.",
    "Developing": "You know your songs and hit many notes, but accuracy comes and goes: long notes, jumps and the "
                  "edges of your range are where it slips.",
    "Intermediate": "Mostly in tune and steady. What's left is specific: particular notes, jumps or entrances.",
    "Advanced": "Accurate and steady across songs and your whole range, with control of style.",
}
# Each skill on one scale: the value where Developing, Intermediate and Advanced start (the middle
# three anchors), with a floor and a ceiling. The anchors are judgment calls for this app's
# measurements (a quarter-tone tolerance after vibrato smoothing, entrances within 150 ms): an
# untrained singer who knows a song lands around 50-65% in tune here, a trained one 80%+.
SKILLS = {
    "pitch": ("Pitch accuracy", (30, 50, 65, 80, 92), "How much of the time you're within a quarter-tone (50¢) of the note."),
    "steady": ("Long notes", (25, 45, 60, 75, 90), "Long notes held steady: wobbling less than ±25¢."),
    "timing": ("Entrances", (40, 60, 75, 88, 96), "Phrase entrances within 150 ms of the original singer."),
    "attack": ("Clean starts", (25, 45, 60, 75, 90), "Long notes you land on within 120 ms, without scooping up from below."),
    "leaps": ("Jumps", (15, 35, 50, 65, 80), "Notes landed in tune right after a jump of a 4th or more."),
    "edges": ("Range edges", (30, 50, 65, 80, 92), "Accuracy on the lowest and highest notes you sing."),
    "expression": ("Expression", (30, 50, 65, 80, 92), "Following the original's loud and soft lines, and its vibrato."),
}
# The level weighs skills like a take's score does (pitch 45%, timing 15%, steadiness 15%). Melody
# covered (knowing the words) and expression (style) measure the song more than your voice.
LEVEL_WEIGHTS = {"pitch": 0.6, "steady": 0.2, "timing": 0.2}
WINDOW_DAYS = 45           # your current level comes from recent singing...
TAKES_PER_SONG = 3         # ...the latest few full takes of each song, each song counting the same
SESSION_GAP = 3 * 3600


def level_index(value, anchors) -> float | None:
    """A measurement on the level scale: 0-1 Beginner, 1-2 Developing, 2-3 Intermediate, 3+ Advanced."""
    if value is None:
        return None
    a = anchors
    if value <= a[0]:
        return 0.0
    for i in range(4):
        if value <= a[i + 1]:
            return i + (value - a[i]) / (a[i + 1] - a[i])
    return 4.0


def level_name(index: float) -> str:
    return LEVELS[max(0, min(3, int(math.floor(index))))]


def _pct(x) -> int | None:
    return None if x is None else int(round(x))


def _cents(c: float) -> str:
    return f"{abs(round(c))}¢ {'sharp' if c > 0 else 'flat'}"


def _quote(title: str) -> str:
    return f"“{title}”"


def _fmt_time(t: float) -> str:
    t = max(0.0, t)
    return f"{int(t // 60)}:{int(t % 60):02d}"


def _share(num, den) -> float | None:
    return 100 * num / den if den else None


class _Cache:
    """Measured takes, keyed on the files they came from: a profile request only measures what's new."""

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


def _load_json(p: Path):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def load_takes(data_dir: Path, settings: dict) -> tuple[list[dict], dict]:
    """Every saved take with a pitch line and a song analysis, measured. Returns (takes, songs)."""
    data_dir = Path(data_dir)
    songs_dir, takes_dir = data_dir / "songs", data_dir / "takes"
    flexible = settings.get("octave_flexible") is not False
    voice = settings.get("vocal_range") or None
    vkey = (voice.get("low"), voice.get("high")) if voice else None
    songs: dict = {}
    analyses: dict = {}
    out = []
    if not takes_dir.is_dir():
        return out, songs
    for d in sorted(takes_dir.iterdir()):
        if not d.is_dir() or not (songs_dir / d.name / "analysis.json").exists():
            continue
        song_id = d.name
        a_path = songs_dir / song_id / "analysis.json"
        meta = _load_json(songs_dir / song_id / "song.json") or {"id": song_id}
        songs[song_id] = meta
        for p in sorted(d.glob("*.json")):
            key = (str(p), _mtime(p), str(a_path), _mtime(a_path), flexible, vkey)
            hit = _cache.get(key)
            if hit is None:
                take = _load_json(p)
                if not take or not (take.get("user") or {}).get("cents"):
                    _cache.put(key, False)
                    continue
                if song_id not in analyses:
                    analyses[song_id] = _load_json(a_path)
                analysis = analyses[song_id]
                if not analysis or not analysis.get("notes"):
                    continue
                try:
                    song = Song(analysis, int(take.get("shift") or 0))
                    m = measure_take(song, take, flexible, voice)
                except (KeyError, TypeError, ValueError, IndexError):
                    m = None
                if m is None:
                    _cache.put(key, False)
                    continue
                m.update({"id": take.get("id") or p.stem, "song_id": song_id, "created": float(take.get("created") or 0),
                          "mode": take.get("mode") or "full", "shift": int(take.get("shift") or 0),
                          "speed": float(take.get("speed") or 1), "duration_sung": take.get("duration_sung"),
                          "saved_overall": take.get("overall"), "held": _take_held(take, analysis, song),
                          # what was on screen while singing (feedback.js); takes from before it are 'full'
                          "feedback": take.get("feedback") if take.get("feedback") in ("notes", "blind") else "full"})
                _cache.put(key, m)
                hit = m
            if hit:
                out.append(hit)
    out.sort(key=lambda m: m["created"])
    return out, songs


def _song_skill_values(takes: list[dict], edge_zones) -> dict:
    """One song's skills from its latest takes, with how much evidence each rests on."""
    voiced = sum(t["voiced"] for t in takes)
    sustains = [s for t in takes for s in t["sustains"]]
    clean = [o for t in takes for o in t["onsets"] if o.get("clean")]
    lands = [o for t in takes for o in t["onsets"] if "land" in o]
    leaps = [x for t in takes for x in t["intervals"] if abs(x["semis"]) >= 5 and not x["flip"] and x.get("inRange", True)]
    edge = [(nt["frames"], nt["inTune"]) for t in takes for nt in t["notes"] if edge_zones(nt["midi"])]
    edge_frames = sum(f for f, _ in edge)
    expr = [t["expression"] for t in takes if t["expression"] is not None]
    return {
        "pitch": (_share(sum(t["inTune"] * t["voiced"] / 100 for t in takes), voiced), voiced / 1000),
        "steady": (_share(sum(s["wobble"] <= STEADY_CENTS for s in sustains), len(sustains)), len(sustains) / 8),
        "timing": (_share(sum(abs(o["delta"]) <= ON_TIME_S for o in clean), len(clean)), len(clean) / 8),
        "attack": (_share(sum(o["land"] <= 0.12 and not o["scoop"] for o in lands), len(lands)), len(lands) / 8),
        "leaps": (_share(sum(abs(x["land"]) <= IN_TUNE_CENTS for x in leaps), len(leaps)), len(leaps) / 8),
        "edges": (_share(sum(f * it for f, it in edge), edge_frames), edge_frames / 300),
        "expression": (_mean(expr), len(expr)),
    }, {"pitch": voiced, "steady": len(sustains), "timing": len(clean), "attack": len(lands), "leaps": len(leaps),
        "edges": edge_frames, "expression": len(expr)}


BLIND_MIN_VOICED = 3000  # 10 ms frames: about 30 s of voiced singing with the line hidden


def blind_pitch(full: list[dict], horizon: float) -> dict | None:
    """Pitch over blind takes only (sung with your pitch line and the tuner hidden).

    The same measure as the Pitch skill (share of voiced time within 50 cents), over the same window
    (each song's latest TAKES_PER_SONG full takes since `horizon`, songs weighted the same way), but
    only the takes sung blind. It is shown next to Pitch and is NOT part of the level: the level formula
    is unchanged so history stays comparable. None when there are no blind takes in the window."""
    per_song: dict[str, list] = {}
    for t in reversed(full):
        if t.get("feedback") == "blind" and t["created"] >= horizon and len(per_song.setdefault(t["song_id"], [])) < TAKES_PER_SONG:
            per_song[t["song_id"]].append(t)
    num = den = 0.0
    voiced_all = takes_n = 0
    for ts in per_song.values():
        voiced = sum(t["voiced"] for t in ts)
        v = _share(sum(t["inTune"] * t["voiced"] / 100 for t in ts), voiced)
        if v is None:
            continue
        w = min(1.0, voiced / 1000)
        num += w * v
        den += w
        voiced_all += voiced
        takes_n += len(ts)
    if not den or voiced_all < BLIND_MIN_VOICED:
        return None  # a few seconds of blind singing isn't a measure yet
    return {"value": round(num / den, 1), "n": voiced_all, "takes": takes_n, "songs": len(per_song)}


def _index_of(values: dict) -> float | None:
    parts = [(LEVEL_WEIGHTS[k], level_index(values[k], SKILLS[k][1])) for k in LEVEL_WEIGHTS if values.get(k) is not None]
    if not parts or "pitch" not in [k for k in LEVEL_WEIGHTS if values.get(k) is not None]:
        return None
    return sum(w * i for w, i in parts) / sum(w for w, _ in parts)


def build_profile(data_dir: Path, settings: dict, now: float | None = None, exclude=None, focus: str | None = None,
                  levels_only: bool = False) -> dict:
    """Everything the Profile screen shows, from the takes and songs in the data folder.

    exclude: take ids to leave out (what your level was before a take). levels_only: stop once the
    level is known (cheap: the detail behind it is the slow part). focus: a take id; adds
    out["progress"], what that take did for your level and what to do next."""
    now = now or time.time()
    data_dir = Path(data_dir)
    takes, songs = load_takes(data_dir, settings)
    if exclude:
        takes = [t for t in takes if t["id"] not in exclude]
    voice = settings.get("vocal_range") or None
    if voice and (voice.get("low") is None or voice.get("high") is None):
        voice = None
    full = [t for t in takes if t["mode"] != "loop"]
    library = _library(data_dir, songs)
    out = {"version": 1, "generated": now, "voice": None, "counts": {
        "takes": len(takes), "full_takes": len(full), "songs": len({t["song_id"] for t in full}),
        "loops": len(takes) - len(full),
        "minutes": round(sum(float(t["duration_sung"] or 0) for t in takes) / 60),
        "first": takes[0]["created"] if takes else None, "last": takes[-1]["created"] if takes else None}}
    if not full:
        out["level"] = None
        out["library"] = len(library)
        return _clean(out)

    # Recent singing: each song's latest few full takes from the last WINDOW_DAYS (or, if you haven't
    # sung lately, from your most recent day of singing back).
    latest = full[-1]["created"]
    horizon = min(now, latest) - WINDOW_DAYS * 86400
    per_song: dict[str, list] = {}
    for t in reversed(full):
        if t["created"] >= horizon and len(per_song.setdefault(t["song_id"], [])) < TAKES_PER_SONG:
            per_song[t["song_id"]].append(t)
    window = [t for ts in per_song.values() for t in ts]

    # Your voice: the measured range if you've done the range test; else what you actually sing.
    sung = np.array([nt["midi"] for t in window for nt in t["notes"] for _ in range(max(1, nt["frames"] // 10))])
    sung_lo, sung_hi = (int(np.percentile(sung, 5)), int(np.percentile(sung, 95))) if len(sung) else (None, None)
    if voice:
        zone = steady_zone(voice)
        out["voice"] = {"low": voice["low"], "high": voice["high"], "measured": True, "zone": zone,
                        "sung": {"low": sung_lo, "high": sung_hi}}
        reg_lo, reg_hi = voice["low"], voice["high"]
    else:
        out["voice"] = {"low": sung_lo, "high": sung_hi, "measured": False, "zone": None,
                        "sung": {"low": sung_lo, "high": sung_hi}}
        reg_lo, reg_hi = sung_lo, sung_hi
    for t in window:
        for x in t["intervals"]:
            x["inRange"] = reg_lo is None or (reg_lo - 1 <= min(x["from"], x["to"]) and max(x["from"], x["to"]) <= reg_hi + 1)
    span = max(3, (sung_hi or 0) - (sung_lo or 0) + 1)
    edge_lo, edge_hi = (sung_lo or 0) + span // 3, (sung_lo or 0) + (2 * span) // 3
    edge_zones = lambda m: m < edge_lo or m > edge_hi  # noqa: E731

    # ---- skills and level
    song_vals = {sid: _song_skill_values(ts, edge_zones) for sid, ts in per_song.items()}
    skills = []
    values = {}
    for key, (label, anchors, what) in SKILLS.items():
        num = den = 0.0
        n = 0
        for sid, (vals, counts) in song_vals.items():
            v, w = vals[key]
            if v is None:
                continue
            w = min(1.0, w)
            num += w * v
            den += w
            n += counts[key]
        v = num / den if den else None
        values[key] = v
        idx = level_index(v, anchors)
        skills.append({"key": key, "label": label, "what": what, "value": None if v is None else round(v, 1),
                       "index": None if idx is None else round(idx, 2), "score": None if idx is None else round(25 * idx),
                       "level": None if idx is None else level_name(idx), "n": n, "anchors": anchors,
                       "inLevel": key in LEVEL_WEIGHTS})
    index = _index_of(values)
    per_song_idx = [i for i in (_index_of({k: v[0] for k, v in vals.items()}) for vals, _ in song_vals.values()) if i is not None]
    out["skills"] = skills
    out["pitch_blind"] = blind_pitch(full, horizon)
    out["level"] = _level_block(index, values, per_song_idx, len(window), len(per_song))
    if levels_only:
        return _clean(out)

    # ---- the detail behind the skills
    pooled = _pooled(window, voice, reg_lo, reg_hi, sung_lo, sung_hi, songs)
    out.update(pooled)
    _add_held(out, full)
    out["songs"] = _song_table(full, songs, library)
    out["trend"] = _trend(full, songs)
    from .jumps import build as build_jumps  # how far you move on each size of jump (jumps.py)
    out["jumps"] = build_jumps(data_dir, window, full, reg_lo, reg_hi)
    habit = _habit_octave(full)
    fits = _fit_library(library, voice, habit, full)
    findings = _findings(out, values, window, songs, fits)
    out["strengths"], out["weaknesses"] = findings["strengths"], findings["weaknesses"]
    out["suggestions"] = _suggestions(fits, findings, out, voice)
    out["warmups"] = _warmups(findings["weaknesses"], out)
    out["plan"] = _plan(findings, out, window, songs, library, fits, voice)
    out["library"] = len(library)
    from . import highnotes  # the pitch strip, shift area and key ladders (highnotes.py)
    out["highnotes"] = highnotes.build(takes, library, fits, now)
    if focus:
        out["progress"] = _progress(data_dir, settings, focus, takes, out, edge_zones, library, voice)
    return _clean(out)


# Evidence a single take needs before a skill counts as "best" or "needs work" for it.
_TAKE_EVIDENCE = {"pitch": 300, "steady": 2, "timing": 3, "attack": 3, "leaps": 2, "edges": 100, "expression": 1}


def _progress(data_dir, settings, focus, takes, out, edge_zones, library, voice) -> dict | None:
    """What one take did: your level now and before it, which skill it showed best and which needs
    work, and one next step (a key change or a line to loop, from the plan or the take itself)."""
    t = next((x for x in takes if x["id"] == focus), None)
    if t is None:
        return None
    counts = t["mode"] != "loop"
    # The change in level is only meaningful for your newest full take (older ones sit under later singing).
    latest = counts and t["created"] >= max(x["created"] for x in takes if x["mode"] != "loop")
    prog: dict = {"take_id": focus, "song_id": t["song_id"], "counts": counts, "latest": latest, "level": out["level"], "before": None,
                  "delta": None, "skills": [], "best": None, "needs": None, "next": None}
    if latest and out["level"]:
        prev = build_profile(data_dir, settings, exclude={focus}, levels_only=True).get("level")
        if prev:
            prog["before"] = {"name": prev["name"], "index": prev["index"]}
            prog["delta"] = round(100 * (out["level"]["index"] - prev["index"]))
    vals, cnt = _song_skill_values([t], edge_zones)
    for key, (label, anchors, what) in SKILLS.items():
        v = vals[key][0]
        idx = level_index(v, anchors)
        if idx is None or cnt[key] < _TAKE_EVIDENCE[key]:
            continue
        prog["skills"].append({"key": key, "label": label, "what": what, "value": round(v, 1), "index": round(idx, 2)})
    if len(prog["skills"]) >= 2:
        ranked = sorted(prog["skills"], key=lambda s: s["index"])
        if ranked[-1]["index"] - ranked[0]["index"] >= 0.15:
            prog["best"], prog["needs"] = ranked[-1]["key"], ranked[0]["key"]
    prog["next"] = _next_step(t, out, library, voice)
    return prog


def jump_spot(x: dict) -> dict:
    """A jump to drill: the time spans of the note you jump from and the note you land, so the
    practice screen can loop just that (about 1.5-4 s) and score the landing."""
    return {"kind": "jump", "ps": round(x["ps"], 3), "pe": round(x["pe"], 3), "s": round(x["t"], 3), "e": round(x["e"], 3),
            "midi": x["n"], "semis": x["semis"], "label": f"jump {'up' if x['semis'] > 0 else 'down'} to {note_name(x['to'])}"}


def note_spot(nt: dict) -> dict:
    """A single note to drill."""
    return {"kind": "note", "s": round(nt["s"], 3), "e": round(nt["e"], 3), "midi": nt["n"], "label": f"the {note_name(nt['midi'])}"}


def line_spot(t: dict, line: int) -> dict | None:
    """The one spot to drill in a line of a take: its worst jump if that missed by a quarter tone
    or more, else its shakiest held note. None when nothing stands out (loop the whole line)."""
    jumps = [x for x in t["intervals"] if x.get("line") == line and x["cls"] in ("skip", "leap", "wide")
             and not x["flip"] and not x["stayed"] and IN_TUNE_CENTS <= abs(x["land"]) <= NEAR_MISS]
    if jumps:
        return jump_spot(max(jumps, key=lambda x: abs(x["land"])))
    notes = [nt for nt in t["notes"] if nt.get("line") == line and nt["frames"] >= 15 and nt["inTune"] < 0.6
             and nt["own"] == nt["oct"] and abs(nt["bias"]) <= WRONG_NOTE and nt["e"] - nt["s"] >= 0.25]
    if notes:
        return note_spot(max(notes, key=lambda nt: nt["frames"] * (1 - nt["inTune"])))
    return None


def _next_step(t, out, library, voice) -> dict | None:
    """One thing to do after this take: the plan's key change for this song, else this take's
    weakest line (when in your range), else the plan's first song or loop. Never shows lyrics."""
    sid = t["song_id"]
    plan = [a for a in out.get("plan") or [] if a.get("song_id") in library]
    for a in plan:
        if a["song_id"] == sid and a["kind"] == "song" and a.get("shift"):
            return {**_strip(a), "reason": "key"}
    if sid in library:
        cands = []
        for ln in t["lines"]:
            if ln["frames"] < 60 or ln["coverage"] < 60 or ln["score"] >= 75:
                continue
            if voice:
                ns = [nt for nt in t["notes"] if nt.get("line") == ln["i"]]
                f = sum(nt["frames"] for nt in ns) or 1
                if sum(nt["frames"] for nt in ns if voice["low"] <= nt["midi"] <= voice["high"]) / f < 0.8:
                    continue
            cands.append(ln)
        if cands:
            ln = min(cands, key=lambda x: x["score"])
            step = {"kind": "loop", "reason": "line", "song_id": sid, "line": ln["i"], "t": ln["t"], "score": ln["score"],
                    "speed": _speed_for(t, ln), "minutes": 5}
            spot = line_spot(t, ln["i"])
            if spot:
                step["spot"] = spot
            return step
    for a in plan:
        if a["kind"] == "loop" or a.get("focus") == "train" or a["song_id"] != sid:
            return {**_strip(a), "reason": "plan"}
    return None


def _strip(a: dict) -> dict:
    """A plan item without the lyric snippet it carries for the Profile screen."""
    return {k: v for k, v in a.items() if k != "text"}


def _clean(o):
    """JSON-safe: numpy scalars to Python, NaN and infinity to None."""
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (bool, np.bool_)):
        return bool(o)
    if isinstance(o, (int, np.integer)):
        return int(o)
    if isinstance(o, (float, np.floating)):
        return float(o) if math.isfinite(o) else None
    return o


def _song_features(analysis: dict) -> dict | None:
    """What a song asks of you: jumps, long notes and entrances per minute, and where its melody sits."""
    notes = analysis.get("notes") or []
    prof = melody_profile(notes)
    if not prof:
        return None
    dur = max(30.0, float(analysis.get("duration") or 0))
    leaps = longs = entries = 0
    for k, nt in enumerate(notes):
        d = nt["e"] - nt["s"]
        longs += d >= 0.6
        prev = notes[k - 1] if k else None
        if prev is None or nt["s"] - prev["e"] >= 0.08:
            entries += d >= 0.12
        elif nt["s"] - prev["e"] <= MAX_LEGATO_GAP and abs(round(nt["n"]) - round(prev["n"])) >= 5:
            leaps += 1
    voiced = sum(nt["e"] - nt["s"] for nt in notes)
    key = analysis.get("key") or {}
    return {"profile": prof, "leaps_pm": 60 * leaps / dur, "long_pm": 60 * longs / dur, "entries_pm": 60 * entries / dur,
            "notes_ps": len(notes) / voiced if voiced else 0.0, "tempo": analysis.get("tempo"), "key": key.get("name"),
            "duration": dur}


def _library(data_dir: Path, songs: dict) -> dict:
    """Ready songs in your library with what each asks of you."""
    out = {}
    root = Path(data_dir) / "songs"
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        meta = songs.get(d.name) or _load_json(d / "song.json")
        if not meta or meta.get("status") != "ready" or not (d / "analysis.json").exists():
            continue
        songs.setdefault(d.name, meta)
        a_path = d / "analysis.json"
        key = ("lib", str(a_path), _mtime(a_path))
        feat = _cache.get(key)
        if feat is None:
            analysis = _load_json(a_path)
            feat = (_song_features(analysis) if analysis else None) or False
            _cache.put(key, feat)
        if feat:
            out[d.name] = {"id": d.name, "title": meta.get("title") or d.name, "artists": meta.get("artists") or [],
                           "image": meta.get("image"), **feat}
    return out


def _level_block(index, values, per_song_idx, n_takes, n_songs) -> dict | None:
    if index is None:
        return None
    base = int(min(3, math.floor(index)))
    name = LEVELS[base]
    nxt = LEVELS[base + 1] if base < 3 else None
    sd = float(np.std(per_song_idx, ddof=1)) if len(per_song_idx) >= 2 else None
    se = sd / math.sqrt(len(per_song_idx)) if sd is not None else None
    if n_takes >= 12 and n_songs >= 8 and se is not None and se <= 0.12:
        conf = "high"
    elif n_takes >= 5 and n_songs >= 3 and se is not None and se <= 0.25:
        conf = "medium"
    else:
        conf = "low"
    # More songs firm it up more than more takes of the same song, since songs differ.
    need_songs = max(0, 8 - n_songs, (math.ceil((sd / 0.12) ** 2) - n_songs) if sd else 0)
    need_takes = max(0, 12 - n_takes)
    if conf == "high":
        text = f"Based on your latest {n_takes} takes of {n_songs} songs, which agree closely."
    else:
        more = max(need_songs, 1 if need_takes else 0)
        text = (f"Based on {n_takes} take{'s' if n_takes != 1 else ''} of {n_songs} song{'s' if n_songs != 1 else ''}. "
                f"Sing {more} more song{'s' if more != 1 else ''} (different ones help most) to firm this up.")
    boundary = None
    near = round(index)
    if 1 <= near <= 3 and abs(index - near) < max(0.08, se or 0):
        boundary = f"You're right on the line between {LEVELS[near - 1]} and {LEVELS[near]}."
    to_next = []
    if nxt:
        for k in LEVEL_WEIGHTS:
            if values.get(k) is None:
                continue
            need = SKILLS[k][1][base + 1]
            to_next.append({"key": k, "label": SKILLS[k][0], "value": round(values[k], 1), "need": need,
                            "met": values[k] >= need})
    return {"name": name, "index": round(index, 2), "progress": round(min(1.0, index - base), 3) if base < 3 else 1.0,
            "next": nxt, "meaning": LEVEL_MEANING[name],
            "scale": [{"name": n, "meaning": LEVEL_MEANING[n]} for n in LEVELS],
            "confidence": {"label": conf, "se": None if se is None else round(se, 3), "summary": text,
                           "songs_needed": need_songs if conf != "high" else 0, "takes_needed": need_takes},
            "boundary": boundary, "toNext": to_next, "weights": LEVEL_WEIGHTS}


def _registers(window, lo, hi, with_edges: bool, songs) -> list[dict]:
    if lo is None or hi is None:
        return []
    span = max(3, hi - lo + 1)
    cuts = [lo + (g * span) // 3 for g in range(4)]
    groups = [("low", cuts[0], cuts[1] - 1), ("middle", cuts[1], cuts[2] - 1), ("high", cuts[2], hi)]
    if with_edges:
        groups = [("below", -999, lo - 1)] + groups + [("above", hi + 1, 999)]
    out = []
    for name, a, b in groups:
        frames = bias_f = 0
        it = bias = 0.0
        wrong = 0
        per_note: dict = {}
        per_song: Counter = Counter()
        for t in window:
            for nt in t["notes"]:
                if a <= nt["midi"] <= b and nt["own"] == nt["oct"]:
                    f = nt["frames"]
                    frames += f
                    it += f * nt["inTune"]
                    if abs(nt["bias"]) <= WRONG_NOTE:
                        bias_f += f
                        bias += f * nt["bias"]
                    else:
                        wrong += f
                    pn = per_note.setdefault(nt["midi"], [0, 0.0])
                    pn[0] += f
                    pn[1] += f * nt["inTune"]
                    per_song[t["song_id"]] += f
        if frames < 50:
            continue
        notes = sorted(((m, 100 * v[1] / v[0], v[0]) for m, v in per_note.items() if v[0] >= 60), key=lambda x: x[1])
        shown_lo = max(a, min(per_note)) if name == "below" else a
        shown_hi = min(b, max(per_note)) if name == "above" else b
        out.append({"name": name, "lo": shown_lo, "hi": shown_hi, "from": note_name(shown_lo), "to": note_name(shown_hi),
                    "frames": frames, "seconds": round(frames / 100), "inTune": 100 * it / frames, "bias": bias / bias_f if bias_f else 0.0,
                    "wrong": 100 * wrong / frames,
                    "songs": [sid for sid, _ in per_song.most_common(3)], "nsongs": len(per_song),
                    "worst": [{"midi": m, "name": note_name(m), "inTune": v} for m, v, _ in notes[:2]],
                    "best": [{"midi": m, "name": note_name(m), "inTune": v} for m, v, _ in notes[::-1][:2]]})
    return out


def _pooled(window, voice, reg_lo, reg_hi, sung_lo, sung_hi, songs) -> dict:
    out = {}
    # Your voice map: accuracy on each note you aim at, named in the octave you sang it.
    # Notes the scorer renamed (a reading implausible for your voice) are left out: their octave is a guess.
    acc: dict = {}
    for t in window:
        for nt in t["notes"]:
            if nt["own"] != nt["oct"]:
                continue
            a = acc.setdefault(nt["midi"], [0, 0.0, 0.0, set(), 0])
            a[0] += nt["frames"]
            a[1] += nt["frames"] * nt["inTune"]
            if abs(nt["bias"]) <= WRONG_NOTE:  # a note sung as a different note isn't "sharp" or "flat"
                a[2] += nt["frames"] * nt["bias"]
                a[4] += nt["frames"]
            a[3].add(t["song_id"])
    out["notes"] = [{"midi": m, "name": note_name(m), "frames": a[0], "inTune": 100 * a[1] / a[0],
                     "bias": a[2] / a[4] if a[4] else 0.0, "songs": len(a[3])} for m, a in sorted(acc.items()) if a[0] >= 30]
    total_frames = sum(a[0] for a in acc.values()) or 1
    overall_it = sum(a[1] for a in acc.values()) / total_frames * 100
    overall_bias = sum(a[2] for a in acc.values()) / (sum(a[4] for a in acc.values()) or 1)
    out["registers"] = _registers(window, reg_lo, reg_hi, bool(voice), songs)
    out["sungRegisters"] = _registers(window, sung_lo, sung_hi, False, songs)

    # Intervals: landing a note right after moving to it within a phrase. "reach" is the typical
    # error in the direction of the move (negative: you fell short), over the jumps you did make.
    ivs = [(t, x) for t in window for x in t["intervals"] if not x["flip"] and x.get("inRange", True)]
    classes = []
    for cls in ("repeat", "step", "skip", "leap", "wide"):
        for dirn in ((0,) if cls == "repeat" else (1, -1)):
            xs = [x for _, x in ivs if x["cls"] == cls and (dirn == 0 or (x["semis"] > 0) == (dirn > 0))]
            if len(xs) < 5:
                continue
            moved = [x for x in xs if not x["stayed"] and abs(x["land"]) <= WRONG_NOTE] or xs
            classes.append({"cls": cls, "dir": "up" if dirn > 0 else "down" if dirn < 0 else "same", "n": len(xs),
                            "inTune": _share(sum(abs(x["land"]) <= IN_TUNE_CENTS for x in xs), len(xs)),
                            "bias": float(np.median([x["land"] for x in moved])),
                            "reach": float(np.median([x["land"] * (1 if x["semis"] >= 0 else -1) for x in moved])),
                            "stayed": _share(sum(x["stayed"] for x in xs), len(xs)),
                            "wrong": _share(sum(not x["stayed"] and abs(x["land"]) > WRONG_NOTE for x in xs), len(xs))})
    worst = sorted((p for p in ivs if p[1]["cls"] in ("skip", "leap", "wide") and not p[1]["stayed"]
                    and IN_TUNE_CENTS < abs(p[1]["land"]) <= NEAR_MISS), key=lambda p: -abs(p[1]["land"]))
    out["intervals"] = {"classes": classes, "examples": [
        {"song_id": t["song_id"], "take": t["id"], "line": x["line"], "t": x["t"], "semis": x["semis"], "from": note_name(x["from"]),
         "to": note_name(x["to"]), "land": x["land"]} for t, x in worst[:12]]}

    # Sharp or flat, and where.
    def ctx(label, key, pick):
        f = b = 0.0
        for t in window:
            for nt in t["notes"]:
                if pick(nt) and abs(nt["bias"]) <= WRONG_NOTE and nt["own"] == nt["oct"]:
                    f += nt["frames"]
                    b += nt["frames"] * nt["bias"]
        return {"key": key, "label": label, "frames": int(f), "bias": b / f if f else None}

    contexts = [ctx(f"{g['name']} notes ({g['from']}–{g['to']})" if g["name"] not in ("below", "above")
                    else f"notes {'below' if g['name'] == 'below' else 'above'} your range",
                    "reg_" + g["name"], (lambda nt, g=g: g["lo"] <= nt["midi"] <= g["hi"])) for g in out["registers"]]
    contexts += [ctx("short notes", "short", lambda nt: nt["e"] - nt["s"] < 0.3),
                 ctx("long notes", "long", lambda nt: nt["e"] - nt["s"] >= 0.6),
                 ctx("the first note of a line", "first", lambda nt: nt.get("pos") == "first"),
                 ctx("the last note of a line", "last", lambda nt: nt.get("pos") == "last")]
    for name, sign in (("after jumping up", 1), ("after jumping down", -1)):
        xs = [x for _, x in ivs if x["semis"] * sign >= 3]
        contexts.append({"key": "after_up" if sign > 0 else "after_down", "label": name, "frames": len(xs) * 20,
                         "bias": float(np.median([x["land"] for x in xs])) if len(xs) >= 10 else None})
    drifts = [s["drift"] for t in window for s in t["sustains"]]
    out["tendencies"] = {"bias": overall_bias, "inTune": overall_it,
                         "contexts": [c for c in contexts if c["bias"] is not None and c["frames"] >= 200],
                         "drift": {"median": _median(drifts), "n": len(drifts)}}

    # Octave choices.
    latest_per_song = {}
    for t in window:
        if t["song_id"] not in latest_per_song or t["created"] > latest_per_song[t["song_id"]]["created"]:
            latest_per_song[t["song_id"]] = t
    oct_counts = Counter(t["octave"] for t in latest_per_song.values())
    flips_by_song = []
    for sid, t in latest_per_song.items():
        xs = [x for x in t["intervals"] if x["cls"] != "repeat"]
        fl = [x for x in xs if x["flip"]]
        if xs:
            flips_by_song.append({"song_id": sid, "flips": len(fl), "share": 100 * len(fl) / len(xs),
                                  "notes": [note_name(m) for m, _ in Counter(x["to"] for x in fl).most_common(2)]})
    flips_by_song.sort(key=lambda f: -f["flips"])
    all_iv = [x for t in latest_per_song.values() for x in t["intervals"] if x["cls"] != "repeat"]
    out_lo = sum(nt["frames"] for t in window for nt in t["notes"] if voice and nt["midi"] < voice["low"])
    out_hi = sum(nt["frames"] for t in window for nt in t["notes"] if voice and nt["midi"] > voice["high"])
    out["octave"] = {"counts": {str(k): v for k, v in sorted(oct_counts.items())},
                     "songs": [{"song_id": sid, "octave": t["octave"]} for sid, t in latest_per_song.items()],
                     "flipShare": _share(sum(x["flip"] for x in all_iv), len(all_iv)),
                     "flipSongs": [f for f in flips_by_song if f["flips"] >= 3][:4],
                     "belowRange": _share(out_lo, total_frames), "aboveRange": _share(out_hi, total_frames)}

    # Entrances (clean ones only: see measure_take).
    allons = [(t, o) for t in window for o in t["onsets"]]
    clean = [(t, o) for t, o in allons if o.get("clean")]
    d = np.array([o["delta"] for _, o in clean]) if clean else np.zeros(0)
    by_line: dict = {}
    for t, o in clean:
        if o["line"] is not None:
            by_line.setdefault((t["song_id"], o["line"]), []).append(o["delta"])
    worst_lines = sorted(((k, float(np.median(v))) for k, v in by_line.items() if len(v) >= 2 and abs(np.median(v)) > ON_TIME_S),
                         key=lambda kv: -abs(kv[1]))
    out["timing"] = {"n": len(clean), "all": len(allons),
                     "onTime": _share(int(np.sum(np.abs(d) <= ON_TIME_S)), len(d)),
                     "median": float(np.median(d)) if len(d) else None,
                     "spread": float(np.percentile(d, 75) - np.percentile(d, 25)) if len(d) >= 4 else None,
                     "early": _share(int(np.sum(d < -ON_TIME_S)), len(d)), "late": _share(int(np.sum(d > ON_TIME_S)), len(d)),
                     "missed": _share(sum(o["delta"] is None for _, o in allons), len(allons)),
                     "worstLines": [{"song_id": k[0], "line": k[1], "delta": v} for k, v in worst_lines[:4]]}

    # How you start long notes.
    lands = [(t, o) for t, o in allons if "land" in o]
    scoops_by_line = Counter((t["song_id"], o["line"]) for t, o in lands if o["scoop"] and o["line"] is not None)
    scoop_songs = Counter(t["song_id"] for t, o in lands if o["scoop"])
    land_songs = Counter(t["song_id"] for t, o in lands)
    out["attack"] = {"n": len(lands), "clean": _share(sum(o["land"] <= 0.12 and not o["scoop"] for _, o in lands), len(lands)),
                     "scoops": _share(sum(o["scoop"] for _, o in lands), len(lands)),
                     "landTime": _median([o["land"] for _, o in lands]),
                     "scoopSongs": [{"song_id": s, "share": 100 * c / land_songs[s]} for s, c in scoop_songs.most_common(3) if c >= 3],
                     "scoopLines": [{"song_id": k[0], "line": k[1], "count": c} for k, c in scoops_by_line.most_common(3) if c >= 2]}

    # Long notes.
    sus = [(t, s) for t in window for s in t["sustains"]]
    by_note: dict = {}
    for _, s in sus:
        if s.get("midi") is not None and abs(s["offset"]) <= 100:
            by_note.setdefault(s["midi"], []).append(s["wobble"])
    note_wob = sorted(((m, float(np.median(v)), len(v)) for m, v in by_note.items() if len(v) >= 3), key=lambda x: -x[1])
    worst_sus = sorted((p for p in sus if abs(p[1]["offset"]) <= 100 and p[1]["wobble"] <= 150), key=lambda p: -p[1]["wobble"])
    out["sustain"] = {"n": len(sus), "steady": _share(sum(s["wobble"] <= STEADY_CENTS for _, s in sus), len(sus)),
                      "wobble": _median([s["wobble"] for _, s in sus]), "drift": _median([s["drift"] for _, s in sus]),
                      "worstNotes": [{"midi": m, "name": note_name(m), "wobble": w, "n": n} for m, w, n in note_wob[:3]],
                      "bestNotes": [{"midi": m, "name": note_name(m), "wobble": w, "n": n} for m, w, n in note_wob[::-1][:3]],
                      "examples": [{"song_id": t["song_id"], "line": s["line"], "t": s["t"], "dur": s["dur"],
                                    "name": note_name(s["midi"]) if s.get("midi") is not None else "–", "wobble": s["wobble"]}
                                   for t, s in worst_sus[:5]]}

    # Vibrato and dynamics.
    measured = sum(t["vibrato"]["notes"] for t in window)
    users = sum((t["vibrato"]["userShare"] or 0) * t["vibrato"]["notes"] for t in window)
    refs = [t["vibrato"]["refShare"] for t in window if t["vibrato"]["refShare"] is not None]
    rated = [(t["vibrato"]["rate"], t["vibrato"]["extent"], (t["vibrato"]["userShare"] or 0) * t["vibrato"]["notes"])
             for t in window if t["vibrato"]["rate"]]
    wsum = sum(w for _, _, w in rated)
    out["vibrato"] = {"notes": measured, "share": _share(users, measured), "refShare": 100 * _mean(refs) if refs else None,
                      "rate": sum(r * w for r, _, w in rated) / wsum if wsum else None,
                      "extent": sum(e * w for _, e, w in rated) / wsum if wsum else None}
    dyn = [t["dynR"] for t in window if t.get("dynR") is not None]
    out["dynamics"] = {"r": _mean(dyn), "n": len(dyn)}
    cov = {sid: t["coverage"] for sid, t in latest_per_song.items()}
    out["coverage"] = {"mean": _mean(list(cov.values())),
                       "low": [{"song_id": s, "coverage": c} for s, c in sorted(cov.items(), key=lambda kv: kv[1]) if c < 75][:3]}
    return out


# ---- held notes: drift, vibrato and the breath link (heldnotes.py) ---------------------------
def _take_held(take: dict, analysis: dict, song: Song):
    """A take's held-note fit: the one voice.py stored after the re-measure, else fitted now. Fitting
    costs about 40 ms a take and the result is cached with the measured take, so older takes are
    computed lazily here rather than rewritten. None when the take has no re-measure."""
    h = take.get("held")
    if isinstance(h, dict) and h.get("v") == heldnotes.FORMAT:
        return h
    try:
        return heldnotes.held_for_take(analysis, take, song.adlib)
    except (KeyError, TypeError, ValueError, IndexError):
        return None


def _held_notes(takes: list[dict]) -> list[dict]:
    """Held-note records of full takes (a loop sings one note many times: that would count it again and again)."""
    return [n for t in takes if t["mode"] != "loop" for n in ((t.get("held") or {}).get("notes") or [])]


def _held_text(h: dict) -> dict:
    """The sentences for the Profile: sustain (how long notes drift, and why) and vibrato (against the originals)."""
    d, v = h["drift"], h["vibrato"]
    sus = []
    if d["median"] is not None:
        sus.append(f"Of {h['n']} notes held 1.2 s or longer, {round(d['sinkShare'])}% sink faster than 20¢ a second "
                   f"and {round(d['riseShare'])}% creep up faster than that"
                   + (f"; for the original singers, {round(d['refSinkShare'])}% sink." if d.get("refSinkShare") is not None else "."))
    bt = heldnotes.breath_text(h["breath"])
    if bt:
        sus.append(bt)
    vib = []
    if v["n"] >= 8 and v["rate"] is not None and v["share"] is not None:
        line = f"You use vibrato on {round(v['share'])}% of notes held 0.9 s or longer"
        if v["refShare"] is not None:
            line += f" (the originals {round(v['refShare'])}%)"
        line += f", at {v['rate']:.1f} Hz and ±{round(v['extent'])}¢"
        if v["refRate"] is not None:
            line += f"; theirs is about {v['refRate']:.1f} Hz and ±{round(v['refExtent'])}¢"
        vib.append(line + ".")
        if v["refRate"] is not None and v["rate"] < 5.0 and v["refRate"] - v["rate"] >= 0.8:
            vib.append("Yours is on the slow side: keep the air steady and let it speed up.")
        if v["lateShare"] is not None and v["refLateShare"] is not None and v["refLateShare"] - v["lateShare"] >= 15:
            vib.append(f"The originals let {round(v['refLateShare'])}% of their vibrato bloom after the first third of a second; yours does so {round(v['lateShare'])}% of the time.")
    return {"sustain": " ".join(sus), "vibrato": " ".join(vib)}


def _held_block(takes: list[dict]) -> dict | None:
    h = heldnotes.summarize(_held_notes(takes))
    if h is None:
        return None
    h["takes"] = len({t["id"] for t in takes if t["mode"] != "loop" and t.get("held")})
    h["text"] = _held_text(h)
    return h


def _add_held(out: dict, full: list[dict]) -> None:
    """Add the held-note picture to the sustain section and the vibrato readout (new keys only)."""
    h = _held_block(full)
    if h is None:
        return
    out.setdefault("sustain", {})["held"] = {k: h[k] for k in ("n", "takes", "drift", "breath")} | {"text": h["text"]["sustain"]}
    out.setdefault("vibrato", {})["held"] = h["vibrato"] | {"text": h["text"]["vibrato"]}


def held_overview(data_dir: Path, settings: dict) -> dict:
    """Just the held-note picture (the results page's coach line), without the rest of the profile."""
    takes, _ = load_takes(Path(data_dir), settings)
    h = _held_block([t for t in takes if t["mode"] != "loop"])
    return _clean(h) if h else {"n": 0}


def high_overview(data_dir: Path, settings: dict) -> dict:
    """Just the high-note plan (practice's key offer, the library cards), without the rest of the profile."""
    from . import highnotes
    takes, songs = load_takes(Path(data_dir), settings)
    voice = settings.get("vocal_range") or None
    if voice and (voice.get("low") is None or voice.get("high") is None):
        voice = None
    full = [t for t in takes if t["mode"] != "loop"]
    library = _library(Path(data_dir), songs)
    fits = _fit_library(library, voice, _habit_octave(full), full)
    return _clean(highnotes.build(takes, library, fits, time.time()))


def _take_values(t: dict) -> dict:
    sus = t["sustains"]
    clean = [o for o in t["onsets"] if o.get("clean")]
    return {"pitch": t["inTune"],
            "steady": _share(sum(s["wobble"] <= STEADY_CENTS for s in sus), len(sus)) if len(sus) >= 4 else None,
            "timing": _share(sum(abs(o["delta"]) <= ON_TIME_S for o in clean), len(clean)) if len(clean) >= 4 else None}


def _song_table(full, songs, library) -> list[dict]:
    by_song: dict = {}
    for t in full:
        by_song.setdefault(t["song_id"], []).append(t)
    out = []
    for sid, ts in by_song.items():
        meta = songs.get(sid) or {}
        best = max(ts, key=lambda t: t["inTune"])
        out.append({"song_id": sid, "title": meta.get("title") or sid, "artists": meta.get("artists") or [],
                    "image": meta.get("image"), "takes": len(ts), "first": ts[0]["inTune"], "latest": ts[-1]["inTune"],
                    "best": best["inTune"], "overall": ts[-1]["overall"], "bestOverall": max(t["overall"] or 0 for t in ts),
                    "octave": ts[-1]["octave"], "shift": ts[-1]["shift"], "last": ts[-1]["created"], "take": ts[-1]["id"],
                    "coverage": ts[-1]["coverage"], "available": sid in library})
    out.sort(key=lambda s: -s["latest"])
    return out


def _trend(full, songs) -> dict:
    points = []
    for t in full:
        v = _take_values(t)
        idx = _index_of(v)
        points.append({"t": t["created"], "song_id": t["song_id"], "take": t["id"], "inTune": round(t["inTune"], 1),
                       "overall": t["overall"], "index": None if idx is None else round(idx, 2)})
    sessions = []
    for p in points:
        if not sessions or p["t"] - sessions[-1]["end"] > SESSION_GAP:
            sessions.append({"start": p["t"], "end": p["t"], "takes": 0, "sum": 0.0})
        s = sessions[-1]
        s["end"] = p["t"]
        s["takes"] += 1
        s["sum"] += p["inTune"]
    for s in sessions:
        s["inTune"] = round(s.pop("sum") / s["takes"], 1)
    change = None
    if len(points) >= 6:
        k = min(5, len(points) // 2)
        a = float(np.mean([p["inTune"] for p in points[:k]]))
        b = float(np.mean([p["inTune"] for p in points[-k:]]))
        slope = float(np.polyfit(np.arange(len(points)), [p["inTune"] for p in points], 1)[0])
        change = {"first": a, "last": b, "n": k, "per10": slope * 10}
    reps = []
    by_song: dict = {}
    for t in full:
        by_song.setdefault(t["song_id"], []).append(t)
    for sid, ts in by_song.items():
        if len(ts) >= 2:
            reps.append({"song_id": sid, "takes": len(ts), "first": ts[0]["inTune"], "latest": ts[-1]["inTune"],
                         "delta": ts[-1]["inTune"] - ts[0]["inTune"]})
    reps.sort(key=lambda r: -r["delta"])
    return {"points": points, "sessions": sessions, "change": change, "repeats": reps,
            "repeatGain": _mean([r["delta"] for r in reps]) if reps else None}


def _habit_octave(full) -> int | None:
    """The octave you usually pick (as practice.js works it out from your recent full takes)."""
    counts = Counter(t["octave"] for t in full[-200:])
    total = sum(counts.values())
    if total < 3:
        return None
    top, c = counts.most_common(1)[0]
    return max(-1, min(1, top)) if c / total >= 0.6 else None


def _fit_library(library, voice, habit, full) -> list[dict]:
    """Every ready song with the key that suits your voice (as the practice screen suggests it),
    and how much of it fell outside your range the way you last sang it."""
    last = {}
    sung: dict = {}
    for t in full:
        last[t["song_id"]] = (t["shift"], t["octave"])
        s = sung.setdefault(t["song_id"], {"takes": 0, "best": 0.0, "latest": None})
        s["takes"] += 1
        s["best"] = max(s["best"], t["inTune"])
        s["latest"] = t["inTune"]
    out = []
    for sid, lib in library.items():
        sug = None
        top = low = now_out = None
        prof = lib["profile"]
        if voice:
            pref = last.get(sid, (0, None))[1]
            sug = suggest_key(prof, voice, True, None if pref is None else max(-1, min(1, pref)), habit)
            if sug:
                off = sug["shift"] + 12 * sug["octave"]
                span = voice["high"] - voice["low"] + 1
                top_from = voice["low"] + (2 * span) // 3
                low_to = voice["low"] + span // 3 - 1
                tot = prof["total"]
                top = sum(d for p, d in prof["pts"] if p + off >= top_from - 0.5) / tot
                low = sum(d for p, d in prof["pts"] if p + off <= low_to + 0.5) / tot
            if sid in last:
                off = last[sid][0] + 12 * last[sid][1]
                now_out = sum(d for p, d in prof["pts"] if p + off < voice["low"] - 0.5 or p + off > voice["high"] + 0.5) / prof["total"]
        out.append({"song_id": sid, "title": lib["title"], "artists": lib["artists"], "image": lib["image"],
                    "fit": None if not sug else {k: (round(v, 3) if isinstance(v, float) else v) for k, v in sug.items() if k != "zone"},
                    "top": top, "low": low, "nowOut": now_out, "last": last.get(sid),
                    "leaps_pm": lib["leaps_pm"], "long_pm": lib["long_pm"],
                    "entries_pm": lib["entries_pm"], "notes_ps": lib["notes_ps"], "sung": sung.get(sid)})
    return out


# ---- coaching: strengths, weak spots, what to sing and practise -----------------------------
ADVICE = {
    "high": "Aim for the centre of each high note and keep the air moving; if it strains, try the song a semitone or two lower.",
    "low": "Keep low notes light rather than pushing down for them.",
    "below": "Keep them light, or move the key up a little so they sit inside your range.",
    "above": "Ease up to them on an open vowel, or move the key down so they sit inside your range.",
    "middle": "Slow it down and match each note on the lanes before moving on.",
    "jumps_up": "Hear the top note in your head before you jump, and land in its centre without sliding.",
    "jumps_down": "Hear the low note before you drop and let it land fully: it's lower than it feels.",
    "jumps": "Hear the next note in your head before you move, and land in its centre without sliding.",
    "steady": "Keep the breath pressure even to the very end of each long note.",
    "early": "Wait for the singer: breathe in time with the music and start with them.",
    "late": "Take your breath a beat earlier so you're ready to start.",
    "vary": "Breathe in time with the music and start each line with the singer.",
    "scoops": "Picture the note, then start right on it instead of sliding up.",
    "sharp": "Relax the jaw and throat and let the note settle instead of pushing it up.",
    "flat": "Think “up” as you reach each note and keep the air flowing to the end of the line.",
    "flips": "Pick a key where the whole melody fits one octave.",
}


def _line_lookup(window) -> dict:
    """(song, line) -> that line's record in your latest take of the song."""
    out = {}
    for t in sorted(window, key=lambda t: t["created"]):
        for ln in t["lines"]:
            out[(t["song_id"], ln["i"])] = ln
    return out


def _latest_takes(window) -> dict:
    latest = {}
    for t in window:
        if t["song_id"] not in latest or t["created"] > latest[t["song_id"]]["created"]:
            latest[t["song_id"]] = t
    return latest


def _worst_line(window, score_fn, minimum=0.0):
    """The line where a weakness shows most over your recent takes of each song (summed, then
    divided by the square root of the takes, so a song you repeat counts a bit more than once):
    (the latest take of that song that has the line, line, score)."""
    per: dict = {}
    shown: dict = {}  # latest take that has the line: why()/spot() read their example from it
    count = Counter(t["song_id"] for t in window)
    for t in window:
        for line, sc in score_fn(t).items():
            if line is not None:
                per[(t["song_id"], line)] = per.get((t["song_id"], line), 0.0) + sc / math.sqrt(count[t["song_id"]])
                if (t["song_id"], line) not in shown or t["created"] > shown[(t["song_id"], line)]["created"]:
                    shown[(t["song_id"], line)] = t
    # Not simply the song's latest take: when that one lacks the line, why() found nothing and crashed the profile.
    best = max(((shown[k], k[1], sc) for k, sc in per.items() if sc > minimum), key=lambda x: x[2], default=None)
    return best


def _accum(pairs) -> dict:
    acc: dict = {}
    for k, v in pairs:
        acc[k] = acc.get(k, 0.0) + v
    return acc


def _speed_for(take, line_rec) -> str:
    """Practice speed for looping a line: slower for busy or badly sung lines (practice.js speeds)."""
    dur = max(0.5, (line_rec.get("end") or line_rec["t"] + 4) - line_rec["t"])
    busy = sum(1 for nt in take["notes"] if nt.get("line") == line_rec["i"]) / dur
    return "0.8" if busy >= 4 or line_rec["score"] < 50 else "0.9"


def _findings(p, values, window, songs, fits) -> dict:
    title = lambda sid: (songs.get(sid) or {}).get("title") or "a song"  # noqa: E731
    lines = _line_lookup(window)
    skills = {s["key"]: s for s in p["skills"]}
    idx = p["level"]["index"] if p.get("level") else 0
    overall = p["tendencies"]["inTune"]
    bias = p["tendencies"]["bias"]
    total = sum(n["frames"] for n in p["notes"]) or 1

    def line_ev(sid, i, note=""):
        rec = lines.get((sid, i))
        if rec is None:
            return None
        return {"song_id": sid, "title": title(sid), "line": i, "t": rec["t"], "text": rec["text"],
                "label": f"line {i + 1} · {_fmt_time(rec['t'])}", "note": note}

    def song_ev(sid, note=""):
        return {"song_id": sid, "title": title(sid), "note": note}

    def target(found, focus, why, spot=None):
        if not found:
            return None
        t, line, _ = found
        rec = lines.get((t["song_id"], line))
        if rec is None:
            return None
        out = {"song_id": t["song_id"], "line": line, "t": rec["t"], "text": rec["text"], "score": rec["score"],
               "speed": _speed_for(t, rec), "focus": focus, "why": why(t, line)}
        sp = spot(t, line) if spot else None
        if sp:
            out["spot"] = sp  # the exact jump or note, for "Drill this spot"
        return out

    weak, strong = [], []
    regs = {g["name"]: g for g in p["registers"]}

    # Registers: where in your range you're least and most accurate. A weak spot counts for more
    # the more of your singing it covers.
    for g in p["registers"]:
        if g["frames"] < 600:
            continue
        gap = overall - g["inTune"]
        if gap >= 8:
            edge = g["name"] in ("below", "above")
            if g["name"] == "below":
                head = f"Notes below your range ({g['to']} and lower)"
            elif g["name"] == "above":
                head = f"Notes above your range ({g['from']} and up)"
            else:
                head = f"Your {g['name']} notes ({g['from']}–{g['to']})"
            detail = f"In tune {_pct(g['inTune'])}% there, against {_pct(overall)}% overall"
            detail += f", usually {_cents(g['bias'])}." if abs(g["bias"]) >= 12 else "."
            if g["wrong"] >= 10:
                detail += f" {_pct(g['wrong'])}% of it came out as a different note altogether."
            if g["worst"]:
                detail += " Hardest: " + ", ".join(f"{w['name']} ({_pct(w['inTune'])}%)" for w in g["worst"]) + "."
            if g["name"] == "below" and p["octave"]["counts"].get("-1", 0):
                detail += (" They come from songs you sing an octave down, where the melody's lowest notes drop under your"
                           " range: a key a few semitones higher brings them back.")
            elif g["name"] == "above":
                detail += " A key a few semitones lower brings them back into your range."
            elif g["name"] == "high" and g["seconds"] < 60:
                detail += (f" You rarely sing up there ({g['seconds']} s across {g['nsongs']} song{'s' if g['nsongs'] != 1 else ''}),"
                           " so it's untrained rather than out of reach.")
            lo, hi = g["lo"], g["hi"]
            reg_note = lambda nt, lo=lo, hi=hi: (lo <= nt["midi"] <= hi and nt["own"] == nt["oct"]  # noqa: E731
                                                 and abs(nt["bias"]) <= WRONG_NOTE)
            found = None if edge else _worst_line(window, lambda t, reg_note=reg_note: _accum(
                (nt.get("line"), nt["frames"] * (1 - nt["inTune"])) for nt in t["notes"] if reg_note(nt)), 25)

            def why(t, line, reg_note=reg_note):
                ns = [nt for nt in t["notes"] if nt.get("line") == line and reg_note(nt)]
                f = sum(nt["frames"] for nt in ns) or 1
                it = sum(nt["inTune"] * nt["frames"] for nt in ns) / f * 100
                b = sum(nt["bias"] * nt["frames"] for nt in ns) / f
                names = sorted({nt["midi"] for nt in ns})
                where = note_name(names[0]) if len(names) == 1 else f"{note_name(names[0])}–{note_name(names[-1])}"
                return f"it sits on {where}, where you were {_pct(it)}% in tune" + (f", about {_cents(b)}" if abs(b) >= 15 else "")

            def spot(t, line, reg_note=reg_note):
                ns = [nt for nt in t["notes"] if nt.get("line") == line and reg_note(nt) and nt["e"] - nt["s"] >= 0.2]
                return note_spot(max(ns, key=lambda nt: nt["frames"] * (1 - nt["inTune"]))) if ns else None

            weak.append({"key": f"reg_{g['name']}", "skill": "edges", "focus": g["name"], "title": head, "detail": detail,
                         "severity": gap * min(1.0, g["frames"] / total / 0.15) ** 0.5,
                         "evidence": [song_ev(s) for s in g["songs"][:3]], "songs": g["songs"],
                         "target": target(found, g["name"], why, spot)})
        elif g["name"] not in ("below", "above") and g["frames"] >= 3000 and g["inTune"] >= overall + 3:
            best = ", ".join(b["name"] for b in g["best"])
            strong.append({"key": f"reg_{g['name']}", "skill": "pitch", "title": f"Your {g['name']} range ({g['from']}–{g['to']}) is home",
                           "detail": f"In tune {_pct(g['inTune'])}% there across {g['nsongs']} songs" + (f"; most reliable: {best}." if best else "."),
                           "magnitude": g["inTune"] - overall + 4, "evidence": [song_ev(s) for s in g["songs"][:3]]})

    # Range squeezed toward the middle: low notes sharp and higher notes flat.
    squeeze = None
    low_g = regs.get("low")
    ups = [regs[n] for n in ("middle", "high") if n in regs]
    up_f = sum(g["frames"] for g in ups)
    if low_g and low_g["frames"] >= 2000 and up_f >= 2000:
        up_b = sum(g["bias"] * g["frames"] for g in ups) / up_f
        if low_g["bias"] - up_b >= 20 and low_g["bias"] >= 5 and up_b <= -5:
            squeeze = {"low": low_g, "up_b": up_b, "up_from": ups[0]["from"], "spread": low_g["bias"] - up_b}

    # Sharp or flat habits, and where they show.
    if abs(bias) >= 10:
        word = "sharp" if bias > 0 else "flat"
        found = _worst_line(window, lambda t: _accum((nt.get("line"), nt["frames"] * max(0.0, nt["bias"] * (1 if bias > 0 else -1)) / 100)
                                                     for nt in t["notes"] if abs(nt["bias"]) <= WRONG_NOTE), 10)
        weak.append({"key": "bias", "skill": "pitch", "focus": word, "title": f"You tend to sing {word}",
                     "detail": f"On average you sit {_cents(bias)} across your songs. {ADVICE[word]}",
                     "severity": abs(bias) * 0.6, "evidence": [],
                     "target": target(found, word, lambda t, line: f"it runs {word} the most")})
    elif abs(bias) < 6 and not squeeze:
        strong.append({"key": "centred", "skill": "pitch", "title": "No sharp or flat habit",
                       "detail": f"On average you're within {max(1, abs(round(bias)))}¢ of the note, so your misses aren't a habit: "
                                 "they're specific notes and moves you can drill.", "magnitude": 5, "evidence": []})
    ctxs = [c for c in p["tendencies"]["contexts"] if not c["key"].startswith("reg_") and not c["key"].startswith("after_")
            and c["frames"] >= 500 and abs(c["bias"]) >= 15 and abs(c["bias"] - bias) >= 10]
    if ctxs:
        c = max(ctxs, key=lambda c: abs(c["bias"]))
        word = "sharp" if c["bias"] > 0 else "flat"
        sign = 1 if c["bias"] > 0 else -1
        pick = {"first": lambda nt: nt.get("pos") == "first", "last": lambda nt: nt.get("pos") == "last",
                "short": lambda nt: nt["e"] - nt["s"] < 0.3, "long": lambda nt: nt["e"] - nt["s"] >= 0.6}[c["key"]]
        found = _worst_line(window, lambda t: _accum((nt.get("line"), nt["frames"] * max(0.0, sign * nt["bias"]) / 100)
                                                     for nt in t["notes"] if pick(nt) and abs(nt["bias"]) <= WRONG_NOTE), 5)
        weak.append({"key": f"ctx_{c['key']}", "skill": "pitch", "focus": word, "title": f"You go {word} on {c['label']}",
                     "detail": f"About {_cents(c['bias'])} there, against {abs(round(bias))}¢ {'sharp' if bias > 0 else 'flat'} overall. "
                               + ("That's where breath runs short. " if c["key"] == "last" and word == "flat" else "") + ADVICE[word],
                     "severity": abs(c["bias"]) * 0.5, "evidence": [],
                     "target": target(found, word, lambda t, line, c=c, word=word: f"its {c['label'].replace('the ', '')} goes {word}")})

    # Jumps: landing a note after a jump of a 3rd or more, against after a step.
    cl = p["intervals"]["classes"]
    steps = [c for c in cl if c["cls"] == "step"]
    step_n = sum(c["n"] for c in steps)
    step_it = sum(c["inTune"] * c["n"] for c in steps) / step_n if step_n else None
    dirs = {}
    for dirn in ("up", "down"):
        xs = [c for c in cl if c["cls"] in ("skip", "leap", "wide") and c["dir"] == dirn]
        n = sum(c["n"] for c in xs)
        if n >= 10:
            dirs[dirn] = {"n": n, "inTune": sum(c["inTune"] * c["n"] for c in xs) / n,
                          "reach": sum(c["reach"] * c["n"] for c in xs) / n, "stayed": sum((c["stayed"] or 0) * c["n"] for c in xs) / n,
                          "wrong": sum((c["wrong"] or 0) * c["n"] for c in xs) / n}
    n_all = sum(d["n"] for d in dirs.values())
    if n_all >= 20 and step_it is not None:
        it_all = sum(d["inTune"] * d["n"] for d in dirs.values()) / n_all
        stayed = sum(d["stayed"] * d["n"] for d in dirs.values()) / n_all
        wrong = sum(d["wrong"] * d["n"] for d in dirs.values()) / n_all
        worst_dir = min(dirs, key=lambda k: (dirs[k]["reach"], dirs[k]["inTune"]))
        short = {k: d for k, d in dirs.items() if d["reach"] <= -15}
        if step_it - it_all >= 8 or short:
            head = f"Jumps {worst_dir} fall short" if worst_dir in short else "Landing after jumps"
            detail = f"After a jump of a 3rd or more you land in tune {_pct(it_all)}% of the time, against {_pct(step_it)}% after a step."
            for k, d in sorted(short.items(), key=lambda kv: kv[1]["reach"]):
                detail += f" Going {k}, you typically stop {abs(round(d['reach']))}¢ short (landing {'flat' if k == 'up' else 'sharp'})."
            if stayed >= 15:
                detail += f" On {_pct(stayed)}% of jumps you were still on the note before: moving late, or not making the jump."
            if wrong >= 10:
                detail += (f" {_pct(wrong)}% landed on a different note altogether (more than 1½ semitones off): those are"
                           " wrong notes to relearn, not tuning.")
            if squeeze:
                detail += (f" It's part of a wider pattern: your low notes ({squeeze['low']['from']}–{squeeze['low']['to']}) sit "
                           f"{_cents(squeeze['low']['bias'])} and notes from {squeeze['up_from']} up {_cents(squeeze['up_b'])}, as if you "
                           "squeeze the melody toward the middle of your voice.")
            sign = 1 if worst_dir == "up" else -1
            fell_short = worst_dir in short  # then show a jump that stopped short, not one that overshot
            near = lambda x, sign=sign, fs=fell_short: (  # noqa: E731
                x["cls"] in ("skip", "leap", "wide") and x["semis"] * sign > 0 and not x["flip"] and not x["stayed"]
                and abs(x["land"]) <= NEAR_MISS and (not fs or x["land"] * sign < 0))
            found = _worst_line(window, lambda t: _accum((x["line"], max(0.0, abs(x["land"]) - IN_TUNE_CENTS))
                                                         for x in t["intervals"] if near(x)), 60)

            def why(t, line):
                x = max((x for x in t["intervals"] if x["line"] == line and near(x)), key=lambda x: abs(x["land"]))
                return f"the jump {worst_dir} to {note_name(x['to'])} lands {_cents(x['land'])}"

            def spot(t, line, near=near):
                return jump_spot(max((x for x in t["intervals"] if x["line"] == line and near(x)), key=lambda x: abs(x["land"])))

            weak.append({"key": "jumps", "skill": "leaps", "focus": f"jumps_{worst_dir}" if worst_dir in short else "jumps",
                         "title": head, "detail": detail,
                         "severity": (max(step_it - it_all, -min(d["reach"] for d in dirs.values()) * 0.5) * min(1.0, n_all / 40) ** 0.5
                                      + (squeeze["spread"] * 0.15 if squeeze else 0)),
                         "evidence": [e2 for e2 in (line_ev(e["song_id"], e["line"], f"{e['from']}→{e['to']}: {_cents(e['land'])}")
                                                    for e in p["intervals"]["examples"] if e["line"] is not None
                                                    and e["semis"] * sign > 0 and (not fell_short or e["land"] * sign < 0)) if e2][:3],
                         "target": target(found, f"jumps_{worst_dir}", why, spot)})
            squeeze = None
    if squeeze:
        lg = squeeze["low"]
        found = _worst_line(window, lambda t: _accum(
            (nt.get("line"), nt["frames"] * max(0.0, (nt["bias"] if lg["lo"] <= nt["midi"] <= lg["hi"] else -nt["bias"])) / 100)
            for nt in t["notes"] if nt["midi"] >= lg["lo"] and nt["own"] == nt["oct"] and abs(nt["bias"]) <= WRONG_NOTE), 10)
        weak.append({"key": "squeeze", "skill": "pitch", "focus": "squeeze", "title": "Low notes sharp, higher notes flat",
                     "detail": f"Your low notes ({lg['from']}–{lg['to']}) sit {_cents(lg['bias'])} and notes from {squeeze['up_from']} up "
                               f"{_cents(squeeze['up_b'])}, as if you squeeze the melody toward the middle of your voice. "
                               "Reach a little further than feels natural: lower on low notes, higher on high ones.",
                     "severity": squeeze["spread"] * 0.4, "evidence": [],
                     "target": target(found, "squeeze", lambda t, line: "its low notes go sharp and its high notes flat")})

    # Long notes.
    s = p["sustain"]
    sk = skills["steady"]
    if s["n"] >= 15 and sk["index"] is not None:
        gap = idx - sk["index"]
        drift = s["drift"] or 0
        if gap >= 0.25 or (s["steady"] or 0) < 50:
            detail = f"You hold {_pct(s['steady'])}% of long notes steady (within ±25¢); a typical one wobbles ±{round(s['wobble'] or 0)}¢."
            if s["worstNotes"]:
                detail += " Shakiest on " + ", ".join(w["name"] for w in s["worstNotes"][:2]) + "."
            if abs(drift) >= 10:
                detail += f" They also {'sag flat' if drift < 0 else 'creep sharp'} as you hold them ({abs(round(drift))}¢ a second)."
            found = _worst_line(window, lambda t: _accum((x["line"], max(0.0, x["wobble"] - STEADY_CENTS) * x["dur"])
                                                         for x in t["sustains"] if abs(x["offset"]) <= 100 and x["wobble"] <= 150), 5)

            def why(t, line):
                xs = [x for x in t["sustains"] if x["line"] == line and abs(x["offset"]) <= 100 and x["wobble"] <= 150]
                x = max(xs, key=lambda x: x["wobble"])
                return f"the long {note_name(x['midi']) if x.get('midi') is not None else 'note'} at {_fmt_time(x['t'])} wobbles ±{round(x['wobble'])}¢"

            weak.append({"key": "steady", "skill": "steady", "focus": "steady", "title": "Long notes waver", "detail": detail,
                         "severity": max(gap, 0) * 15 + max(0.0, 50 - (s["steady"] or 0)) * 0.3,
                         "evidence": [e2 for e2 in (line_ev(e["song_id"], e["line"], f"{e['name']}: ±{round(e['wobble'])}¢")
                                                    for e in s["examples"] if e["line"] is not None) if e2][:3],
                         "target": target(found, "steady", why)})
        elif sk["index"] >= idx + 0.3:
            strong.append({"key": "steady", "skill": "steady", "title": "Steady long notes",
                           "detail": f"You hold {_pct(s['steady'])}% of long notes within ±25¢.", "magnitude": (sk["index"] - idx) * 15,
                           "evidence": []})

    # Entrances (clean ones: you started from silence).
    tm = p["timing"]
    sk = skills["timing"]
    if tm["n"] >= 15 and sk["index"] is not None:
        med = tm["median"] or 0
        gap = idx - sk["index"]
        focus = "early" if med <= -0.08 else "late" if med >= 0.08 else "vary"
        if focus != "vary" or gap >= 0.3:
            head = {"early": "You come in early", "late": "You come in late", "vary": "Entrances vary"}[focus]
            detail = (f"Your entrances are typically {abs(round(med * 1000))} ms {focus}; " if focus != "vary" else "") + \
                f"{_pct(tm['onTime'])}% land within 150 ms of the singer."
            found = _worst_line(window, lambda t: _accum((o["line"], max(0.0, abs(o["delta"]) - ON_TIME_S) * 1000)
                                                         for o in t["onsets"] if o.get("clean")), 40)

            def why(t, line):
                o = max((o for o in t["onsets"] if o.get("clean") and o["line"] == line), key=lambda o: abs(o["delta"]))
                return f"you came in {abs(round(o['delta'] * 1000))} ms {'early' if o['delta'] < 0 else 'late'}"

            weak.append({"key": "timing", "skill": "timing", "focus": focus, "title": head, "detail": detail + " " + ADVICE[focus],
                         "severity": max(gap, 0) * 15 + (abs(med) * 60 if focus != "vary" else 0),
                         "evidence": [e2 for e2 in (line_ev(w["song_id"], w["line"], f"{abs(round(w['delta'] * 1000))} ms {'early' if w['delta'] < 0 else 'late'}")
                                                    for w in tm["worstLines"]) if e2][:3],
                         "target": target(found, focus, why)})
        elif sk["index"] >= idx + 0.3:
            strong.append({"key": "timing", "skill": "timing", "title": "Entrances on time",
                           "detail": f"{_pct(tm['onTime'])}% of your entrances land within 150 ms of the singer"
                                     + (f" (typically {abs(round(med * 1000))} ms {'early' if med < 0 else 'late'})." if abs(med) >= 0.02 else "."),
                           "magnitude": (sk["index"] - idx) * 15, "evidence": []})

    # Starting notes: scoops and slow settling.
    a = p["attack"]
    sk = skills["attack"]
    if a["n"] >= 15 and sk["index"] is not None:
        gap = idx - sk["index"]
        scoops = a["scoops"] or 0
        if scoops >= 20 or (a["landTime"] or 0) >= 0.12 or gap >= 0.3:
            detail = f"You land {_pct(a['clean'])}% of long notes cleanly (within 120 ms, no scoop)."
            if scoops >= 10:
                detail += f" On {_pct(scoops)}% you start below the note and slide up."
            detail += f" A typical note takes {round((a['landTime'] or 0) * 1000)} ms to settle. {ADVICE['scoops']}"
            found = _worst_line(window, lambda t: _accum((o["line"], 1.0 if o["scoop"] else 0.3) for o in t["onsets"]
                                                         if "land" in o and (o["scoop"] or o["land"] > 0.12)), 1.2)

            def why(t, line):
                takes = [x for x in window if x["song_id"] == t["song_id"]]
                os_ = [o for x in takes for o in x["onsets"] if o["line"] == line and "land" in o and (o["scoop"] or o["land"] > 0.12)]
                sc = sum(o["scoop"] for o in os_)
                across = f" across {len(takes)} takes" if len(takes) > 1 else ""
                slow = len(os_) - sc
                parts = ([f"you scooped up into notes {sc} time{'s' if sc != 1 else ''}"] if sc else []) + \
                    ([f"{slow} note{'s' if slow != 1 else ''} took over 120 ms to settle"] if slow else [])
                return " and ".join(parts) + across

            weak.append({"key": "attack", "skill": "attack", "focus": "scoops",
                         "title": "You scoop up into notes" if scoops >= 15 else "Notes take a moment to settle", "detail": detail,
                         "severity": max(gap, 0) * 12 + max(0.0, scoops - 12) * 0.4 + max(0.0, ((a["landTime"] or 0) - 0.1) * 100),
                         "evidence": [e2 for e2 in (line_ev(l["song_id"], l["line"], f"{l['count']} scoops") for l in a["scoopLines"]) if e2][:3],
                         "target": target(found, "scoops", why)})
        elif sk["index"] >= idx + 0.3:
            strong.append({"key": "attack", "skill": "attack", "title": "Clean note starts",
                           "detail": f"You land {_pct(a['clean'])}% of long notes within 120 ms, rarely scooping ({_pct(scoops)}%).",
                           "magnitude": (sk["index"] - idx) * 15, "evidence": []})

    # Octave switches mid-song.
    o = p["octave"]
    if (o["flipShare"] or 0) >= 4 and o["flipSongs"]:
        f0 = o["flipSongs"][0]
        weak.append({"key": "flips", "skill": "edges", "focus": "flips", "title": "You switch octaves mid-song",
                     "detail": f"On {_pct(o['flipShare'])}% of moves between notes you changed octave instead of following the melody, "
                               f"most in {_quote(title(f0['song_id']))}" + (f" (around {' and '.join(f0['notes'])})" if f0["notes"] else "")
                               + ". The melody crosses the edge of your range there. " + ADVICE["flips"],
                     "severity": (o["flipShare"] or 0) * 0.8,
                     "evidence": [song_ev(f["song_id"], f"{f['flips']} switches") for f in o["flipSongs"][:3]], "target": None,
                     "songs": [f["song_id"] for f in o["flipSongs"]]})

    # Expression and vibrato.
    dyn = p["dynamics"]
    if dyn["n"] >= 3 and (dyn["r"] or 0) >= 0.45:
        strong.append({"key": "dynamics", "skill": "expression", "title": "You follow the song's dynamics",
                       "detail": f"Your loud and soft lines track the original's (r = {dyn['r']:.1f} across {dyn['n']} takes): "
                                 "you sing with the song's shape, not just its notes.",
                       "magnitude": 3 + (dyn["r"] - 0.4) * 15, "evidence": []})
    v = p["vibrato"]
    if (v["share"] or 0) >= 10 and v["rate"] and 4.5 <= v["rate"] <= 7:
        strong.append({"key": "vibrato", "skill": "expression", "title": "A natural vibrato",
                       "detail": f"You use vibrato on {_pct(v['share'])}% of long notes at {v['rate']:.1f} Hz, a healthy natural speed"
                                 + (f" (the original singers: {_pct(v['refShare'])}%)." if v["refShare"] is not None else "."),
                       "magnitude": 4, "evidence": []})

    # Progress with practice, and your best song.
    tr = p["trend"]
    if tr["repeatGain"] is not None and len(tr["repeats"]) >= 2 and tr["repeatGain"] >= 2:
        r0 = tr["repeats"][0]
        strong.append({"key": "improve", "skill": "pitch", "title": "You improve fast with practice",
                       "detail": f"On songs you've sung again, your in-tune share rose {round(tr['repeatGain'])} points on average "
                                 f"(best: {_quote(title(r0['song_id']))}, {_pct(r0['first'])}% → {_pct(r0['latest'])}%).",
                       "magnitude": tr["repeatGain"] + 2, "evidence": [song_ev(r["song_id"], f"{_pct(r['first'])}% → {_pct(r['latest'])}%")
                                                                       for r in tr["repeats"][:3] if r["delta"] > 0]})
    if p["songs"]:
        b = max(p["songs"], key=lambda s: s["latest"])
        strong.append({"key": "best_song", "skill": "pitch", "title": f"Best song: {_quote(b['title'])}",
                       "detail": f"{_pct(b['latest'])}% in tune on your latest take" + (f" ({b['takes']} takes)." if b["takes"] > 1 else "."),
                       "magnitude": 2.5, "evidence": [song_ev(b["song_id"])]})

    for f in weak + strong:  # the same line can turn up from several takes
        keys = set()
        f["evidence"] = [e for e in f["evidence"] if not ((e["song_id"], e.get("line")) in keys or keys.add((e["song_id"], e.get("line"))))]
    weak.sort(key=lambda f: -f["severity"])
    strong.sort(key=lambda f: -f["magnitude"])
    seen = set()
    weak = [f for f in weak if f["severity"] >= 3 and not (f["focus"] in seen or seen.add(f["focus"]))][:5]
    return {"weaknesses": weak, "strengths": strong[:3]}


def _key_text(fit, brackets: bool = False) -> str:
    """'key +3, an octave down' (or 'key +3 (an octave down)' mid-sentence)."""
    if not fit:
        return ""
    key = f"key {'+' if fit['shift'] > 0 else '−'}{abs(fit['shift'])}" if fit["shift"] else ""
    octave = ("an octave down" if fit["octave"] < 0 else "an octave up") if fit["octave"] else ""
    if key and octave:
        return f"{key} ({octave})" if brackets else f"{key}, {octave}"
    return key or octave or "as written"


def _suggestions(fits, findings, p, voice) -> dict:
    """Songs from your library: ones that fit your voice, ones that train your top weak spot, and
    ones that show off what you do well."""
    good = [f for f in fits if f["fit"] and f["fit"]["outRange"] <= 0.05]
    out = {"fits": [], "trains": [], "shows": [], "focus": None, "strength": None}
    if not fits:
        return out
    for f in sorted(good, key=lambda f: f["fit"]["cost"])[:3]:
        where = f"{note_name(f['fit']['p10'])}–{note_name(f['fit']['p90'])}"
        kt = _key_text(f["fit"], True)
        reason = (f"At {kt} it sits {where}, inside your comfortable range." if kt != "as written"
                  else f"As written it sits {where}, inside your comfortable range.")
        out["fits"].append({**_song_card(f), "key": _key_text(f["fit"]), "why": reason})
    weak = findings["weaknesses"][0] if findings["weaknesses"] else None
    if weak:
        focus = weak["focus"]
        pool = [f for f in good if f["fit"]["outZone"] <= 0.3] or good
        pick, why = [], ""
        if focus in ("high", "above"):
            pick = sorted([f for f in good if 0.08 <= (f["top"] or 0) <= 0.45], key=lambda f: -(f["top"] or 0))
            why = "Touches the top of your range without living there: {top}% of it is up high."
        elif focus in ("below", "low"):
            pick = sorted([f for f in good if (f["low"] or 0) >= 0.15 and f["fit"]["outRange"] <= 0.02], key=lambda f: -(f["low"] or 0))
            why = "Works your low notes while staying inside your range."
        elif focus.startswith("jumps"):
            pick = sorted(pool, key=lambda f: -f["leaps_pm"])
            why = "Lots of jumps ({leaps} a minute) to practise landing."
        elif focus in ("steady", "scoops", "sharp", "flat"):
            pick = sorted(pool, key=lambda f: -f["long_pm"])
            why = "Plenty of long notes ({longs} a minute) to practise " + (
                "holding steady." if focus == "steady" else "starting cleanly." if focus == "scoops" else "tuning.")
        elif focus in ("early", "late", "vary"):
            pick = sorted(pool, key=lambda f: -f["entries_pm"])
            why = "Many entrances ({entries} a minute) to practise coming in with the singer."
        elif focus == "flips":
            pick = [f for f in fits if f["song_id"] == weak.get("song") and f["fit"]]
            why = "Try it at {key} so the whole melody sits in one octave."
        for f in pick[:2]:
            out["trains"].append({**_song_card(f), "key": _key_text(f["fit"]), "why": why.format(
                top=_pct(100 * (f["top"] or 0)), leaps=round(f["leaps_pm"]), longs=round(f["long_pm"]),
                entries=round(f["entries_pm"]), key=_key_text(f["fit"]))})
        out["focus"] = weak["title"]
    sung = sorted([f for f in fits if f["sung"]], key=lambda f: -f["sung"]["best"])
    for f in sung[:2]:
        out["shows"].append({**_song_card(f), "key": _key_text(f["fit"]),
                             "why": f"Your best here is {_pct(f['sung']['best'])}% in tune: sing it to warm up your confidence, then try to beat it."})
    if findings["strengths"]:
        out["strength"] = findings["strengths"][0]["title"]
    return out


def _song_card(f) -> dict:
    return {"song_id": f["song_id"], "title": f["title"], "artists": f["artists"], "image": f["image"],
            "fit": f["fit"], "sung": f["sung"]}


WARMUPS = {
    "high": ("Sirens to the top", 3, "Lip-trill or hum a slow siren from {zlo} up to {top} and back, 5 times. Then sing "
                                     "5-note scales (1-2-3-4-5-4-3-2-1) starting on {t4}, {t3} and {t2}, checking the tuner."),
    "above": ("Sirens to the top", 3, "Lip-trill or hum a slow siren from {zlo} up to {top} and back, 5 times, staying light at the top."),
    "low": ("Easy low notes", 2, "Sing descending 5-note scales on “mm” or “oh” ending on {l2}, {l1} and {bottom}: light and "
                                 "relaxed, never pushed. Stop at the lowest note that still sounds clear."),
    "below": ("Easy low notes", 2, "Sing descending 5-note scales on “mm” or “oh” ending on {l2}, {l1} and {bottom}: light and "
                                   "relaxed, never pushed. Below {bottom} your voice thins out, so that's where to change key instead."),
    "middle": ("Match the note", 2, "Play a song paused on the practice screen and use the tuner: sing {zlo}, {zmid} and {zhi} on “ah”, "
                                    "landing each within ±25¢ before you move on."),
    "jumps_up": ("Interval jumps", 3, "On “ah”, sing 1–5–1, then 1–8–1 (an octave) starting on {zlo}, then on {zmid}. Land the top "
                                      "note dead centre with no slide; check it on the tuner."),
    "jumps": ("Interval jumps", 3, "On “ah”, sing 1–5–1, then 1–8–1 (an octave) starting on {zlo}, then on {zmid}, up and back down. "
                                   "Land each note dead centre with no slide; check it on the tuner."),
    "jumps_down": ("Interval drops", 3, "On “ah”, sing 5–1, then 8–1 coming down from {zhi} and from {zmid}. Aim a little lower "
                                        "than feels natural: your drops tend to land sharp."),
    "steady": ("Long-note holds", 3, "The practice screen's tuner keeps listening while the song is paused. Hold {zlo}, {zmid} and {zhi} "
                                     "for 8 seconds each on “oo”, keeping the needle inside ±25¢. Three rounds."),
    "scoops": ("On-pitch starts", 2, "Sing short “nee” or “hah” notes on {zmid}, each starting exactly on pitch, then 3-note patterns. "
                                     "If you hear a slide up, stop and restart that note."),
    "early": ("Breathe with the beat", 2, "Play a song you know, tap the beat and breathe in on the beat before each line. Say the first word "
                                          "exactly with the singer."),
    "late": ("Breathe with the beat", 2, "Play a song you know, tap the beat and breathe in on the beat before each line. Say the first word "
                                         "exactly with the singer."),
    "vary": ("Breathe with the beat", 2, "Play a song you know, tap the beat and breathe in on the beat before each line. Say the first word "
                                         "exactly with the singer."),
    "sharp": ("Relaxed tone", 2, "Hum a slow 5-note scale on {zmid} with a loose jaw, then open to “ah” without pushing, letting each "
                                 "note settle onto the pitch."),
    "flat": ("Bright and supported", 2, "Sing “ng” sirens, then 5-note scales on {zmid} with steady air to the end of each phrase, "
                                        "thinking slightly up into every note."),
    "flips": ("Smooth the switch", 3, "Slide on “ng” or a lip trill slowly up and down through {zhi}, keeping one continuous tone "
                                      "instead of flipping."),
}


def _warmups(weaknesses, p) -> list[dict]:
    v = p.get("voice") or {}
    low, high = v.get("low"), v.get("high")
    if low is None or high is None:
        return []
    zone = v.get("zone") or {"lo": low + 1, "hi": high - 3}
    names = {"zlo": note_name(zone["lo"]), "zmid": note_name((zone["lo"] + zone["hi"]) // 2), "zhi": note_name(zone["hi"]),
             "top": note_name(high), "t2": note_name(high - 2), "t3": note_name(high - 3), "t4": note_name(high - 4),
             "bottom": note_name(low), "l1": note_name(low + 1), "l2": note_name(low + 2)}
    out, seen = [], set()
    for w in weaknesses:
        spec = WARMUPS.get(w["focus"])
        if not spec or spec[0] in seen:
            continue
        seen.add(spec[0])
        out.append({"title": spec[0], "minutes": spec[1], "detail": spec[2].format(**names), "for": w["title"]})
    if len(out) < 2 and "Long-note holds" not in seen:
        spec = WARMUPS["steady"]
        out.append({"title": spec[0], "minutes": spec[1], "detail": spec[2].format(**names), "for": "Every session"})
    return out[:3]


def _plan(findings, p, window, songs, library, fits, voice) -> list[dict]:
    """Your next session, in order: a warm-up, the loops and key changes that fix your top weak
    spots, a song that trains the biggest one, and a song you're good at to finish."""
    title = lambda sid: (songs.get(sid) or {}).get("title") or "a song"  # noqa: E731
    by_id = {f["song_id"]: f for f in fits}
    used = set()

    def loop_item(w):
        tg = w.get("target")
        if not tg or tg["song_id"] not in library or (tg["song_id"], tg["line"]) in used:
            return None
        used.add((tg["song_id"], tg["line"]))
        sp = tg.get("spot")
        what = (f"Drill {'the ' if sp['kind'] == 'jump' else ''}{sp['label']} in line {tg['line'] + 1}" if sp
                else f"Loop line {tg['line'] + 1}")
        item = {"kind": "loop", "focus": w["key"], "minutes": 5,
                "title": f"{what} of {_quote(title(tg['song_id']))} at {int(float(tg['speed']) * 100)}% speed",
                "detail": f"{tg['why'][0].upper()}{tg['why'][1:]}. {ADVICE.get(tg['focus'], '')}".strip(),
                "why": w["title"], "song_id": tg["song_id"], "line": tg["line"], "t": tg["t"], "text": tg["text"],
                "speed": tg["speed"], "score": tg["score"]}
        if sp:
            item["spot"] = sp
        return item

    def key_item(w):
        # Notes outside your range: the fix is a key, not more practice.
        for sid in w.get("songs") or []:
            f = by_id.get(sid)
            if not f or not f["fit"] or f["nowOut"] is None or sid in used:
                continue
            fit = f["fit"]
            if f["nowOut"] >= 0.05 and fit["outRange"] <= f["nowOut"] - 0.03 and (fit["shift"], fit["octave"]) != tuple(f["last"] or ()):
                used.add(sid)
                where = "in its original key and octave" if not fit["shift"] and not fit["octave"] else f"at {_key_text(fit, True)}"
                rest = "all of it fits" if fit["outRange"] < 0.01 else f"only {_pct(100 * fit['outRange'])}% doesn't"
                return {"kind": "song", "focus": w["key"], "minutes": 4, "title": f"Sing {_quote(f['title'])} {where}",
                        "detail": f"The way you last sang it, {_pct(100 * f['nowOut'])}% of the melody sat outside your range. "
                                  f"{where[0].upper()}{where[1:]}, {rest}, so your effort goes into tuning instead of reaching. "
                                  "The key chip on the practice screen suggests the same key.",
                        "why": w["title"], "song_id": sid, "key": _key_text(fit), "shift": int(fit["shift"])}
        return None

    def weakest_line():
        latest = sorted(_latest_takes(window).values(), key=lambda t: -t["created"])[:4]
        cands = []
        for t in latest:
            if t["song_id"] not in library:
                continue
            for ln in t["lines"]:
                if ln["frames"] < 60 or ln["coverage"] < 60 or (t["song_id"], ln["i"]) in used:
                    continue
                if voice:
                    ns = [nt for nt in t["notes"] if nt.get("line") == ln["i"]]
                    f = sum(nt["frames"] for nt in ns) or 1
                    if sum(nt["frames"] for nt in ns if voice["low"] <= nt["midi"] <= voice["high"]) / f < 0.8:
                        continue  # mostly out of range: a key problem, not a practice one
                cands.append((t, ln))
        if not cands:
            return None
        t, ln = min(cands, key=lambda c: c[1]["score"])
        if ln["score"] >= 75:
            return None
        used.add((t["song_id"], ln["i"]))
        note = ""
        if ln.get("wrongNotes"):
            n_w = ln["wrongNotes"]
            note = f" {n_w} of its notes came out as a different note: listen to the original first (Listen first in the loop panel)."
        elif ln.get("worst") and 30 <= abs(ln["worst"]["bias"]) <= WRONG_NOTE:
            note = f" Its {note_name(ln['worst']['midi'])} lands {_cents(ln['worst']['bias'])}."
        speed = _speed_for(t, ln)
        item = {"kind": "loop", "focus": "line", "minutes": 5,
                "title": f"Loop line {ln['i'] + 1} of {_quote(title(t['song_id']))} at {int(float(speed) * 100)}% speed",
                "detail": f"Your weakest line in a song you sang recently (it scored {ln['score']}).{note} "
                          "Loop it until it scores 75, then sing the song through.",
                "why": "Weakest recent line", "song_id": t["song_id"], "line": ln["i"], "t": ln["t"], "text": ln["text"],
                "speed": speed, "score": ln["score"]}
        spot = line_spot(t, ln["i"])
        if spot:
            item["spot"] = spot
        return item

    plan = []
    if p.get("warmups"):
        w = p["warmups"][0]
        plan.append({"kind": "warmup", "focus": "warmup", "minutes": w["minutes"], "title": f"Warm up: {w['title'].lower()}",
                     "detail": w["detail"], "why": w["for"]})
    for w in findings["weaknesses"][:2]:
        item = key_item(w) if w["focus"] in ("below", "above", "flips") else loop_item(w)
        if item:
            plan.append(item)
    sug = p.get("suggestions") or {}
    trains = [s for s in sug.get("trains") or [] if s["song_id"] not in used]
    if trains:
        s = trains[0]
        used.add(s["song_id"])
        keyed = s["key"] and s["key"] != "as written"
        plan.append({"kind": "song", "focus": "train", "minutes": 4,
                     "title": f"Sing {_quote(s["title"])}" + (f" at {_key_text(by_id[s["song_id"]]["fit"], True)}" if keyed else ""),
                     "detail": s["why"] + (" The key chip on the practice screen suggests the same key." if keyed else ""),
                     "why": sug.get("focus") or "", "song_id": s["song_id"], "key": s["key"]})
    if len(plan) < 4:
        item = weakest_line()
        if item:
            plan.append(item)
    shows = [s for s in sug.get("shows") or [] if s["song_id"] not in used]
    if shows:
        s = shows[0]
        plan.append({"kind": "song", "focus": "show", "minutes": 4, "title": f"Finish with {_quote(s['title'])}",
                     "detail": s["why"], "why": "Play to your strengths", "song_id": s["song_id"]})
    if len(plan) < 3:
        for s in sug.get("fits") or []:
            if s["song_id"] not in used:
                plan.append({"kind": "song", "focus": "fit", "minutes": 4, "title": f"Sing {_quote(s['title'])}",
                             "detail": s["why"], "why": "Fits your voice", "song_id": s["song_id"]})
                break
    return plan[:5]
