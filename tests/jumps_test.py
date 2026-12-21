"""Your jumps (jumps.py): interval extraction, binning, and a take with a known compression ratio.

    PYTHONPATH=backend python tests/jumps_test.py
"""

import json
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from pitchline import jumps as J  # noqa: E402
from pitchline import profile as pf  # noqa: E402

HOP = 0.01
FAILED = []


def check(label, fn):
    try:
        assert fn(), "not true"
        print(f"  ok  {label}")
    except AssertionError as e:
        FAILED.append(label)
        print(f"  FAIL {label}: {e}")


def melody(seq, dur=0.5, gap=0.05, t0=1.0):
    """Notes {s, e, p, n} for MIDI numbers in seq (None = a rest of one note's length)."""
    notes, t = [], t0
    for m in seq:
        if m is not None:
            notes.append({"s": round(t, 3), "e": round(t + dur, 3), "p": float(m), "n": int(m)})
        t += dur + gap
    return notes


def sing(notes, n_frames, ratio=1.0, offset=0.0, octave=0, slide=0.08, anchor=None, skip=()):
    """A pitch line (cents per 10 ms frame, 0 = silent) singing each note `ratio` of the way from an
    anchor pitch, `offset` semitones sharp, with a short slide at each start (the transient)."""
    anchor = notes[0]["n"] if anchor is None else anchor
    cents = np.zeros(n_frames)
    prev = None
    for i, nt in enumerate(notes):
        if i in skip:
            prev = None
            continue
        m = anchor + ratio * (nt["n"] - anchor) + offset + 12 * octave
        a, b = int(round(nt["s"] / HOP)), int(round(nt["e"] / HOP))
        cents[a:b] = m * 100
        if prev is not None:  # glide in from the last note over `slide` seconds
            k = int(slide / HOP)
            cents[a:a + k] = np.linspace(prev, m, k) * 100
        prev = m
    return [int(round(c)) for c in cents]


def song(notes, frames=None):
    frames = frames or int(notes[-1]["e"] / HOP) + 100
    return {"hop": HOP, "duration": frames * HOP, "notes": notes, "tuning_cents": 0,
            "ref": {"cents": [0] * frames}, "lines": []}, frames


def main():
    print("extraction")
    seq = [60, 67, 60, 64, 60, 72, 60, 62, 60]
    notes = melody(seq)
    a, n = song(notes)
    exact = {"user": {"start": 0, "cents": sing(notes, n)}, "shift": 0, "octave": 0}
    pairs, skipped = J.take_pairs(a, exact)
    check("every jump in a clean take is found", lambda: len(pairs) == len(seq) - 1)
    check("in-tune jumps measure ~0 cents and full coverage",
          lambda: all(abs(x["err"]) < 1 for x in pairs) and all(abs(x["ratio"] - 1) < 0.01 for x in pairs if x["ratio"]))
    check("sizes and directions come from the melody", lambda: [x["semis"] for x in pairs] == [7, -7, 4, -4, 12, -12, 2, -2])
    check("steps have no ratio, jumps of 3+ do", lambda: pairs[-1]["ratio"] is None and pairs[0]["ratio"] is not None)

    sharp = {"user": {"start": 0, "cents": sing(notes, n, offset=0.4)}, "shift": 0, "octave": 0}
    check("singing everything 40 cents sharp doesn't change the intervals",
          lambda: all(abs(x["err"]) < 1 for x in J.take_pairs(a, sharp)[0]))

    # The transients: a 150 ms slide in from the note before is dropped with the stable middle.
    slidey = {"user": {"start": 0, "cents": sing(notes, n, slide=0.15)}, "shift": 0, "octave": 0}
    check("slides into each note don't count", lambda: max(abs(x["err"]) for x in J.take_pairs(a, slidey)[0]) < 5)

    down = {"user": {"start": 0, "cents": sing(notes, n, octave=-1)}, "shift": 0, "octave": -1}
    check("an octave down (the take's octave) measures the same", lambda: len(J.take_pairs(a, down)[0]) == len(seq) - 1)

    shifted = {"user": {"start": 0, "cents": [c + 300 if c else 0 for c in sing(notes, n)]}, "shift": 3, "octave": 0}
    sp = J.take_pairs(a, shifted)[0]
    check("a take sung in another key (shift) reads the melody in that key",
          lambda: len(sp) == len(seq) - 1 and all(abs(x["err"]) < 1 for x in sp) and sp[0]["to"] == 67 + 3)

    # One note sung an octave up (flipped instead of jumping): both pairs touching it are left out.
    flip_c = sing(notes, n)
    k = 5  # the 72 after the 60: sung as 60 + 12... make it 72 - 12 = 60 (stayed in the low octave)
    a5, b5 = int(round(notes[k]["s"] / HOP)), int(round(notes[k]["e"] / HOP))
    flip_c[a5:b5] = [c - 1200 for c in flip_c[a5:b5]]
    fp, fs = J.take_pairs(a, {"user": {"start": 0, "cents": flip_c}, "shift": 0, "octave": 0})
    check("a note in another octave is a flip, not a jump", lambda: fs["flip"] == 2 and all(x["k"] not in (5, 6) for x in fp))

    unsure = [dict(nt) for nt in notes]
    unsure[3]["u"] = 1
    up, _ = J.take_pairs({**a, "notes": unsure}, exact)
    check("unsure melody notes are left out", lambda: len(up) == len(seq) - 3 and all(x["k"] not in (3, 4) for x in up))

    silent = {"user": {"start": 0, "cents": sing(notes, n, skip=(2,))}, "shift": 0, "octave": 0}
    check("a note you didn't sing makes no pair", lambda: len(J.take_pairs(a, silent)[0]) == len(seq) - 3)

    spaced = melody([60, 67, None, 60], gap=0.05)
    sa, sn = song(spaced)
    check("notes half a second or more apart aren't a jump",
          lambda: [x["semis"] for x in J.take_pairs(sa, {"user": {"start": 0, "cents": sing(spaced, sn)}, "shift": 0})[0]] == [7])

    short = melody([60, 67], dur=0.25)
    ha, hn = song(short)
    check("notes too short to have a stable middle are skipped",
          lambda: J.take_pairs(ha, {"user": {"start": 0, "cents": sing(short, hn)}, "shift": 0})[0] == [])

    check("stable middle drops max(120 ms, 15%) at each end",
          lambda: J.stable_pitch(0, np.r_[np.full(12, 50.0), np.full(76, 60.0), np.full(12, 70.0)], 0.0, 1.0) == 60.0)

    refined = {"user": {"start": 0, "cents": [0] * n},
               "user_refined": {"start": 0, "cents": sing(notes, n, ratio=0.8), "lag": 1, "shift": 0}, "shift": 0}
    check("the CREPE re-measure is used when the take has one",
          lambda: abs(np.median([x["ratio"] for x in J.take_pairs(a, refined)[0] if x["ratio"]]) - 0.8) < 0.02)

    late = sing(notes, n)
    late = [0] * 6 + late[:-6]
    check("the take's timing lag is applied", lambda: all(abs(x["err"]) < 1 for x in J.take_pairs(a, {"user": {"start": 0, "cents": late}, "shift": 0}, lag=6)[0]))

    big_miss = sing(notes, n)
    a1, b1 = int(round(notes[1]["s"] / HOP)), int(round(notes[1]["e"] / HOP))
    big_miss[a1:b1] = [c - 500 for c in big_miss[a1:b1]]   # sang a 2nd where the 5th was
    mp, ms = J.take_pairs(a, {"user": {"start": 0, "cents": big_miss}, "shift": 0})
    check("a different note (a 2nd for a 5th) isn't a short jump", lambda: ms["wrong"] == 2 and len(mp) == len(seq) - 3)
    near = sing(notes, n)
    near[a1:b1] = [c - 300 for c in near[a1:b1]]   # a 5th sung as a 4th-ish: short, but the jump you meant
    check("a 5th sung 300 cents short still counts (that's compression)",
          lambda: [x["err"] for x in J.take_pairs(a, {"user": {"start": 0, "cents": near}, "shift": 0})[0][:2]] == [-300, 300])

    print("binning")
    check("size bins", lambda: [J.size_bin(s) for s in (0, 1, -2, 3, 4, -5, 7, 8, -12, 13)] == [None, 0, 0, 1, 1, 2, 2, 3, 3, None])
    check("wrong-note limit grows with big jumps", lambda: J.wrong_limit(2) == 250 and J.wrong_limit(-12) == 720)

    # A known compression: every jump sung at 0.75 of its size, many songs' worth.
    print("compression fixture")
    rng = np.random.default_rng(3)
    seqs = []
    for _ in range(6):
        seq2 = [60]
        for _ in range(30):
            step = int(rng.choice([1, 2, 3, 4, 5, 7, 8, 9, 12])) * int(rng.choice([1, -1]))
            seq2.append(int(np.clip(seq2[-1] + step, 50, 70)))
        seqs.append(seq2)
    window = []
    for i, s2 in enumerate(seqs):
        nts = melody(s2)
        aa, nn = song(nts)
        # Sing each note 0.75 of the way from where you are: compression of every interval.
        cents, prev_t, prev_s = [0] * nn, None, None
        for nt in nts:
            m = nt["n"] if prev_t is None else prev_s + 0.75 * (nt["n"] - prev_t)
            a0, b0 = int(round(nt["s"] / HOP)), int(round(nt["e"] / HOP))
            cents[a0:b0] = [int(round(m * 100))] * (b0 - a0)
            prev_t, prev_s = nt["n"], m
        pairs2, _ = J.take_pairs(aa, {"user": {"start": 0, "cents": cents}, "shift": 0})
        window.append(({"id": f"t{i}", "song_id": f"s{i % 3}", "created": float(i)}, pairs2))
    js = J.summarize(window)
    big = [b for b in js["bins"] if b["lo"] >= 3 and b["n"] >= 5]
    check("each jump bin's median coverage is the 75% sung", lambda: big and all(abs(b["ratio"] - 0.75) < 0.01 for b in big))
    check("the slope per direction is 0.75", lambda: all(abs(v["value"] - 0.75) < 0.01 for v in js["slope"].values()) and len(js["slope"]) == 2)
    check("jumps down land sharp (short), jumps up flat (short)",
          lambda: all((b["err"] > 0) == (b["dir"] == "down") for b in js["bins"] if b["err"] is not None) and all(b["reach"] < 0 for b in js["bins"] if b["reach"] is not None))
    down_big = next(b for b in js["bins"] if b["dir"] == "down" and b["lo"] == 8)
    check("worst spots carry drill.js's spot shape",
          lambda: down_big["worst"] and all({"song_id", "take", "spot"} <= set(w) and {"kind", "ps", "pe", "s", "e", "midi", "semis", "label"} <= set(w["spot"])
                                            and w["spot"]["label"].startswith("jump down to") for w in down_big["worst"]))
    check("at most 5 worst spots, worst first",
          lambda: all(len(b["worst"]) <= 5 and [abs(w["err"]) for w in b["worst"]] == sorted((abs(w["err"]) for w in b["worst"]), reverse=True) for b in js["bins"]))
    check("8 bins, always", lambda: len(js["bins"]) == 8 and {(b["dir"], b["size"]) for b in js["bins"]} == {(d, i) for d in ("up", "down") for i in range(4)})

    # Trend: the latest take of each song against its earlier ones.
    def tk(i, sid, created, errs):
        return ({"id": f"x{i}", "song_id": sid, "created": created},
                [{"k": j, "semis": -7, "err": e, "moved": -7 + e / 100, "ratio": (-7 + e / 100) / -7, "ps": 0, "pe": 0.4, "s": 0.5, "e": 1, "to": 53, "oct": 0}
                 for j, e in enumerate(errs)])
    hist = [tk(0, "a", 1, [80] * 6), tk(1, "a", 2, [20] * 6), tk(2, "b", 1, [60] * 3)]
    tr = next(b for b in J.summarize(hist, hist)["bins"] if b["dir"] == "down" and b["size"] == 2)["trend"]
    check("trend compares each song's latest take with its earlier ones",
          lambda: tr and tr["recent"] == -20 and tr["older"] == -80 and tr["change"] == "better" and tr["n_recent"] == 6)
    check("no trend without enough on both sides", lambda: next(b for b in J.summarize(hist[1:], hist[1:])["bins"] if b["dir"] == "down" and b["size"] == 2)["trend"] is None)

    print("profile")
    root = Path(tempfile.mkdtemp(prefix="jumps_test_"))
    try:
        notes3 = melody([60, 67, 60, 64, 60, 65, 57, 62, 55, 60] * 6)
        a3, n3 = song(notes3)
        a3["ref"] = {"cents": sing(notes3, n3)}
        (root / "songs" / "s1").mkdir(parents=True)
        (root / "songs" / "s1" / "analysis.json").write_text(json.dumps(a3))
        (root / "songs" / "s1" / "song.json").write_text(json.dumps({"id": "s1", "title": "Test"}))
        (root / "takes" / "s1").mkdir(parents=True)
        for i in range(2):
            take = {"id": f"take{i}", "song_id": "s1", "created": 1000.0 + i, "mode": "full", "shift": 0,
                    "user": {"start": 0, "cents": sing(notes3, n3, ratio=0.85)}, "range": [0, n3 * HOP]}
            (root / "takes" / "s1" / f"take{i}.json").write_text(json.dumps(take))
        p = pf.build_profile(root, {"vocal_range": {"low": 46, "high": 71}})
        jp = p.get("jumps") or {}
        check("build_profile has a jumps section", lambda: len(jp.get("bins", [])) == 8 and jp["pairs"] > 0 and jp["takes"] == 2)
        check("it measures the take's 85% coverage",
              lambda: all(abs(b["ratio"] - 0.85) < 0.02 for b in jp["bins"] if b["ratio"] is not None) and abs(jp["slope"]["down"]["value"] - 0.85) < 0.02)
    finally:
        import shutil

        shutil.rmtree(root, ignore_errors=True)
    print(f"{'FAILED: ' + ', '.join(FAILED) if FAILED else 'all passed'}")
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
