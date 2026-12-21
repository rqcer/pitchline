"""Held-note fit (heldnotes.py): recovery of drift and vibrato from noisy synthetic notes, the breath
link, the per-take summary, and its use in the profile.

    PYTHONPATH=backend python tests/heldnotes_test.py
"""

import json
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from pitchline import heldnotes as hn  # noqa: E402
from pitchline import profile as pf  # noqa: E402

HOP = 0.01
FAILED = []


def check(label, fn):
    try:
        fn()
        print(f"  ok  {label}")
    except AssertionError as e:
        FAILED.append(label)
        print(f"  FAIL {label}: {e}")


def note_line(dur, drift, f=None, A=0.0, onset=0.0, noise=5.0, seed=0, base=6000.0, dt=HOP):
    """Cents of a held note: base + drift*t (+ vibrato from `onset`) + noise; time in real seconds."""
    rng = np.random.default_rng(seed)
    t = np.arange(0, dur, dt)
    y = base + drift * t + rng.normal(0, noise, len(t))
    if f:
        ramp = np.clip((t - onset) / 0.3, 0, 1) if onset > 0 else 1.0
        y = y + A * ramp * np.sin(2 * np.pi * f * t + 0.7)
    return t, y


def recovery():
    bad = []
    for seed in range(16):
        rng = np.random.default_rng(100 + seed)
        drift = float(rng.uniform(-40, 40))
        f = float(rng.uniform(4.6, 7.4))
        t, y = note_line(2.2, drift, f, 40.0, noise=6.0, seed=seed)
        fit = hn.fit_note(t[12:-6], y[12:-6])
        if fit is None or "f" not in fit or abs(fit["f"] - f) > 0.2 or abs(fit["b"] - drift) > 2 or abs(fit["A"] - 40) > 8:
            bad.append((round(drift, 1), round(f, 2), None if fit is None else (round(fit["b"], 1), round(fit.get("f", 0), 2))))
    assert not bad, bad


def drift_only():
    bad = []
    for seed in range(16):
        drift = (-30, -12, 0, 8, 25)[seed % 5]
        t, y = note_line(1.8, drift, noise=7.0, seed=seed)
        fit = hn.fit_note(t, y)
        if fit is None or "f" in fit or abs(fit["b"] - drift) > 3:
            bad.append((drift, fit and (round(fit["b"], 1), fit.get("f"))))
    assert not bad, bad


def vibrato_does_not_tilt_drift():
    # 2.3 cycles (not a whole number) of a wide vibrato: a plain line fit is tilted by it, the joint fit isn't.
    t, y = note_line(0.62, 0.0, 5.0, 60.0, noise=2.0, seed=3)
    plain = np.polyfit(t, y, 1)[0]
    fit = hn.fit_note(t, y)
    assert "f" in fit and abs(fit["b"]) < 6, fit
    assert abs(plain) > abs(fit["b"]), (plain, fit["b"])


def onset_delay():
    t, y = note_line(2.4, 0.0, 5.5, 40.0, onset=1.0, noise=3.0, seed=4)
    seg = slice(12, -6)
    fit = hn.fit_note(t[seg], y[seg])
    assert fit and "f" in fit
    on = hn._onset(t[seg], y[seg], fit, 0.0)
    assert 0.8 <= on <= 1.5, on  # blooms over 0.3 s from 1.0 s: half size by about 1.1-1.2 s
    t, y = note_line(2.4, 0.0, 5.5, 40.0, onset=0.0, noise=3.0, seed=5)
    fit = hn.fit_note(t[12:-6], y[12:-6])
    assert hn._onset(t[12:-6], y[12:-6], fit, 0.0) < 0.3


def loudness_slope():
    t = np.arange(0, 2.0, HOP)
    rms = -20 - 4.0 * t + np.random.default_rng(1).normal(0, 0.5, len(t))
    s = hn._loudness_slope(t, rms)
    assert abs(s + 4.0) < 0.4, s


def noise_not_vibrato():
    hits = 0
    for seed in range(40):
        t, y = note_line(1.5, 0.0, None, noise=8.0, seed=seed)
        hits += "f" in hn.fit_note(t, y)
    assert hits <= 2, hits  # random wobble should rarely pass as vibrato


def unstable_and_short():
    # A note that glides 300 c over its length is not a held note; a 0.3 s stretch can't be fitted.
    t, y = note_line(1.5, 0.0, noise=3.0, seed=2)
    y2 = y.copy()
    y2[:30] -= np.linspace(300, 0, 30)  # a scoop in: the stable-middle trim drops it
    seg = np.concatenate([np.full(5, np.nan), y2])
    lo, hi = hn._stable(seg)
    assert lo is not None and lo >= 20, lo
    assert hn.fit_note(t[:25], y[:25]) is None


def breath_logic():
    rng = np.random.default_rng(0)
    ls = rng.normal(-2, 4, 60)
    tied = [{"ls": float(x), "b": float(6 * x + rng.normal(0, 8))} for x in ls]
    b = hn.breath_link(tied)
    assert b["verdict"] == "breath" and b["r"] > 0.7 and b["n"] == 60, b
    assert "keep the air moving" in hn.breath_text(b).lower() and "swell" in hn.breath_text(b)
    free = [{"ls": float(x), "b": float(rng.normal(0, 30))} for x in ls]
    b = hn.breath_link(free)
    assert b["verdict"] == "relax" and b["r"] < 0.4, b
    assert "rising slightly" in hn.breath_text(b) and "earlier" in hn.breath_text(b)
    few = hn.breath_link(tied[:19])
    assert few["verdict"] == "few" and hn.breath_text(few) is None, few
    assert hn.breath_link(tied[:20])["verdict"] == "breath"  # 20 notes is enough
    # one wild reading must not make a link (clipped)
    odd = [{"ls": float(rng.normal(0, 3)), "b": float(rng.normal(0, 10))} for _ in range(30)] + [{"ls": 28.0, "b": 5000.0}]
    assert hn.breath_link(odd)["verdict"] == "relax", hn.breath_link(odd)  # a wild pair is clipped, it can't make a link on its own
    # between 0.2 and 0.4 the line is hedged
    mid = {"verdict": "relax", "r": 0.33, "n": 80}
    assert "only a little" in hn.breath_text(mid)


def synthetic_song(speed_check=False):
    """Two long notes (2.0 s, 1.0 s), one short (0.4 s). The take: sinks 25 c/s on the first, level with
    5.5 Hz vibrato on the second. The reference: level, vibrato on the first."""
    notes = [{"s": 1.0, "e": 3.0, "n": 60, "p": 60.0}, {"s": 3.5, "e": 4.5, "n": 62, "p": 62.0}, {"s": 5.0, "e": 5.4, "n": 64, "p": 64.0}]
    N = int(8 / HOP)
    ref = np.zeros(N)
    ref_rms = np.full(N, -90.0)
    user = np.zeros(N)
    u_rms = np.full(N, -90.0)
    rng = np.random.default_rng(7)
    for k, nt in enumerate(notes):
        a, b = int(nt["s"] / HOP), int(nt["e"] / HOP)
        t = np.arange(b - a) * HOP
        ref[a:b] = nt["n"] * 100 + (30 * np.sin(2 * np.pi * 6.0 * t) if k == 0 else 0)
        ref_rms[a:b] = -20
        d = -25.0 if k == 0 else 0.0
        v = 35 * np.sin(2 * np.pi * 5.5 * t) if k == 1 else 0
        user[a:b] = nt["n"] * 100 + d * t + v + rng.normal(0, 4, b - a)
        u_rms[a:b] = -18 + (-3.0 * t if k == 0 else 0.0) + rng.normal(0, 0.3, b - a)
    analysis = {"hop": HOP, "duration": 8.0, "ref": {"cents": ref.astype(int).tolist(), "conf": [90] * N, "rms": ref_rms.tolist()},
                "notes": notes, "lines": [{"t": 1.0, "end": 5.5, "text": "la"}], "phrases": [], "tuning_cents": 0,
                "key": {"tonic": 0, "mode": "major", "name": "C major"}, "range": {"low": 55, "high": 70}}
    take = {"user": {"start": 0, "cents": np.round(user).astype(int).tolist()}, "range": [0, 8.0], "mode": "full", "shift": 0, "speed": 1,
            "user_refined": {"start": 0, "cents": np.round(user).astype(int).tolist(), "rms": np.round(u_rms).astype(int).tolist(),
                             "model": "crepe_full", "lag": 0, "shift": 0, "agreement": 1.0}}
    return analysis, take


def take_summary():
    analysis, take = synthetic_song()
    h = hn.held_for_take(analysis, take)
    assert h and h["v"] == hn.FORMAT and [n["k"] for n in h["notes"]] == [0, 1], h  # the 0.4 s note isn't held
    a, b = h["notes"]
    assert abs(a["b"] + 25) < 3 and a["f"] is None, a
    assert abs(b["b"]) < 3 and abs(b["f"] - 5.5) < 0.2 and 25 <= b["A"] <= 45, b
    assert abs(a["ls"] + 3) < 0.5, a
    assert a["r"]["f"] is not None and abs(a["r"]["f"] - 6.0) < 0.2 and b["r"]["f"] is None, (a["r"], b["r"])
    # the fitted line is stored in the cents you sang, in your own frames' seconds
    w = a["w"]
    assert 1.0 < w[0] < w[1] < 3.0 and abs((w[3] - w[2]) / (w[1] - w[0]) + 25) < 3 and 5900 < w[2] < 6100, w
    json.dumps(h, allow_nan=False)
    # ad-lib frames are not melody
    adlib = np.zeros(int(8 / HOP), dtype=bool)
    adlib[int(1.0 / HOP):int(3.0 / HOP)] = True
    assert [n["k"] for n in hn.held_for_take(analysis, take, adlib)["notes"]] == [1]
    # a take without the re-measure has nothing to fit
    assert hn.held_for_take(analysis, {k: v for k, v in take.items() if k != "user_refined"}) is None


def practice_speed():
    # Sung at 80%: the take's frames are song frames, a real second is 0.8 of a song second, so the drift
    # in real seconds is slower per frame... build that take and check the measured drift is per real second.
    analysis, take = synthetic_song()
    spd = 0.8
    cents = np.array(take["user_refined"]["cents"], dtype=float)
    a, b = int(1.0 / HOP), int(3.0 / HOP)
    t_real = np.arange(b - a) * HOP / spd
    cents[a:b] = 6000 - 20.0 * t_real  # -20 c per real second
    take["user_refined"]["cents"] = np.round(cents).astype(int).tolist()
    take["speed"] = spd
    n0 = hn.held_for_take(analysis, take)["notes"][0]
    assert abs(n0["b"] + 20) < 2, n0
    # the line is saved in song seconds (frames), so the chart can place it
    assert n0["w"][1] <= 3.0 and n0["w"][0] >= 1.0, n0["w"]


def take_line_text():
    analysis, take = synthetic_song()
    held = hn.held_for_take(analysis, take)
    held["notes"] = [dict(held["notes"][0], d=2.0, b=-30.0) for _ in range(4)]
    line = hn.take_line(held, {"verdict": "breath", "r": 0.6, "n": 40})
    assert line["kind"] == "tip" and line["title"].startswith("4 of your 4 long notes sank") and "air moving" in line["detail"], line
    held["notes"] = [dict(held["notes"][0], d=2.0, b=1.0) for _ in range(4)]
    assert hn.take_line(held, None)["kind"] == "good"
    held["notes"] = held["notes"][:2]
    assert hn.take_line(held, None) is None
    assert "lyric" not in json.dumps(hn.take_line({"notes": [{"b": -40, "d": 2}] * 5}, None)).lower()


def profile_integration():
    from profile_test import make_song, make_take  # noqa: PLC0415 - same folder
    settings = {"octave_flexible": True, "vocal_range": {"low": 45, "high": 66}}
    root = Path(tempfile.mkdtemp(prefix="pl-held-"))
    try:
        for i in range(2):
            sid = f"song_{i}"
            a = make_song(i)
            (root / "songs" / sid).mkdir(parents=True)
            (root / "songs" / sid / "analysis.json").write_text(json.dumps(a))
            (root / "songs" / sid / "song.json").write_text(json.dumps({"id": sid, "title": sid, "artists": [], "status": "ready"}))
            (root / "takes" / sid).mkdir(parents=True)
            rng = np.random.default_rng(i)
            for j in range(4):
                t = make_take(a, seed=i * 10 + j, created=1000.0 + 100 * (i * 4 + j))
                t["id"] = f"{i:06x}{j:06x}"
                cents = np.array(t["user"]["cents"], dtype=float)
                rms = np.full(len(cents), -90.0)
                for nt in a["notes"]:
                    if nt["e"] - nt["s"] < 0.7:
                        continue
                    lo, hi = int(nt["s"] / HOP), int(nt["e"] / HOP)
                    sag = float(rng.uniform(0, 30))  # c/s; louder->quieter goes with the sag
                    tt = np.arange(hi - lo) * HOP
                    cents[lo:hi] = np.where(cents[lo:hi] > 0, nt["n"] * 100 - sag * tt, 0)
                    rms[lo:hi] = -20 - sag / 8 * tt
                t["user_refined"] = {"start": 0, "cents": np.round(cents).astype(int).tolist(), "rms": np.round(rms).astype(int).tolist(),
                                     "model": "crepe_full", "lag": 0, "shift": 0, "agreement": 1.0}
                if j == 0:  # one take already carries the engine's own fit: it is used as saved
                    t["held"] = {"v": hn.FORMAT, "speed": 1.0, "lag": 0, "notes": [
                        {"k": 0, "t": 1.0, "d": 1.3, "b": -77.0, "sd": 5, "f": None, "A": None, "on": None, "ls": -3.0, "n": 90, "w": [1.0, 2.0, 5000, 4900]}]}
                (root / "takes" / sid / f"{t['id']}.json").write_text(json.dumps(t))
        takes, _ = pf.load_takes(root, settings)
        assert all(t["held"] and t["held"]["notes"] for t in takes), [bool(t["held"]) for t in takes]
        stored = [t for t in takes if t["held"]["notes"][0]["b"] == -77.0]
        assert len(stored) == 2, len(stored)  # the saved fit wasn't recomputed
        out = pf.build_profile(root, settings)
        json.dumps(out, allow_nan=False)
        h = out["sustain"]["held"]
        assert h["takes"] == 8 and h["n"] >= 1 and h["drift"]["median"] is not None and h["breath"]["verdict"] in ("breath", "relax", "few"), h
        assert out["vibrato"]["held"]["n"] >= 0 and "text" in out["vibrato"]["held"]
        assert "notes" in out["vibrato"] and "drift" in out["sustain"], "existing keys kept"
        ov = pf.held_overview(root, settings)
        assert ov["n"] == h["n"], (ov["n"], h["n"])
        # loops don't count a note again and again
        for p in (root / "takes" / "song_0").glob("*.json"):
            t = json.loads(p.read_text())
            t["mode"] = "loop"
            p.write_text(json.dumps(t))
        after = pf.held_overview(root, settings)
        assert after["n"] < ov["n"], (after["n"], ov["n"])
        # an old take with no re-measure is skipped, not an error
        p = next((root / "takes" / "song_1").glob("*.json"))
        t = json.loads(p.read_text())
        del t["user_refined"], t["held"]
        p.write_text(json.dumps(t))
        assert pf.held_overview(root, settings)["n"] >= 0
    finally:
        import shutil
        shutil.rmtree(root, ignore_errors=True)


def main():
    check("recovers vibrato rate (0.2 Hz) and drift (2 c/s) from noisy notes", recovery)
    check("a note with no vibrato gets drift only", drift_only)
    check("vibrato doesn't tilt the fitted drift", vibrato_does_not_tilt_drift)
    check("random wobble rarely counts as vibrato", noise_not_vibrato)
    check("vibrato onset delay", onset_delay)
    check("loudness slope", loudness_slope)
    check("scoops and short stretches are not held middles", unstable_and_short)
    check("breath link: r > 0.4 with 20 notes says breath; else relax; fewer says nothing", breath_logic)
    check("take summary: held notes only, drift, vibrato, loudness, reference fit, fitted line", take_summary)
    check("practice speed: drift per real second", practice_speed)
    check("the results coach line", take_line_text)
    check("profile: sustain and vibrato sections, saved fit reused, loops and old takes handled", profile_integration)
    print("FAILED" if FAILED else "all passed", FAILED or "")
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    main()
