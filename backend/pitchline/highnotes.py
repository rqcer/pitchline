"""Your high notes: accuracy by pitch, where your voice changes gear, and a key ladder per song.

Three things, all computed from your saved takes (nothing is hard-coded from voice-type tables):

* the pitch strip: in-tune share and steadiness at each semitone, across every saved take, with
  how much you sang there. A semitone is "comfortable" at 60% in tune over 30+ frames (0.3 s);
  the top of the comfortable run is your measured edge.
* the shift area: the semitone where accuracy (and steadiness, when long notes were sung there)
  drops most as pitch rises. Found as the best single step in the strip, and checked by
  re-sampling whole takes (a bootstrap): it is only reported when the same spot keeps coming
  up. Thin or ambiguous data returns nothing.
* a key ladder per song (research: nobody steps a song back toward its original key as the top
  notes improve). The suggested key is rung 0. When the song's top notes were in tune 60%+ over
  its last two takes in the key you sang them in, one semitone toward the original key is
  offered; at most one step per song per week, and never above the edge + 1 semitone.

All pure functions over plain dicts, so the tests build synthetic takes.
"""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import date

import numpy as np

SHARP_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

COMFORT_IN_TUNE = 60       # % in tune for a semitone to count as comfortable
COMFORT_FRAMES = 30        # ...with at least this much singing there (10 ms frames)
STEADY_CENTS = 25          # a held note is steady when it wobbles less than this (profile.py)
MIN_SUSTAINS = 4           # steadiness at a pitch needs this many held notes
MIN_TAKES = 6              # fewer takes than this: no shift area
MIN_SIDE_FRAMES = 150      # singing needed on each side of a candidate shift (1.5 s)
MIN_SIDE_NOTES = 12
MIN_SIDE_HELD = 8          # held notes each side before steadiness joins the comparison
WINDOW = 3                 # semitones compared on each side of a candidate shift
RUN_BREAK = 3              # uncomfortable semitones in a row that end the comfortable run
COMFORT_NOTES = 6          # ...over at least this many notes (a few notes can be an octave misread)
MIN_DROP = 15.0            # points of in-tune share (or the mean of in-tune and steady) the step must drop
MIN_AGREE = 0.5            # share of re-samples whose best step lands within a semitone of the chosen one
BOOT = 200

TOP_FRACTION = 0.8         # a song's "top-zone" notes: above this share of its melody's time
TOP_IN_TUNE = 60           # % in tune needed on them
TOP_TAKES = 2
TOP_MIN_FRAMES = 60        # 0.6 s of top-zone singing across those takes, or there's nothing to judge
STEP_DAYS = 7              # at most one step per song in this many days
PASSAGGIO = (64, 66)       # E4-F#4 (research recommendation 5)


def note_name(m) -> str:
    m = int(round(m))
    return f"{SHARP_NAMES[m % 12]}{m // 12 - 1}"


# ---- per-semitone aggregates --------------------------------------------------------------
def take_pitch_stats(take: dict) -> dict:
    """One take, by semitone sung: {midi: [frames, in-tune frames, notes, held notes, steady held notes]}.
    Notes the scorer renamed (own != oct: an octave guess) are left out, as in profile.py."""
    held = {s["k"]: s for s in take.get("sustains") or []}
    out: dict = defaultdict(lambda: [0, 0.0, 0, 0, 0])
    for nt in take.get("notes") or []:
        if nt.get("own") != nt.get("oct"):
            continue
        a = out[int(nt["midi"])]
        a[0] += nt["frames"]
        a[1] += nt["frames"] * nt["inTune"]
        a[2] += 1
        s = held.get(nt.get("k"))
        if s is not None:
            a[3] += 1
            a[4] += s["wobble"] <= STEADY_CENTS
    return dict(out)


def _pool(per_take: list[dict]) -> dict:
    tot: dict = defaultdict(lambda: [0, 0.0, 0, 0, 0])
    for pt in per_take:
        for m, a in pt.items():
            t = tot[m]
            for i in range(5):
                t[i] += a[i]
    return dict(tot)


def build_strip(per_take: list[dict]) -> dict:
    """The strip rows (low to high, every semitone between) plus the comfortable run and its top.

    Zones: "comfort" inside the comfortable run, "edge" above its top, "low" below its bottom,
    "thin" where you sang too little to say. `meets` is whether that semitone alone reaches 60%."""
    tot = _pool(per_take)
    if not tot:
        return {"rows": [], "comfort": None, "edge": None}
    rows = []
    for m in range(min(tot), max(tot) + 1):
        a = tot.get(m)
        if not a or a[0] <= 0:
            rows.append({"midi": m, "name": note_name(m), "frames": 0, "notes": 0, "inTune": None, "steady": None,
                         "held": 0, "meets": False, "zone": "none"})
            continue
        frames, it, notes, held, st = a
        in_tune = 100 * it / frames
        thin = frames < COMFORT_FRAMES or notes < COMFORT_NOTES
        rows.append({"midi": m, "name": note_name(m), "frames": int(frames), "notes": int(notes),
                     "inTune": round(in_tune, 1), "held": int(held),
                     "steady": round(100 * st / held, 1) if held >= MIN_SUSTAINS else None,
                     "meets": (not thin) and in_tune >= COMFORT_IN_TUNE, "zone": "thin" if thin else "?"})
    comfort = _comfort_run(rows)
    for r in rows:
        if r["zone"] == "?":
            r["zone"] = "comfort" if comfort and comfort[0] <= r["midi"] <= comfort[1] else \
                "low" if comfort and r["midi"] < comfort[0] else "edge"
    return {"rows": rows, "comfort": comfort, "edge": comfort[1] if comfort else None}


def _comfort_run(rows) -> tuple[int, int] | None:
    """The longest run of comfortable semitones. Semitones with too little singing are skipped
    over, and the run only ends after RUN_BREAK uncomfortable semitones in a row: one or two
    at 55-59% are noise around the 60% line, not the edge of your voice."""
    data = [r for r in rows if r["zone"] != "thin" and r["zone"] != "none"]
    best = None
    i = 0
    while i < len(data):
        if not data[i]["meets"]:
            i += 1
            continue
        j, last, misses = i, i, 0
        while j + 1 < len(data):
            j += 1
            if data[j]["meets"]:
                last, misses = j, 0
            else:
                misses += 1
                if misses >= RUN_BREAK:
                    break
        span = (data[i]["midi"], data[last]["midi"])
        if best is None or span[1] - span[0] > best[1] - best[0]:
            best = span
        i = last + 1
    return best


# ---- the shift area -----------------------------------------------------------------------
def _best_split(tot: dict) -> dict | None:
    """The steepest step in accuracy as pitch rises.

    For each candidate c (the lowest semitone of the upper side), the WINDOW semitones below c are
    compared with the WINDOW semitones from c up: the drop in in-tune % and, where both sides
    have enough held notes, in steady %, averaged. Equal-width windows keep the far top (a few
    notes, extreme values) from winning just by being small. Ties go to the lower semitone."""
    ms = sorted(m for m, a in tot.items() if a[0] > 0)
    best = None
    for c in range(ms[0] + 1, ms[-1] + 1) if ms else ():
        lo = [tot[m] for m in range(c - WINDOW, c) if m in tot]
        hi = [tot[m] for m in range(c, c + WINDOW) if m in tot]
        if not lo or not hi:
            continue
        f0, f1 = sum(a[0] for a in lo), sum(a[0] for a in hi)
        n0, n1 = sum(a[2] for a in lo), sum(a[2] for a in hi)
        if min(f0, f1) < MIN_SIDE_FRAMES or min(n0, n1) < MIN_SIDE_NOTES:
            continue
        it0, it1 = 100 * sum(a[1] for a in lo) / f0, 100 * sum(a[1] for a in hi) / f1
        h0, h1 = sum(a[3] for a in lo), sum(a[3] for a in hi)
        drops = [it0 - it1]
        st0 = st1 = None
        if h0 >= MIN_SIDE_HELD and h1 >= MIN_SIDE_HELD:
            st0, st1 = 100 * sum(a[4] for a in lo) / h0, 100 * sum(a[4] for a in hi) / h1
            drops.append(st0 - st1)
        drop = sum(drops) / len(drops)
        if best is None or drop > best["drop"] + 1e-9:
            best = {"midi": c, "drop": drop, "inTuneBelow": it0, "inTuneAbove": it1,
                    "steadyBelow": st0, "steadyAbove": st1, "framesBelow": f0, "framesAbove": f1}
    return best


def find_shift_area(per_take: list[dict], seed: int = 7) -> dict | None:
    """Where your accuracy changes gear, or None when the data can't say.

    Confidence: re-sample the takes (with replacement) BOOT times, and take "agreement" as the
    share of re-samples whose best step is within a semitone of the chosen one."""
    per_take = [pt for pt in per_take if pt]
    if len(per_take) < MIN_TAKES:
        return None
    best = _best_split(_pool(per_take))
    if not best or best["drop"] < MIN_DROP:
        return None
    rng = np.random.RandomState(seed)
    hit = 0
    n = len(per_take)
    for _ in range(BOOT):
        pick = rng.randint(0, n, n)
        b = _best_split(_pool([per_take[i] for i in pick]))
        hit += bool(b and abs(b["midi"] - best["midi"]) <= 1 and b["drop"] >= MIN_DROP)
    agree = hit / BOOT
    if agree < MIN_AGREE:
        return None
    level = "high" if agree >= 0.8 else "medium" if agree >= 0.6 else "low"
    best.update({"name": note_name(best["midi"]), "agreement": round(agree, 2), "confidence": level, "takes": n,
                 "drop": round(best["drop"], 1)})
    best["text"] = shift_text(best)
    return best


def shift_text(s: dict) -> str:
    steady = ""
    if s.get("steadyBelow") is not None:
        steady = f" and your held notes stay steady {s['steadyAbove']:.0f}% of the time instead of {s['steadyBelow']:.0f}%"
    return (f"Your voice seems to change gear around {s['name']}. Below it you're in tune {s['inTuneBelow']:.0f}% of the time; "
            f"from {s['name']} up, {s['inTuneAbove']:.0f}%{steady}. Train this area lightly and narrow, never louder. "
            f"Confidence: {s['confidence']}; the same spot came up in {round(100 * s['agreement'])}% of re-checks across {s['takes']} takes.")


# ---- the key ladder -----------------------------------------------------------------------
def melody_level(pts: list, total: float, frac: float) -> float:
    """The melody pitch (original key) below which `frac` of the song's time lies (pts sorted by pitch)."""
    acc = 0.0
    for p, d in pts:
        acc += d
        if acc >= frac * total:
            return p
    return pts[-1][0]


def top_zone_stats(take: dict, thr_orig: float) -> tuple[int, float]:
    """(frames, in-tune frames) a take sang on the song's top-zone notes. Notes carry the melody
    note in the take's key (n), so n - shift is the original pitch."""
    sh = int(take.get("shift") or 0)
    frames = 0
    it = 0.0
    for nt in take.get("notes") or []:
        if nt.get("own") != nt.get("oct"):
            continue
        if nt["n"] - sh >= round(thr_orig) - 0.01:
            frames += nt["frames"]
            it += nt["frames"] * nt["inTune"]
    return frames, it


def _step_toward_original(shift: int, octave: int) -> int:
    """+1 or -1 in shift, whichever moves the sung pitch (shift + 12 * octave) toward the original key.
    Octave-down singers sit below it (net < 0), so the step is *up* a semitone, within the octave they chose."""
    net = shift + 12 * octave
    return 1 if net < 0 else -1 if net > 0 else 0


def song_ladder(song_id: str, lib: dict, fit: dict | None, song_takes: list[dict], edge: int | None, now: float) -> dict | None:
    """Where this song stands on its key ladder.

    song_takes: this song's takes (any mode), oldest first. lib: its melody profile. fit: the
    suggested key (profile._fit_library's "fit": shift, octave, ...). The ladder: rung 0 is the
    suggested shift; each rung is one semitone closer to the original key at the octave you chose
    (key control range -7..+7)."""
    if not fit or not lib:
        return None
    s0, oct0 = int(fit["shift"]), int(fit["octave"])
    prof = lib["profile"]
    p90 = melody_level(prof["pts"], prof["total"], 0.9)
    full = [t for t in song_takes if t.get("mode") != "loop"]
    last = full[-1] if full else None
    octv = oct0
    if last is not None and last.get("octave") is not None:
        octv = max(-1, min(1, int(last["octave"])))
    step = _step_toward_original(s0, octv)
    # The rung you are on: your latest take's key if it is at or past rung 0 along the ladder,
    # else rung 0 (the suggested key is where the ladder starts).
    cur = s0
    if last is not None and step:
        ls = int(last.get("shift") or 0)
        if (ls - s0) * step >= 0:
            cur = ls
    step = _step_toward_original(cur, octv)
    out = {"song_id": song_id, "rung0": s0, "current": cur, "octave": octv, "status": "none", "offer": None,
           "top": None, "spare": None}
    if edge is not None:
        top_now = p90 + cur + 12 * octv
        out["topNote"] = note_name(top_now)
        # semitones the song's top (its 90th-percentile note) sits under your comfortable edge
        out["spare"] = int(math.floor(edge - top_now + 1e-9))
    if step == 0 or not -7 <= cur + step <= 7:
        out["status"] = "original"
        out["text"] = "You're as close to this song's original key as the key control goes."
        return out
    # Evidence: the last two full takes, both sung in the current key.
    recent = full[-TOP_TAKES:]
    if len(recent) < TOP_TAKES or any(int(t.get("shift") or 0) != cur for t in recent):
        out["status"] = "need-takes"
        key = f"{'+' if cur > 0 else ''}{cur}" if cur else "the original key"
        out["text"] = (f"Sing this twice in {key} and I'll check whether a step toward the original is ready."
                       if cur != s0 else f"Sing this twice in your suggested key ({key}) and I'll check whether a step toward the original is ready.")
        return out
    thr = melody_level(prof["pts"], prof["total"], TOP_FRACTION)
    frames = sum(top_zone_stats(t, thr)[0] for t in recent)
    it = sum(top_zone_stats(t, thr)[1] for t in recent)
    if frames < TOP_MIN_FRAMES:
        out["status"] = "thin"
        out["text"] = "Not enough high notes sung yet to judge a step."
        return out
    share = 100 * it / frames
    out["top"] = {"inTune": round(share, 1), "frames": int(frames), "takes": len(recent)}
    if share < TOP_IN_TUNE:
        out["status"] = "not-yet"
        out["text"] = f"Your top notes here are in tune {share:.0f}% of the time. At 60% I'll offer a step toward the original key."
        return out
    # One step per song per week. A step is a take sung a rung closer to the original key than the
    # one before it, from rung 0 or beyond (moving onto the suggested key is not a ladder step).
    for a, b in zip(full, full[1:]):
        sa, sb = int(a.get("shift") or 0), int(b.get("shift") or 0)
        if (sb - sa) * step > 0 and (sa - s0) * step >= 0:
            if now - float(b.get("created") or 0) < STEP_DAYS * 86400:
                out["status"] = "wait"
                out["waitUntil"] = float(b.get("created") or 0) + STEP_DAYS * 86400
                days = max(1, math.ceil((out["waitUntil"] - now) / 86400))
                out["text"] = f"Your top notes are ready, but you stepped this song up recently. I'll offer the next step in {days} day{'s' if days != 1 else ''}."
                return out
    new = cur + step
    if edge is None and step > 0:
        out["status"] = "no-edge"
        out["text"] = "I can't measure your top comfortable note yet, so I'm not offering a step."
        return out
    if step > 0 and p90 + new + 12 * octv > edge + 1 + 1e-9:   # the cap only guards going higher
        out["status"] = "capped"
        out["text"] = ("Your top notes are solid here. The next step would sit above what you're reliably in tune on "
                       f"({note_name(edge)}), so this key is the right place for now.")
        return out
    out["status"] = "offer"
    out["offer"] = {"shift": new, "from": cur, "step": step}
    out["text"] = (f"Your high notes here were in tune {share:.0f}% of the time over your last two takes. "
                   f"Ready to try {'+' if new > 0 else ''}{new}? It's one semitone closer to the original key.")
    return out


# ---- the weekly passaggio song ------------------------------------------------------------
def passaggio_check(lib: dict, shift: int, octave: int) -> dict | None:
    """Does the song, in this key and octave, follow research recommendation 5?

    The time-weighted middle in G3-C4 (55-60), held notes (0.6 s+) no higher than about E4, only
    short peaks to G4-A4 (67-69), and a few notes crossing E4-F#4."""
    off = shift + 12 * octave
    prof = lib["profile"]
    mid = prof["p50"] + off
    if not 54.5 <= mid <= 60.5:
        return None
    top = max(p for p, _ in prof["pts"]) + off
    if top > 69.5:
        return None
    in_band = sum(d for p, d in prof["pts"] if PASSAGGIO[0] - 0.5 <= p + off <= PASSAGGIO[1] + 0.5)
    share = in_band / prof["total"]
    if not 0.02 <= share <= 0.18:
        return None
    # Held notes (0.6 s+; pts keep every note of 0.08 s or more) stay at or below about E4 (F4 at most).
    if any(d >= 0.6 and p + off > 65.5 for p, d in prof["pts"]):
        return None
    crossings = sum(1 for p, d in prof["pts"] if PASSAGGIO[0] - 0.5 <= p + off <= PASSAGGIO[1] + 0.5)
    return {"mid": mid, "top": top, "share": share, "notes": crossings}


def weekly_passaggio(library: dict, fits: dict, now: float, edge_shift_hint: int | None = None) -> dict | None:
    """One song to sing this week that visits E4-F#4 in a key that fits.

    For each song the keys within 2 semitones of its suggested key (same octave) are tried, the
    nearest that follows the rule wins. Among the songs that qualify, the week number rotates the
    pick so it changes weekly."""
    cands = []
    for sid, lib in library.items():
        fit = fits.get(sid)
        if not fit or not lib.get("profile"):
            continue
        s0, oc = int(fit["shift"]), int(fit["octave"])
        for d in (0, -1, 1, -2, 2):
            s = s0 + d
            if not -7 <= s <= 7:
                continue
            chk = passaggio_check(lib, s, oc)
            if chk:
                cands.append({"song_id": sid, "shift": s, "octave": oc, "rung0": s0, **chk})
                break
    if not cands:
        return None
    cands.sort(key=lambda c: (abs(c["shift"] - c["rung0"]), -c["share"], c["song_id"]))
    # Monday-to-Sunday weeks of the local calendar: now // 604800 turns over on Wednesday evening in the US (UTC Thursday)
    week = (date.fromtimestamp(now).toordinal() - 1) // 7
    return cands[week % len(cands)] | {"candidates": len(cands)}


# ---- everything in one call ---------------------------------------------------------------
def build(takes: list[dict], library: dict, fits: list[dict], now: float) -> dict:
    """The high-note plan: strip, shift area, a ladder state per song and this week's passaggio song.

    takes: profile.load_takes output (oldest first). library: profile._library. fits:
    profile._fit_library (each carries "fit", the suggested key)."""
    per = [take_pitch_stats(t) for t in takes]
    strip = build_strip(per)
    shift = find_shift_area(per)
    edge = strip["edge"]
    by_song: dict = defaultdict(list)
    for t in takes:
        by_song[t["song_id"]].append(t)
    fit_of = {f["song_id"]: f["fit"] for f in fits if f.get("fit")}
    songs = {}
    for sid, lib in library.items():
        lad = song_ladder(sid, lib, fit_of.get(sid), by_song.get(sid, []), edge, now)
        if lad:
            songs[sid] = lad
    pick = weekly_passaggio(library, fit_of, now)
    if pick:
        pick["title"] = library[pick["song_id"]]["title"]
    return {"strip": strip, "shift": shift, "edge": edge, "edgeName": note_name(edge) if edge is not None else None,
            "songs": songs, "passaggio": pick, "takes": len(takes)}
