"""Singing profile (profile.py) on synthetic songs and takes with known habits.

    PYTHONPATH=backend python tests/profile_test.py
"""

import json
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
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


def make_song(seed):
    """A 60 s melody of phrases: steps, jumps down of a 5th and long notes, with lyric lines."""
    rng = np.random.default_rng(seed)
    notes, lines, t = [], [], 1.0
    for ph in range(8):
        start = t
        base = 50 + int(rng.integers(0, 5))
        seq = [base, base + 2, base + 4, base + 7, base, base + 2, base + 7, base]  # +7 then a jump down to base
        for k, n in enumerate(seq):
            dur = 0.9 if k in (3, 7) else 0.35
            notes.append({"s": round(t, 2), "e": round(t + dur - 0.05, 2), "n": n, "p": n})
            t += dur
        lines.append({"t": round(start, 2), "end": round(t, 2), "text": f"line {ph}"})
        t += 0.6
    dur = t + 1
    cents = np.zeros(int(dur / HOP))
    for nt in notes:
        cents[int(nt["s"] / HOP):int(nt["e"] / HOP)] = nt["n"] * 100
    return {"hop": HOP, "duration": dur, "ref": {"cents": cents.astype(int).tolist(), "conf": [90] * len(cents), "rms": [-20] * len(cents)},
            "notes": notes, "lines": lines, "phrases": [], "tuning_cents": 0, "key": {"tonic": 2, "mode": "major", "name": "D major"},
            "range": {"low": 50, "high": 61}, "tempo": 100}


def make_take(analysis, short_down=0.0, scoop=False, created=0.0, noise=6.0, seed=0):
    """A take that sings the melody, landing `short_down` semitones short after jumps down."""
    rng = np.random.default_rng(seed)
    n = len(analysis["ref"]["cents"])
    midi = np.zeros(n)
    notes = analysis["notes"]
    for k, nt in enumerate(notes):
        a, b = int(nt["s"] / HOP), int(nt["e"] / HOP)
        target = nt["n"]
        if k and nt["n"] - notes[k - 1]["n"] <= -5:
            target += short_down
        seg = target + rng.normal(0, noise / 100, b - a)
        if scoop and (k == 0 or nt["s"] - notes[k - 1]["e"] > 0.3):  # entrances after a rest are where landings are judged
            seg[:12] -= np.linspace(0.8, 0, 12)
        midi[a:b] = seg
    cents = np.where(midi > 0, np.round(midi * 100), 0).astype(int)
    return {"user": {"start": 0, "cents": cents.tolist()}, "range": [0, analysis["duration"]], "mode": "full", "shift": 0,
            "speed": 1, "created": created, "duration_sung": 50, "stats": {"dynR": 0.6}}


def write_data(root: Path, takes_per_song):
    for i, takes in enumerate(takes_per_song):
        sid = f"song_{i}"
        a = make_song(i)
        d = root / "songs" / sid
        d.mkdir(parents=True)
        (d / "analysis.json").write_text(json.dumps(a))
        (d / "song.json").write_text(json.dumps({"id": sid, "title": f"Song {i}", "artists": [], "status": "ready"}))
        td = root / "takes" / sid
        td.mkdir(parents=True)
        for j, kw in enumerate(takes):
            t = make_take(a, seed=i * 10 + j, created=1000.0 + 100 * (i * 5 + j), **kw)
            t["id"] = f"{i:06x}{j:06x}"
            (td / f"{t['id']}.json").write_text(json.dumps(t))


def main():
    settings = {"octave_flexible": True, "vocal_range": {"low": 45, "high": 66}}

    # Port of the scorer: a clean take scores like the JS scorer would (near-perfect pitch).
    a = make_song(0)
    clean = pf.measure_take(pf.Song(a), make_take(a, noise=4), True, settings["vocal_range"])
    check("clean take: in tune nearly all the time", lambda: (clean["inTune"] > 97) or (_ for _ in ()).throw(AssertionError(clean["inTune"])))
    check("clean take: every line scored and indexed like buildSongModel", lambda: [ln["i"] for ln in clean["lines"]] == list(range(8)) or (_ for _ in ()).throw(AssertionError([ln["i"] for ln in clean["lines"]])))

    root = Path(tempfile.mkdtemp(prefix="pl-profile-"))
    try:
        # Nothing sung yet: no level, no crash.
        empty = pf.build_profile(root, settings)
        check("no takes: no level yet", lambda: empty["level"] is None)

        # Five songs, sung with jumps down landing 0.6 semitones sharp and scooped long notes.
        write_data(root, [[{"short_down": 0.6, "scoop": True}, {"short_down": 0.6, "scoop": True}] for _ in range(5)])
        p = pf.build_profile(root, settings)
        json.dumps(p, allow_nan=False)  # JSON-safe
        check("level and confidence present", lambda: p["level"]["name"] in pf.LEVELS and p["level"]["confidence"]["label"] in ("low", "medium", "high"))
        keys = [w["key"] for w in p["weaknesses"]]
        check("finds the jumps down that land sharp", lambda: "jumps" in keys and p["weaknesses"][keys.index("jumps")]["focus"] == "jumps_down" or (_ for _ in ()).throw(AssertionError(keys)))
        check("finds the scoops", lambda: "attack" in keys or (_ for _ in ()).throw(AssertionError(keys)))
        loops = [a for a in p["plan"] if a["kind"] == "loop"]
        check("plan loops a real line at a practice speed", lambda: loops and all(0 <= a["line"] < 8 and a["speed"] in ("0.9", "0.8") for a in loops) or (_ for _ in ()).throw(AssertionError(p["plan"])))
        # "Drill this spot": a note spot on the weak-register loop, and a jump spot from a take that misses jumps.
        def spot_ok():
            sp = [w["target"]["spot"] for w in p["weaknesses"] if w.get("target") and w["target"].get("spot")]
            assert sp, "no weakness target carries a spot"
            for x in sp:
                assert x["kind"] in ("jump", "note") and 0 <= x["s"] < x["e"] and x["e"] - x["s"] < 8 and "midi" in x, x
        check("weak-spot targets name the exact jump or note to drill", spot_ok)

        def jump_spot_ok():
            song = pf.Song(a)
            t = pf.measure_take(song, make_take(a, short_down=0.9, noise=3), True, settings["vocal_range"])
            ln = next(l["i"] for l in t["lines"] if any(x.get("line") == l["i"] for x in t["intervals"]))
            sp = pf.line_spot(t, ln)
            assert sp and sp["kind"] == "jump", sp
            assert sp["ps"] < sp["pe"] <= sp["s"] + 0.36 and sp["s"] < sp["e"] and sp["semis"] <= -3, sp
            assert sp["label"].startswith("jump down to ") and "line" not in sp["label"], sp
            clean_t = pf.measure_take(song, make_take(a, noise=3), True, settings["vocal_range"])
            assert all(pf.line_spot(clean_t, l["i"]) is None or pf.line_spot(clean_t, l["i"])["kind"] != "jump" for l in clean_t["lines"])
        check("a jump that lands a semitone off becomes the spot to drill", jump_spot_ok)
        check("plan has 3-5 steps", lambda: 3 <= len(p["plan"]) <= 5 or (_ for _ in ()).throw(AssertionError(len(p["plan"]))))
        check("skills on the level scale", lambda: all(s["index"] is None or 0 <= s["index"] <= 4 for s in p["skills"]))

        # Progress after a take: its effect on the level, best/needs skills, one next step, no lyrics.
        newest = max((t for t in pf.load_takes(root, settings)[0] if t["mode"] != "loop"), key=lambda t: t["created"])
        pp = pf.build_profile(root, settings, focus=newest["id"])["progress"]
        check("progress: newest take has a before level and a delta", lambda: pp["latest"] and pp["before"] and isinstance(pp["delta"], int) or (_ for _ in ()).throw(AssertionError(pp)))
        check("progress: delta matches the level without that take", lambda: pp["delta"] == round(100 * (p["level"]["index"] - pf.build_profile(root, settings, exclude={newest["id"]}, levels_only=True)["level"]["index"])))
        check("progress: best and needs are different skills", lambda: pp["best"] and pp["needs"] and pp["best"] != pp["needs"] or (_ for _ in ()).throw(AssertionError(pp["skills"])))
        nx = pp["next"] or {}
        check("progress: a line step carries a valid spot when one stands out", lambda: nx.get("reason") != "line" or "spot" not in nx or nx["spot"]["s"] < nx["spot"]["e"] and nx["spot"]["label"] or (_ for _ in ()).throw(AssertionError(nx)))
        check("progress: next step is a real line or a plan item, with no lyric text", lambda: pp["next"] and "text" not in pp["next"] and (pp["next"].get("line") is None or 0 <= pp["next"]["line"] < 8) or (_ for _ in ()).throw(AssertionError(pp["next"])))
        older = min((t for t in pf.load_takes(root, settings)[0] if t["mode"] != "loop"), key=lambda t: t["created"])
        po = pf.build_profile(root, settings, focus=older["id"])["progress"]
        check("progress: an older take shows no delta", lambda: not po["latest"] and po["delta"] is None)
        check("progress: unknown take is None", lambda: pf.build_profile(root, settings, focus="nope")["progress"] is None)

        # The server route.
        from fastapi.testclient import TestClient

        from pitchline.config import Paths
        from pitchline.server import create_app

        (root / "settings.json").write_text(json.dumps(settings))
        app = create_app(Paths(root), Path(__file__).resolve().parent.parent / "web", 8799)
        with TestClient(app, base_url="http://127.0.0.1") as c:
            r = c.get("/api/profile")
            check("GET /api/profile answers", lambda: r.status_code == 200 and r.json()["counts"]["full_takes"] == 10)
            r2 = c.get("/api/profile", params={"take": newest["id"]})
            check("GET /api/profile?take= adds progress", lambda: r2.status_code == 200 and r2.json()["progress"]["take_id"] == newest["id"])
    finally:
        import shutil

        shutil.rmtree(root, ignore_errors=True)
    # Notes marked unsure (u: 1) count half in pitch, coverage and the in-tune share (scoring.js UNSURE_WEIGHT).
    notes = [{"s": 0.5 + 0.7 * k, "e": 1.1 + 0.7 * k, "p": 64 + k % 3, "n": 64 + k % 3, **({"u": 1} if k in (5, 6) else {})} for k in range(8)]
    n = int(round((notes[-1]["e"] + 1) / HOP))
    ref = [0] * n
    for nt in notes:
        for i in range(int(round(nt["s"] / HOP)), int(round(nt["e"] / HOP))):
            ref[i] = nt["n"] * 100
    an = {"hop": HOP, "duration": n * HOP, "ref": {"cents": ref}, "notes": notes, "lines": [], "tuning_cents": 0}
    plain = {**an, "notes": [{k: v for k, v in nt.items() if k != "u"} for nt in notes]}
    def sung(skip_unsure):  # in tune on the sure notes, 3 semitones off (or silent) on the unsure ones
        cents = []
        for i in range(n):
            nt = next((x for x in notes if x["s"] <= i * HOP < x["e"]), None)
            cents.append(0 if nt is None or (nt.get("u") and skip_unsure) else (nt["n"] + (3 if nt.get("u") else 0)) * 100)
        return {"user": {"start": 0, "cents": cents}}
    m, m0 = pf.measure_take(pf.Song(an), sung(False)), pf.measure_take(pf.Song(plain), sung(False))
    check("unsure notes count half in the in-tune share and pitch", lambda: pf.UNSURE_WEIGHT == 0.5
          and abs(m["inTune"] - 600 / 7) < 2 and abs(m0["inTune"] - 75) < 2 and m["pitch"] > m0["pitch"])
    c, c0 = pf.measure_take(pf.Song(an), sung(True)), pf.measure_take(pf.Song(plain), sung(True))
    check("unsure notes count half in coverage", lambda: abs(c["coverage"] - 600 / 7) < 2 and abs(c0["coverage"] - 75) < 2)
    print(f"{'FAILED: ' + ', '.join(FAILED) if FAILED else 'all passed'}")
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
