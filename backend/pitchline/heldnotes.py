"""Why your held notes sink, measured per note.

Every held note (0.6 s or longer) is cut down to its stable middle and fitted with

    pitch(t) = a + b*t + A*sin(2*pi*f*t + phi)

by least squares, over a grid of f from 4 to 8 Hz. b is the drift (cents per second); A and f are
the vibrato, kept only when the sinusoid explains enough of what the straight line leaves. The
same fit runs on the original vocal over the same note, so each result can be judged against what
the original singer did. The loudness slope (dB/s, from the CREPE re-measure's level line) is the
other half: pitch rises with breath pressure (Titze 1989), so when your volume fades and your
pitch falls together, the note sinks because the air runs out, not because you mis-hear it.

All times are real seconds in the user's take: at 80% practice speed a note lasts 1/0.8 as long.
No lyrics are read or stored here: only note indices, times and numbers.
"""
from __future__ import annotations

import math

import numpy as np

HOP = 0.01
MIN_NOTE_S = 0.6        # held notes: the profile's "long notes" (and scoring's) start here
HEAD_S = 0.12           # the attack and its scoop are not the held part
TAIL_S = 0.06           # nor is the release
MIN_FIT_S = 0.4         # drift needs at least this much stable middle...
MIN_VIB_S = 0.6         # ...and vibrato needs 2+ cycles at 4 Hz
MIN_COVER = 0.7         # share of the middle that must be voiced
F_GRID = np.arange(4.0, 8.0001, 0.1)
VIB_GAIN = 0.3          # the sinusoid must explain this share of what the straight line leaves
VIB_MIN_A = 12.0        # cents: smaller is jitter, not vibrato
VIB_MAX_A = 200.0       # cents: wider is a slide or a crack
STABLE_C = 75.0         # cents from the note's middle: further out is still moving onto or off the note
OUTLIER_C = 250.0       # a reading this far from the line is a tracker slip, not singing
FAST_SINK = -20.0       # c/s: "falls faster than 20 c/s" (the profile's long-note sag line)
SUMMARY_MIN_D = 1.2     # s: drift and the breath link are judged on notes this long; a slope over a shorter
                        # middle is mostly measurement noise (it shrinks the correlation toward 0)
VIBRATO_MIN_D = 0.9     # s: enough cycles to see a vibrato and when it starts
BREATH_R = 0.4          # loudness-vs-pitch correlation that says "breath", with at least...
BREATH_N = 20           # ...this many held notes
FORMAT = 1


def _round(x, d=1):
    return None if x is None or not math.isfinite(x) else round(float(x), d)


def fit_note(t: np.ndarray, y: np.ndarray, vibrato: bool = True) -> dict | None:
    """Fit a + b*t (+ a sinusoid) to pitch y (cents) at times t (s). None if too little to fit.

    Returns {a, b, t0, n, span}; a is the line at t0 (the first time). When a vibrato passes the
    tests it adds {f, A, phi, gain}, and b is then the drift of the whole fit, so a vibrato that
    doesn't fit a whole number of cycles doesn't tilt it."""
    t = np.asarray(t, dtype=float)
    y = np.asarray(y, dtype=float)
    ok = np.isfinite(y) & np.isfinite(t)
    t, y = t[ok], y[ok]
    if len(t) < 30:
        return None
    t0 = float(t[0])
    tt = t - t0
    X = np.stack([np.ones_like(tt), tt], axis=1)
    coef = np.linalg.lstsq(X, y, rcond=None)[0]
    # A tracker slip (octave error, a crack) is not part of the note: drop it, or give up if there's a lot.
    res = y - X @ coef
    bad = np.abs(res) > OUTLIER_C
    if bad.mean() > 0.15:
        return None
    if bad.any():
        tt, y = tt[~bad], y[~bad]
        X = X[~bad]
        coef = np.linalg.lstsq(X, y, rcond=None)[0]
        res = y - X @ coef
    if len(tt) < 30:
        return None
    span = float(tt[-1] - tt[0])
    if span < MIN_FIT_S * 0.9:
        return None
    out = {"a": float(coef[0]), "b": float(coef[1]), "t0": t0, "n": int(len(tt)), "span": span,
           "sd": math.sqrt(float(res @ res) / len(tt))}
    sse_line = float(res @ res)
    if not vibrato or span < MIN_VIB_S * 0.9 or sse_line <= 1e-9:
        return out
    # Vibrato: for each rate on the grid solve the 4-parameter model; keep the rate with least error.
    best = None
    for f in F_GRID:
        if span * f < 2.0:  # fewer than two cycles can't be told from a slow drift
            continue
        w = 2 * math.pi * f * tt
        Xf = np.concatenate([X, np.sin(w)[:, None], np.cos(w)[:, None]], axis=1)
        c = np.linalg.lstsq(Xf, y, rcond=None)[0]
        r = y - Xf @ c
        sse = float(r @ r)
        if best is None or sse < best[0]:
            best = (sse, f, c)
    if best is None:
        return out
    sse, f, c = best
    gain = 1 - sse / sse_line
    amp = float(math.hypot(c[2], c[3]))
    if gain >= VIB_GAIN and VIB_MIN_A <= amp <= VIB_MAX_A:
        out.update(a=float(c[0]), b=float(c[1]), f=float(f), A=amp, phi=float(math.atan2(c[3], c[2])), gain=float(gain),
                   sd=math.sqrt(sse / len(tt)))
    return out


def _onset(t: np.ndarray, y: np.ndarray, fit: dict, note_t0: float) -> float | None:
    """Seconds after the note starts until the vibrato reaches half its size.

    Slides a one-cycle window over what the straight drift leaves and measures the amplitude at the
    fitted rate in each; 'half its peak' is where it has bloomed. A vibrato that is there from the
    start gets about the head trim (HEAD_S); one that blooms late gets that much later."""
    f = fit["f"]
    ok = np.isfinite(y)
    t, y = t[ok], y[ok]
    tt = t - fit["t0"]
    r = y - (fit["a"] + fit["b"] * tt)
    dt = float(np.median(np.diff(t))) if len(t) > 1 else HOP
    L = max(12, int(round(1.0 / f / dt)))
    amps, starts = [], []
    for i in range(0, len(t) - L + 1):
        seg_t = tt[i:i + L]
        if seg_t[-1] - seg_t[0] > 1.6 / f:  # a gap in the middle: not one clean cycle
            continue
        w = 2 * math.pi * f * seg_t
        X = np.stack([np.sin(w), np.cos(w)], axis=1)
        c = np.linalg.lstsq(X, r[i:i + L] - r[i:i + L].mean(), rcond=None)[0]
        amps.append(math.hypot(*c))
        starts.append(t[i])
    if not amps:
        return None
    amps = np.asarray(amps)
    hit = np.flatnonzero(amps >= 0.5 * float(amps.max()))
    return float(starts[int(hit[0])] - note_t0)


def _loudness_slope(t: np.ndarray, rms: np.ndarray) -> float | None:
    ok = np.isfinite(rms) & (rms > -89.5)
    if ok.sum() < 25:
        return None
    return float(np.polyfit(t[ok] - t[ok][0], rms[ok], 1)[0])


def _stable(seg: np.ndarray) -> tuple[int | None, int | None]:
    """Frame range [lo, hi) of a note's pitch that sits within STABLE_C of its middle's median: from the
    first run of 3 such frames to the last."""
    ok = np.isfinite(seg)
    n = len(seg)
    mid = seg[n // 4: n - n // 4]
    mid = mid[np.isfinite(mid)]
    if len(mid) < 10:
        return None, None
    near = ok & (np.abs(np.nan_to_num(seg, nan=1e9) - np.median(mid)) <= STABLE_C)
    run3 = near[:-2] & near[1:-1] & near[2:]
    idx = np.flatnonzero(run3)
    if not len(idx):
        return None, None
    lo, hi = int(idx[0]), int(idx[-1]) + 3
    return (lo, hi) if hi - lo >= 30 else (None, None)


def measure_note(cents: np.ndarray, rms: np.ndarray | None, i_a: int, i_b: int, dt: float, note_t0: float) -> dict | None:
    """Fit one held note on frames [i_a, i_b) of a cents line (0 / NaN = silent), `dt` s apart.

    Returns {b, f, A, on, ls, n, t0, t1, y0, y1} (f, A, on None when there's no vibrato; t0..y1 is the
    fitted drift line's two ends, in the same seconds as the frames)."""
    if i_a < 0 or i_b > len(cents) or i_b - i_a < 30:
        return None
    seg = np.asarray(cents[i_a:i_b], dtype=float)
    seg = np.where(seg > 0, seg, np.nan)
    if np.isfinite(seg).mean() < MIN_COVER:
        return None
    # The stable middle: drop the ends while they are still moving to (or away from) the note, so a late
    # entrance or an early release isn't read as drift.
    lo, hi = _stable(seg)
    if lo is None:
        return None
    i_a, i_b = i_a + lo, i_a + hi
    seg = seg[lo:hi]
    t = np.arange(i_a, i_b) * dt
    fit = fit_note(t, seg)
    if fit is None:
        return None
    rec = {"b": fit["b"], "sd": fit["sd"], "f": fit.get("f"), "A": fit.get("A"), "on": None, "ls": None, "n": fit["n"],
           "t0": float(t[0]), "t1": float(t[-1]),
           "y0": fit["a"] + fit["b"] * (float(t[0]) - fit["t0"]), "y1": fit["a"] + fit["b"] * (float(t[-1]) - fit["t0"])}
    if "f" in fit:
        rec["on"] = _onset(t, seg, fit, note_t0)
    if rms is not None:
        rec["ls"] = _loudness_slope(t, np.where(np.isfinite(seg), np.asarray(rms[i_a:i_b], dtype=float), np.nan))
    return rec


def estimate_lag(user_cents: np.ndarray, target: np.ndarray, max_lag: int = 25) -> int:
    """Frames your line trails the melody by (your frame = melody frame + lag): the shift where most
    frames sit within a quarter tone of the note (any octave)."""
    n = min(len(user_cents), len(target))
    uc = np.asarray(user_cents[:n], dtype=float)
    u = np.where(uc > 0, uc / 100, np.nan)
    tg = np.asarray(target[:n], dtype=float)
    idx = np.flatnonzero(np.isfinite(tg))
    if len(idx) < 30:
        return 0
    best, best_hit, hit0 = 0, -1, 0
    for L in range(-max_lag, max_lag + 1):
        j = idx + L
        ok = (j >= 0) & (j < n)
        d = u[j[ok]] - tg[idx[ok]]
        d = np.abs(d - 12 * np.round(d / 12))
        hits = int(np.count_nonzero(d <= 0.5))
        if L == 0:
            hit0 = hits
        if hits > best_hit or (hits == best_hit and abs(L) < abs(best)):
            best, best_hit = L, hits
    return best if (best_hit - hit0) / len(idx) >= 0.02 else 0


def held_for_take(analysis: dict, take: dict, adlib: np.ndarray | None = None) -> dict | None:
    """The take's held-note summary (what voice.py stores as take["held"]), from its CREPE re-measure.

    None when the take has no re-measure (no loudness line) or no held note was sung.
    `adlib`: frames the song's ad-lib lines cover (profile.Song.adlib), which aren't melody."""
    ur = take.get("user_refined") or {}
    cents = ur.get("cents")
    if not cents:
        return None
    hop = float(analysis.get("hop") or HOP)
    notes = analysis.get("notes") or []
    ref = analysis.get("ref") or {}
    ref_c = np.asarray(ref.get("cents") or [], dtype=float)
    ref_r = np.asarray(ref["rms"], dtype=float) if ref.get("rms") is not None and len(ref["rms"]) == len(ref_c) else None
    start = int(ur.get("start") or 0)
    size = max(len(ref_c), start + len(cents))
    u = np.full(size, np.nan)
    u[start:start + len(cents)] = np.asarray(cents, dtype=float)
    u_rms = np.full(size, np.nan)
    if ur.get("rms") is not None:
        u_rms[start:start + len(ur["rms"])] = np.asarray(ur["rms"], dtype=float)
    speed = float(take.get("speed") or 1.0) or 1.0
    dt = hop / speed
    rng = take.get("range") or [None, None]
    target = np.full(len(ref_c), np.nan)
    for nt in notes:
        target[max(0, int(round(nt["s"] / hop))):int(round(nt["e"] / hop))] = float(nt.get("p", nt["n"]))
    lag = estimate_lag(u, target)
    out = []
    for k, nt in enumerate(notes):
        dur = float(nt["e"]) - float(nt["s"])
        if dur < MIN_NOTE_S:
            continue
        if (rng[0] is not None and nt["s"] < rng[0] - 1e-9) or (rng[1] is not None and nt["e"] > rng[1] + 1e-9):
            continue
        ia = int(round((nt["s"] + HEAD_S) / hop))
        ib = int(round((nt["e"] - TAIL_S) / hop))
        if adlib is not None and 0 < ib <= len(adlib) and adlib[ib - 1]:
            continue
        # Your frames for this note: shifted by the lag, timed in real seconds (practice speed).
        mine = measure_note(u, u_rms, ia + lag, ib + lag, dt, (nt["s"] + lag * hop) / speed)
        if mine is None:
            continue
        theirs = measure_note(ref_c, ref_r, ia, ib, hop, float(nt["s"])) if len(ref_c) >= ib else None
        rec = {"k": k, "t": _round(nt["s"], 2), "d": _round(dur, 2), "b": _round(mine["b"]), "sd": _round(mine["sd"], 0), "f": _round(mine["f"], 2),
               "A": _round(mine["A"], 0), "on": _round(mine["on"], 2), "ls": _round(mine["ls"], 1), "n": mine["n"],
               # the fitted drift line: its two ends as (song seconds of your frames, cents you sang)
               "w": [_round(mine["t0"] * speed, 3), _round(mine["t1"] * speed, 3), _round(mine["y0"], 0), _round(mine["y1"], 0)]}
        if theirs:
            rec["r"] = {"b": _round(theirs["b"]), "sd": _round(theirs["sd"], 0), "f": _round(theirs["f"], 2), "A": _round(theirs["A"], 0),
                        "on": _round(theirs["on"], 2), "ls": _round(theirs["ls"], 1)}
        out.append(rec)
    if not out:
        return None
    return {"v": FORMAT, "speed": speed, "lag": lag, "notes": out}


# ---- across takes -------------------------------------------------------------------------------
def _winsor(x, k: float = 3.0) -> np.ndarray:
    """Clip to the median +/- k robust SDs, so one wild reading (a tracker slip) can't carry a correlation."""
    x = np.asarray(x, dtype=float)
    med = float(np.median(x))
    sd = 1.4826 * float(np.median(np.abs(x - med)))
    return np.clip(x, med - k * sd, med + k * sd) if sd > 1e-9 else x


def breath_link(notes: list[dict]) -> dict:  # pass notes of SUMMARY_MIN_D or longer (summarize does)
    """Does your pitch fall when your volume does? Correlates each held note's loudness slope (dB/s)
    with its drift (c/s). Extreme readings are clipped (winsorised) so one slip can't make or break the link.

    verdict: 'breath' (r > 0.4 with 20+ notes), 'relax' (20+ notes, no such link), 'few' (under 20)."""
    pairs = [(n["ls"], n["b"]) for n in notes if n.get("ls") is not None and n.get("b") is not None]
    out = {"n": len(pairs), "r": None, "slope": None, "verdict": "few"}
    if len(pairs) < 3:
        return out
    ls, b = _winsor([p[0] for p in pairs]), _winsor([p[1] for p in pairs])
    if np.std(ls) < 1e-9 or np.std(b) < 1e-9:
        return out
    r = float(np.corrcoef(ls, b)[0, 1])
    out["r"] = _round(r, 2)
    out["slope"] = _round(float(np.polyfit(ls, b, 1)[0]), 1)  # c/s of drift per dB/s of loudness change
    if len(pairs) >= BREATH_N:
        out["verdict"] = "breath" if r > BREATH_R else "relax"
    return out


def _median(a):
    a = [x for x in a if x is not None and math.isfinite(x)]
    return float(np.median(a)) if a else None


LATE_ONSET_S = 0.3      # vibrato that reaches half its size later than this after the note starts "blooms late"


def _late(vib: list[dict]) -> float | None:
    on = [v["on"] for v in vib if v.get("on") is not None]
    return 100 * sum(o >= LATE_ONSET_S for o in on) / len(on) if on else None


def summarize(notes: list[dict]) -> dict | None:
    """Drift, vibrato and breath link over a set of held-note records (from several takes)."""
    held = [n for n in notes if (n.get("d") or 0) >= SUMMARY_MIN_D]
    drifts = np.array([n["b"] for n in held if n.get("b") is not None], dtype=float)
    if not len(drifts):
        return None
    vnotes = [n for n in notes if (n.get("d") or 0) >= VIBRATO_MIN_D]
    vib = [n for n in vnotes if n.get("f") is not None]
    with_ref = [n["r"] for n in vnotes if n.get("r")]
    ref_vib = [r for r in with_ref if r.get("f") is not None]
    ref_drift = np.array([n["r"]["b"] for n in held if n.get("r") and n["r"].get("b") is not None], dtype=float)
    return {
        "n": int(len(drifts)),
        "drift": {"median": float(np.median(drifts)), "p25": float(np.percentile(drifts, 25)),
                  "p75": float(np.percentile(drifts, 75)),
                  "sinkShare": 100 * float(np.mean(drifts <= FAST_SINK)), "riseShare": 100 * float(np.mean(drifts >= -FAST_SINK)),
                  "ref": _median(list(ref_drift)),
                  "refSinkShare": 100 * float(np.mean(ref_drift <= FAST_SINK)) if len(ref_drift) else None},
        "vibrato": {"share": 100 * len(vib) / len(vnotes) if vnotes else None, "refShare": 100 * len(ref_vib) / len(with_ref) if with_ref else None,
                    "rate": _median([n["f"] for n in vib]), "extent": _median([n["A"] for n in vib]),
                    "onset": _median([n["on"] for n in vib]),
                    "refRate": _median([r["f"] for r in ref_vib]), "refExtent": _median([r["A"] for r in ref_vib]),
                    "refOnset": _median([r["on"] for r in ref_vib]),
                    "lateShare": _late(vib), "refLateShare": _late(ref_vib), "n": len(vib), "refN": len(ref_vib)},
        "breath": breath_link(held),
    }


# ---- the words the coach and the profile use -----------------------------------------------------
def breath_text(b: dict | None) -> str | None:
    """One coach line on why notes sink, from a breath_link() result. Plain words, "you"."""
    b = b or {}
    if b.get("verdict") not in ("breath", "relax") or b.get("r") is None:
        return None
    r, n = b["r"], b["n"]
    if b["verdict"] == "breath":
        return (f"Your pitch falls as your volume fades, so it's the breath running out. "
                "Keep the air moving to the end of each long note, and let it swell a little instead of trailing off.")
    if r > 0.2:
        return (f"Your pitch and volume fall together only a little: mostly the note relaxes. "
                "Think of it rising slightly toward the end, keep the air moving, and take the breath before a long note earlier.")
    return (f"Your fading volume doesn't explain it: the note relaxes. "
            "Think of it rising slightly toward the end, and take the breath before a long note earlier.")


def take_line(held: dict | None, breath: dict | None) -> dict | None:
    """The results page's coach note for one take: how many long notes sank here, and why (the
    breath link comes from all your takes). None when there are too few long notes to say."""
    drifts = [n["b"] for n in (held or {}).get("notes", []) if n.get("b") is not None and (n.get("d") or 0) >= SUMMARY_MIN_D]
    if len(drifts) < 3:
        return None
    sank = sum(b <= FAST_SINK for b in drifts)
    rose = sum(b >= -FAST_SINK for b in drifts)
    if sank >= max(2, 0.25 * len(drifts)):
        title = f"{sank} of your {len(drifts)} long notes sank faster than 20¢ a second"
    elif rose >= max(2, 0.25 * len(drifts)):
        title = f"{rose} of your {len(drifts)} long notes crept sharp faster than 20¢ a second"
    else:
        moving = sank + rose
        return {"kind": "good", "title": "Your long notes held their pitch",
                "detail": f"{'None' if not moving else f'Only {moving}'} of your {len(drifts)} long notes slid faster than 20¢ a second: "
                          "the thin line through each one is close to level."}
    if sank >= max(2, 0.25 * len(drifts)):
        detail = breath_text(breath) or "The thin line through each long note on the chart shows its slope: a slant is a sag, a wobble around a level line is just vibrato."
    else:
        detail = ("Pitch rises with breath pressure, so pushing harder as a note goes on makes it creep sharp. "
                  "Keep the air level and steady to the end of the note.")
    return {"kind": "tip", "title": title, "detail": detail}
