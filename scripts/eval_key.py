"""Key-detection benchmark on synthetic songs in all 24 keys with common pop progressions.

usage: python scripts/eval_key.py [--n 48] [--seed 0]
Prints accuracy and the kinds of mistakes (relative major/minor, fifth, parallel, other).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
from scipy import signal

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from pitchline.keydetect import detect, key_name  # noqa: E402

SR = 22050
BEAT = 0.6
MAJ = {"I": (0, 4, 7), "ii": (2, 5, 9), "iii": (4, 7, 11), "IV": (5, 9, 0), "V": (7, 11, 2), "vi": (9, 0, 4)}
MIN = {"i": (0, 3, 7), "iv": (5, 8, 0), "v": (7, 10, 2), "V": (7, 11, 2), "VI": (8, 0, 3), "III": (3, 7, 10), "VII": (10, 2, 5)}
MAJ_PROGS = [["I", "V", "vi", "IV"], ["I", "IV", "V", "I"], ["vi", "IV", "I", "V"], ["I", "vi", "IV", "V"], ["I", "IV", "I", "V"]]
MIN_PROGS = [["i", "VI", "III", "VII"], ["i", "iv", "V", "i"], ["i", "VII", "VI", "VII"], ["i", "iv", "VI", "V"], ["i", "III", "VII", "iv"]]
MAJ_SCALE = [0, 2, 4, 5, 7, 9, 11]
MIN_SCALE = [0, 2, 3, 5, 7, 8, 10]


def hz(m):
    return 440.0 * 2 ** ((m - 69) / 12)


def synth(tonic: int, mode: str, prog: list[str], rng, bars=16, ending=True):
    chords = MAJ if mode == "major" else MIN
    scale = MAJ_SCALE if mode == "major" else MIN_SCALE
    n = int(bars * 4 * BEAT * SR)
    out = np.zeros(n)
    notes = []
    lp = signal.butter(2, 1800 / (SR / 2), output="sos")
    base = 48 + tonic  # chords around C3..B3
    for b in range(bars):
        # Songs loop the progression and end on the home chord (I or i).
        ch = chords[prog[b % len(prog)]] if (b < bars - 1 or not ending) else chords["I" if mode == "major" else "i"]
        t0 = b * 4 * BEAT
        tt = np.arange(int(4 * BEAT * SR)) / SR
        env = np.minimum(1, tt / 0.05) * np.minimum(1, (4 * BEAT - tt) / 0.1)
        x = np.zeros_like(tt)
        for k, pc in enumerate(ch):
            m = base + pc + (12 if pc < ch[0] else 0)
            x += signal.sawtooth(2 * np.pi * hz(m) * tt + rng.random() * 6)
        x = signal.sosfilt(lp, x) * env * 0.08
        root = 28 + (tonic + ch[0] - 4) % 12  # bass in E1..D#2 like a real bass guitar
        for q in range(4):
            bt = np.arange(int(BEAT * SR)) / SR
            bass = np.sin(2 * np.pi * hz(root) * bt) * np.exp(-bt / 0.3) * 0.25
            i0 = int((t0 + q * BEAT) * SR)
            out[i0:i0 + len(bass)] += bass[: max(0, n - i0)]
            # kick/snare noise
            noise = rng.standard_normal(int(0.08 * SR)) * np.exp(-np.arange(int(0.08 * SR)) / (0.02 * SR)) * 0.05
            out[i0:i0 + len(noise)] += noise[: max(0, n - i0)]
        i0 = int(t0 * SR)
        out[i0:i0 + len(x)] += x[: max(0, n - i0)]
        # melody: 4 notes per bar; chord tones on beats 1 and 3, scale tones otherwise
        for q in range(4):
            if q in (0, 2):
                pc = ch[rng.integers(0, 3)]
            else:
                pc = scale[rng.integers(0, 7)]
            m = 60 + tonic + pc
            if m > 74:
                m -= 12
            notes.append({"s": t0 + q * BEAT, "e": t0 + (q + 0.9) * BEAT, "n": int(m)})
    if ending:  # end the melody on the tonic
        notes[-1]["n"] = 60 + tonic
    return out.astype(np.float32), notes


def classify(true_t, true_m, got_t, got_m):
    if (true_t, true_m) == (got_t, got_m):
        return "correct"
    rel = (true_t + 9) % 12 if true_m == "major" else (true_t + 3) % 12
    if got_m != true_m and got_t == rel:
        return "relative"
    if got_m == true_m and (got_t - true_t) % 12 in (5, 7):
        return "fifth"
    if got_t == true_t:
        return "parallel"
    return "other"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=48)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--fade", action="store_true", help="songs fade out mid-loop (no final tonic chord)")
    args = ap.parse_args()
    rng = np.random.default_rng(args.seed)
    tally = {}
    per_mode = []
    for i in range(args.n):
        tonic = i % 12
        mode = "major" if (i // 12) % 2 == 0 else "minor"
        prog = (MAJ_PROGS if mode == "major" else MIN_PROGS)[rng.integers(0, 5)]
        y, notes = synth(tonic, mode, prog, rng, ending=not args.fade)
        res = detect(y, SR, notes)["key"]
        c = classify(tonic, mode, res["tonic"], res["mode"])
        tally[c] = tally.get(c, 0) + 1
        per_mode.append((mode, c))
        if c != "correct":
            print(f"  {key_name(tonic, mode):10s} {'-'.join(prog):14s} -> {res['name']:10s} ({c}, conf {res['confidence']:.2f})")
    total = sum(tally.values())
    for mode in ("major", "minor"):
        ok = sum(1 for m, c in per_mode if m == mode and c == "correct")
        n = sum(1 for m, c in per_mode if m == mode)
        print(f"  {mode}: {ok}/{n}")
    print({k: f"{v}/{total}" for k, v in sorted(tally.items())})
    print(f"accuracy {tally.get('correct', 0) / total:.1%}  (correct or relative: {(tally.get('correct', 0) + tally.get('relative', 0)) / total:.1%})")


if __name__ == "__main__":
    main()
