"""habits.py on synthetic data: two takes agreeing 2 st off -> one stretch; one take, disagreeing takes,
octave-down takes -> none; a slide -> 'slide'. Fast, no audio. Run with the app's python."""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from pitchline import habits  # noqa: E402

N = 6000  # 60 s
# a melody of 1 s notes alternating 60 / 64 / 62 / 65 ...
PITCH = [60, 64, 62, 65]
notes = [{"s": float(i), "e": float(i) + 0.95, "n": PITCH[i % 4]} for i in range(58)]
ref = np.zeros(N)
for nt in notes:
    ref[int(nt["s"] * 100):int(nt["e"] * 100)] = nt["n"] * 100
analysis = {"ref": {"cents": ref.tolist()}, "notes": notes, "lines": [], "tuning_cents": 0}


def take(i, off=None, shift_oct=0, window=(20.0, 20.5), line=None):
    """A take that is right everywhere except `off` semitones inside `window`."""
    c = ref.copy()
    if off is not None:
        a, b = int(window[0] * 100), int(window[1] * 100)
        c[a:b] = np.where(ref[a:b] > 0, ref[a:b] + off * 100, 0)
    if line is not None:
        c = line
    c = np.where(c > 0, c + shift_oct * 1200, 0)
    return {"id": f"{i:012x}", "created": float(i), "shift": 0, "user": {"start": 0, "cents": c.tolist()}}


def run(takes):
    return habits.analyse(analysis, takes)


# 1) two takes 2 st under for 0.5 s (note 20 spans 20.0-20.95)
r = run([take(1, -2), take(2, -2), take(3)])
assert r["takes_used"] == 3
# the third take is right there, so not all covering takes agree: the habit needs every witness off
assert r["habits"] == [], r
r = run([take(1, -2), take(2, -2)])
assert len(r["habits"]) == 1, r
h = r["habits"][0]
assert 19.9 <= h["t0"] <= 20.2 and 20.4 <= h["t1"] <= 20.6, h
assert h["size_st"] == -2.0 and h["takes"] == 2 and h["kind"] in ("different", "early", "late"), h
assert "2 semitones under" in h["text"] and "both takes" in h["text"], h["text"]
# 2) a single take: nothing
assert run([take(1, -2)])["habits"] == []
# 3) takes disagree with each other (one 2 under, one 2 over)
assert run([take(1, -2), take(2, 2)])["habits"] == []
# 4) octave-down takes: folding makes them right everywhere
assert run([take(1, shift_oct=-1), take(2, shift_oct=-1)])["habits"] == []
assert run([take(1, -2, shift_oct=-1), take(2, -2, shift_oct=-1)])["habits"][0]["size_st"] == -2.0
# 5) 0.2 s is too short
assert run([take(1, -2, window=(20.0, 20.2)), take(2, -2, window=(20.0, 20.2))])["habits"] == []
# 6) a slide: the original glides 60 -> 66 over 1.5 s (a note per 0.5 s), the takes hold 63 -> off by >1 st at the ends
ref2 = ref.copy()
sl = np.linspace(6000, 7200, 150)
ref2[3000:3150] = sl
notes2 = [nt for nt in notes if not (30 <= nt["s"] < 32)] + [{"s": 30.0 + 0.5 * k, "e": 30.0 + 0.5 * k + 0.48, "n": 60 + 4 * k} for k in range(3)]
notes2.sort(key=lambda x: x["s"])
a2 = {"ref": {"cents": ref2.tolist()}, "notes": notes2, "lines": [], "tuning_cents": 0}
hold = ref2.copy()
hold[3000:3150] = 6600
t = lambda i: {"id": f"{i:012x}", "created": float(i), "shift": 0, "user": {"start": 0, "cents": hold.tolist()}}
r = habits.analyse(a2, [t(1), t(2)])
assert any(x["kind"] == "slide" for x in r["habits"]), r
# 7) unsure notes: labelled as the original being hard to trace
an = dict(analysis, notes=[dict(nt, u=True) if 20 <= nt["s"] < 21 else nt for nt in notes])
r = habits.analyse(an, [take(1, -2), take(2, -2)])
assert r["habits"][0]["kind"] == "unsure" and "overlap" in r["habits"][0]["text"], r
print("habits_test ok")
