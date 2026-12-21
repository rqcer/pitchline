"""High-note plan (highnotes.py): the pitch strip, the shift-area finder, the key ladder and the weekly song.

    PYTHONPATH=backend python tests/highnotes_test.py
"""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from pitchline import highnotes as H  # noqa: E402

FAILED = []
DAY = 86400
NOW = 1_800_000_000.0


def check(label, fn):
    try:
        assert fn(), "not true"
        print(f"  ok  {label}")
    except AssertionError as e:
        FAILED.append(label)
        print(f"  FAIL {label}: {e}")


def note(k, midi, in_tune, frames=100, wobble=10, shift=0):
    return {"k": k, "midi": midi, "n": midi + 12 - shift, "own": 0, "oct": 0, "frames": frames, "inTune": in_tune,
            "_wobble": wobble}


def make_take(created, shift=0, octave=-1, mode="full", spec=None):
    """spec: [(midi, in_tune, frames, wobble)] one note each; every note is held (a sustain)."""
    notes, sust = [], []
    for k, (m, it, fr, wob) in enumerate(spec or []):
        notes.append({"k": k, "midi": m, "n": m + 12 - shift, "own": 0, "oct": 0, "frames": fr, "inTune": it})
        sust.append({"k": k, "wobble": wob})
    return {"id": f"t{created}", "song_id": "s1", "created": created, "mode": mode, "shift": shift, "octave": octave,
            "notes": notes, "sustains": sust}


def synthetic(n_takes=14, drop_at=63, seed=3, hi_in_tune=0.35, hi_steady=0.3):
    """Takes that sing 52-70, in tune ~75% (steady) below drop_at and ~hi_in_tune above it."""
    rng = np.random.RandomState(seed)
    takes = []
    for i in range(n_takes):
        spec = []
        for m in range(52, 71):
            for _ in range(2 if m >= drop_at else 3):
                p = hi_in_tune if m >= drop_at else 0.75
                it = float(np.clip(p + rng.normal(0, 0.06), 0, 1))
                wob = float(rng.choice([12, 40], p=[hi_steady, 1 - hi_steady] if m >= drop_at else [0.8, 0.2]))
                spec.append((m, it, 60, wob))
        takes.append(make_take(NOW - (n_takes - i) * DAY, spec=spec))
    return takes


def lib_song(pitches_dur):
    """A library entry from [(pitch, seconds)] in the original key."""
    pts = sorted((float(p), float(d)) for p, d in pitches_dur)
    total = sum(d for _, d in pts)

    def at(f):
        acc = 0.0
        for p, d in pts:
            acc += d
            if acc >= f * total:
                return p
        return pts[-1][0]

    return {"title": "Song", "profile": {"pts": pts, "total": total, "p10": at(0.1), "p50": at(0.5), "p90": at(0.9)}}


def main():
    print("strip")
    takes = synthetic()
    per = [H.take_pitch_stats(t) for t in takes]
    strip = H.build_strip(per)
    rows = {r["midi"]: r for r in strip["rows"]}
    check("one row per semitone 52-70", lambda: sorted(rows) == list(range(52, 71)))
    check("counts add up", lambda: rows[55]["notes"] == 14 * 3 and rows[55]["frames"] == 14 * 3 * 60)
    check("low notes are comfortable, high are not", lambda: rows[55]["meets"] and not rows[66]["meets"])
    check("comfortable run ends just below the drop", lambda: strip["comfort"] == (52, 62) and strip["edge"] == 62)
    check("zones: comfort / edge", lambda: rows[60]["zone"] == "comfort" and rows[66]["zone"] == "edge")
    check("steadiness is reported with enough held notes", lambda: rows[55]["steady"] is not None and rows[55]["steady"] > 60)
    check("thin semitones are marked thin", lambda: H.build_strip([H.take_pitch_stats(make_take(1, spec=[(60, 1.0, 10, 5)]))])["rows"][0]["zone"] == "thin")
    renamed = make_take(1, spec=[(60, 1.0, 100, 5)])
    renamed["notes"][0]["own"] = 1
    check("octave-guessed notes are left out", lambda: H.take_pitch_stats(renamed) == {})
    # a single dip at 56-58% must not end the run
    dip = [make_take(i, spec=[(m, 0.57 if m == 56 else 0.75, 100, 10) for m in range(50, 60) for _ in range(3)]) for i in range(4)]
    check("one dip doesn't end the comfortable run", lambda: H.build_strip([H.take_pitch_stats(t) for t in dip])["comfort"] == (50, 59))

    print("shift area")
    sa = H.find_shift_area(per)
    check("finds the known drop (within a semitone of 63)", lambda: sa is not None and abs(sa["midi"] - 63) <= 1)
    check("reports the drop and a confidence", lambda: sa["drop"] > 25 and sa["agreement"] >= 0.8 and sa["confidence"] == "high")
    check("says it in words", lambda: sa["name"] in sa["text"] and "lightly and narrow" in sa["text"])
    check("deterministic", lambda: H.find_shift_area(per) == sa)
    check("too few takes: nothing", lambda: H.find_shift_area(per[:4]) is None)
    flat = synthetic(drop_at=63, hi_in_tune=0.75, hi_steady=0.8)
    check("no drop in the data: nothing", lambda: H.find_shift_area([H.take_pitch_stats(t) for t in flat]) is None)
    thin = [H.take_pitch_stats(make_take(i, spec=[(m, 0.8 if m < 63 else 0.2, 30, 10) for m in range(55, 70 if i == 0 else 63)])) for i in range(8)]
    check("thin singing above the drop: nothing", lambda: H.find_shift_area(thin) is None)
    noisy = synthetic(drop_at=63, hi_in_tune=0.65, hi_steady=0.8)
    check("a small drop (about 10 points) is not reported", lambda: H.find_shift_area([H.take_pitch_stats(t) for t in noisy]) is None)

    print("ladder")
    # Melody sitting low in the original key, an octave lower singer: rung 0 = +2, octave -1.
    song = lib_song([(p, 1.0) for p in (60, 62, 64, 66, 67, 69, 71, 72, 74, 76)])  # 10 s, p90 = 74
    fit = {"shift": 2, "octave": -1}
    edge = 62  # p90 74 + 2 - 12 = 64: over the cap already at rung 0
    top_spec = lambda it: [(m, it, 80, 10) for m in (50, 52, 54, 56, 60)]
    # n = midi + 12 - shift is the melody note in the take's key; the song's top notes are >= p80 = 72 (orig)
    def top_take(created, it, shift=2, octave=-1):
        t = make_take(created, shift=shift, octave=octave, spec=[(m, it, 40, 10) for m in (60, 62, 64)])
        # original pitch of these notes = n - shift = midi + 12 - 2*shift ... set explicitly instead:
        for nt, orig in zip(t["notes"], (72, 74, 76)):
            nt["n"] = orig + shift
        return t

    lad = lambda takes, e=66, f=fit, now=NOW: H.song_ladder("s1", song, f, takes, e, now)
    check("no takes: rung 0, need two takes", lambda: lad([])["status"] == "need-takes" and lad([])["current"] == 2)
    one = [top_take(NOW - 20 * DAY, 0.9)]
    check("one take isn't enough", lambda: lad(one)["status"] == "need-takes")
    good = [top_take(NOW - 20 * DAY, 0.8), top_take(NOW - 19 * DAY, 0.8)]
    r = lad(good)
    check("two takes at 80% in tune on top notes: offers +1 shift (toward the original key, same octave)",
          lambda: r["status"] == "offer" and r["offer"]["shift"] == 3 and r["offer"]["step"] == 1)
    weak = [top_take(NOW - 20 * DAY, 0.5), top_take(NOW - 19 * DAY, 0.5)]
    check("below 60%: not yet", lambda: lad(weak)["status"] == "not-yet")
    edge_ok = [top_take(NOW - 20 * DAY, 0.6), top_take(NOW - 19 * DAY, 0.6)]
    check("exactly 60% counts", lambda: lad(edge_ok)["status"] == "offer")
    other_key = [top_take(NOW - 20 * DAY, 0.9, shift=1), top_take(NOW - 19 * DAY, 0.9)]
    check("the two takes must be in the same key", lambda: lad(other_key)["status"] == "need-takes")
    check("loop takes don't count", lambda: lad([{**t, "mode": "loop"} for t in good])["status"] == "need-takes")
    # Cap: p90 (74) - 12 + new shift must be <= edge + 1.  new = 3 -> 65.
    check("cap: edge + 1 = 65 allows it, 64 blocks it",
          lambda: lad(good, e=64)["status"] == "offer" and lad(good, e=63)["status"] == "capped")
    check("no measured edge: no offer", lambda: lad(good, e=None)["status"] == "no-edge")
    # One step a week: moved from +2 to +3 three days ago, then two good takes at +3.
    stepped = [top_take(NOW - 20 * DAY, 0.8), top_take(NOW - 3 * DAY, 0.8, shift=3), top_take(NOW - 2 * DAY, 0.8, shift=3)]
    w = lad(stepped)
    check("a step 3 days ago: wait for the week", lambda: w["status"] == "wait" and abs(w["waitUntil"] - (NOW - 3 * DAY + 7 * DAY)) < 1)
    old = [top_take(NOW - 20 * DAY, 0.8), top_take(NOW - 8 * DAY, 0.8, shift=3), top_take(NOW - 7.5 * DAY, 0.8, shift=3)]
    check("a step 8 days ago: next step is open", lambda: lad(old)["status"] == "offer" and lad(old)["offer"]["shift"] == 4)
    just = [top_take(NOW - 20 * DAY, 0.8), top_take(NOW - 6.9 * DAY, 0.8, shift=3), top_take(NOW - 6.5 * DAY, 0.8, shift=3)]
    check("6.9 days: still waiting", lambda: lad(just)["status"] == "wait")
    moved_to_rung0 = [top_take(NOW - 3 * DAY, 0.8, shift=2), top_take(NOW - 2 * DAY, 0.8, shift=2)]
    check("settling on the suggested key isn't a ladder step", lambda: lad([top_take(NOW - 4 * DAY, 0.8, shift=0)] + moved_to_rung0)["status"] == "offer")
    sung_below = [top_take(NOW - 20 * DAY, 0.9, shift=-1), top_take(NOW - 19 * DAY, 0.9, shift=-1)]
    check("takes below rung 0 start the ladder at rung 0", lambda: lad(sung_below)["current"] == 2)
    at_orig = {"shift": 0, "octave": 0}
    check("net zero: already the original key", lambda: lad([], f=at_orig)["status"] == "original")
    high_down = {"shift": -3, "octave": 1}  # sung an octave up: net above the original, steps go down
    check("octave up: the step goes the other way", lambda: lad(good[:0] + [top_take(NOW - 20 * DAY, 0.8, shift=-3, octave=1), top_take(NOW - 19 * DAY, 0.8, shift=-3, octave=1)], f=high_down)["offer"]["shift"] == -4)
    check("spare semitones under the edge", lambda: lad([], e=66)["spare"] == 66 - (74 + 2 - 12))
    check("the key control caps the ladder", lambda: lad([], f={"shift": 6, "octave": -1}, e=70)["status"] == "need-takes"
          and lad([], f={"shift": 7, "octave": -1}, e=70)["status"] == "original")

    print("weekly passaggio song")
    # Middle ~G3-C4 in the sung key, a few notes in E4-F#4, short peaks to A4: qualifies at shift 0, octave 0 here.
    ok_song = lib_song([(55, 4), (57, 4), (59, 4), (60, 3), (62, 2), (64, 0.4), (65, 0.4), (66, 0.3), (67, 0.4), (69, 0.3)])
    bad_high = lib_song([(62, 4), (64, 4), (66, 4), (66, 3), (67, 3), (65, 2)])
    bad_none = lib_song([(55, 4), (57, 4), (58, 4), (60, 3), (59, 2), (57, 1)])
    held_high = lib_song([(55, 4), (57, 4), (59, 4), (60, 3), (62, 2), (67, 1.0), (65, 0.4)])
    check("a good song qualifies", lambda: H.passaggio_check(ok_song, 0, 0) is not None)
    check("a song that never visits E4-F#4 doesn't", lambda: H.passaggio_check(bad_none, 0, 0) is None)
    check("a song that sits high doesn't", lambda: H.passaggio_check(bad_high, 0, 0) is None)
    check("long notes above E4 don't", lambda: H.passaggio_check(held_high, 0, 0) is None)
    lib = {"a": ok_song, "b": bad_none}
    fits = {"a": {"shift": 0, "octave": 0}, "b": {"shift": 0, "octave": 0}}
    pick = H.weekly_passaggio(lib, fits, NOW)
    check("picks the qualifying song in a key that fits", lambda: pick["song_id"] == "a" and pick["shift"] == 0)
    shifted = H.weekly_passaggio({"a": ok_song}, {"a": {"shift": -1, "octave": 0}}, NOW)
    check("tries nearby keys when the suggested one doesn't qualify", lambda: shifted is None or abs(shifted["shift"] - -1) <= 2)
    check("nothing qualifies: nothing", lambda: H.weekly_passaggio({"b": bad_none}, {"b": fits["b"]}, NOW) is None)
    two = {"a": ok_song, "c": ok_song}
    f2 = {"a": fits["a"], "c": fits["a"]}
    picks = {H.weekly_passaggio(two, f2, NOW + w * 7 * DAY)["song_id"] for w in range(4)}
    check("the pick rotates week to week", lambda: picks == {"a", "c"})
    # the week turns over on Monday (local), not on Wednesday evening (UTC Thursday, as now // 604800 did)
    import time
    mon = time.mktime((2026, 12, 14, 0, 30, 0, 0, 0, -1))
    sun = time.mktime((2026, 12, 20, 23, 30, 0, 0, 0, -1))
    nxt = time.mktime((2026, 12, 21, 0, 30, 0, 0, 0, -1))
    wed = time.mktime((2026, 12, 16, 21, 0, 0, 0, 0, -1))
    pk = lambda t: H.weekly_passaggio(two, f2, t)["song_id"]  # noqa: E731
    check("same pick from Monday to Sunday, a new one the next Monday", lambda: pk(mon) == pk(wed) == pk(sun) != pk(nxt))

    print("build()")
    full_lib = {"s1": song}
    out = H.build(synthetic(8), full_lib, [{"song_id": "s1", "fit": fit}], NOW)
    check("build returns strip, shift, songs, passaggio", lambda: out["strip"]["rows"] and "s1" in out["songs"] and out["edge"] == 62 and "passaggio" in out)

    print(f"{'FAILED: ' + ', '.join(FAILED) if FAILED else 'all passed'}")
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
