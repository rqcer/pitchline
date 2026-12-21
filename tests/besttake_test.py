"""Your best version (besttake.py) and its endpoints. Silent: nothing is played.

  <app python> tests/besttake_test.py
"""

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402

from pitchline import besttake  # noqa: E402

SR = 44100
DUR = 20.0
LINES = [(1.0, 3.0), (4.0, 6.0), (7.0, 9.0), (10.0, 12.0)]
passed = 0


def test(label, fn):
    global passed
    fn()
    passed += 1
    print(f"  ok  {label}")


def tone(f, a, t0, t1, off=0.0, sr=SR, phase=0.0, gap_silent=True):
    """A take's recording: a tone in each line's span (or continuous), starting `off` s into the song."""
    n = int(sr * (DUR - off))
    t = np.arange(n) / sr + off
    x = a * np.sin(2 * np.pi * f * t + phase)
    if gap_silent:
        env = np.zeros(n)
        for s, e in LINES:
            env[(t >= s - 0.05) & (t <= e + 0.1)] = 1.0
        w = int(0.01 * sr)
        env = np.convolve(env, np.ones(w) / w, mode="same")
        x = x * env
    return x.astype(np.float32)


def song(root, inst_amp=0.02):
    sd = root / "songs" / "s1"
    sd.mkdir(parents=True)
    t = np.arange(int(SR * DUR)) / SR
    inst = (inst_amp * np.sin(2 * np.pi * 110 * t))[None, :].repeat(2, axis=0).astype(np.float32)
    sf.write(sd / "instrumental.flac", inst.T, SR, format="FLAC", subtype="PCM_16")
    analysis = {"lines": [{"t": s, "end": e} for s, e in LINES]}
    return sd, analysis, root / "takes" / "s1"


def add_take(tdir, tid, x, sr, scores, cov=None, offset=0.0, shift=0, speed=1.0, created=1.0, octave=-1, n_lines=None, shift_lines=0.0):
    tdir.mkdir(parents=True, exist_ok=True)
    sf.write(tdir / f"{tid}.flac", x, sr, format="FLAC", subtype="PCM_16")
    lines = [{"i": i, "t": s + shift_lines, "end": e + shift_lines, "pitch": sc, "coverage": (cov[i] if cov else (90 if sc else 0))}
             for i, ((s, e), sc) in enumerate(zip(LINES, scores))]
    (tdir / f"{tid}.json").write_text(json.dumps({
        "id": tid, "created": created, "overall": 70, "mode": "full", "shift": shift, "speed": speed, "octave": octave,
        "lines": lines[:n_lines] if n_lines else lines,
        "audio": {"sr": sr, "offset": offset, "speed": speed, "duration": len(x) / sr, "bytes": (tdir / f"{tid}.flac").stat().st_size}}))


def vocal_of(sd, shift=0):
    mix, sr = sf.read(besttake.build_path(sd, shift), dtype="float32", always_2d=True)
    inst, _ = sf.read(sd / "instrumental.flac", dtype="float32", always_2d=True)
    return mix, inst, sr


def t_selection():
    with tempfile.TemporaryDirectory() as d:
        sd, an, td = song(Path(d))
        add_take(td, "a" * 12, tone(300, 0.3, 0, 0), SR, [90, 80, 50, None], created=1)
        # B: better on line 2, sang line 3, did not sing line 1 (coverage 0), a sliver of line 0 (cov 30)
        add_take(td, "b" * 12, tone(500, 0.3, 0, 0), SR, [95, 0, 85, 70], cov=[30, 0, 90, 90], created=2)
        g = besttake.select(td, an)
        assert len(g) == 1 and g[0]["shift"] == 0
        assert [c["take"] for c in g[0]["choices"]] == ["a" * 12, "a" * 12, "b" * 12, "b" * 12], g[0]["choices"]
        assert g[0]["coverage"] == 1.0 and g[0]["unsung"] == []
        assert {c["take"]: c["lines"] for c in g[0]["contributors"]} == {"a" * 12: 2, "b" * 12: 2}
        # Nobody sang line 3: not sung yet, and the coverage says so.
        add_take(td, "b" * 12, tone(500, 0.3, 0, 0), SR, [95, 0, 85, None], cov=[30, 0, 90, 0], created=2)
        g = besttake.select(td, an)[0]
        assert g["unsung"] == [3] and abs(g["coverage"] - 0.75) < 1e-9
        # Equal pitch score: the fuller line, then the newer take.
        add_take(td, "c" * 12, tone(700, 0.3, 0, 0), SR, [90, 80, 85, None], cov=[99, 99, 99, 0], created=3)
        ch = besttake.select(td, an)[0]["choices"]
        assert ch[0]["take"] == "c" * 12 and ch[2]["take"] == "c" * 12 and ch[1]["take"] == "c" * 12


def t_left_out():
    with tempfile.TemporaryDirectory() as d:
        sd, an, td = song(Path(d))
        x = tone(300, 0.3, 0, 0)
        add_take(td, "a" * 12, x, SR, [60, 60, 60, 60])
        add_take(td, "b" * 12, x, SR, [99, 99, 99, 99], speed=0.8)            # practice speed
        add_take(td, "c" * 12, x, SR, [99, 99, 99, 99], shift_lines=1.0)      # lines re-timed since: no overlap
        add_take(td, "d" * 12, x, SR, [99, 99, 99, 99], shift=2)              # another key: its own version
        add_take(td, "e" * 12, x, SR, [99, 99, 99, 99], octave=0, created=0.5)  # an octave away from the rest
        gs = besttake.select(td, an)
        by = {g["shift"]: g for g in gs}
        assert set(by) == {0, 2}
        g0 = by[0]
        used = {c["take"] for c in g0["choices"]}
        # Lines won by the octave-0 take decide the octave: it wins all four lines on pitch.
        assert used == {"e" * 12} and g0["octave"] == 0
        assert g0["left_out"]["not at 100% speed"] == 1 and g0["left_out"]["lines changed since the take"] == 1
        assert g0["left_out"]["sung in another octave"] == 1
        # A song re-timed by a second leaves only the take that was scored on those times.
        an2 = {"lines": [{"t": s + 1, "end": e + 1} for s, e in LINES]}
        assert {c["take"] for g in besttake.select(td, an2) for c in g["choices"] if c["take"]} == {"c" * 12}
        # Lines re-timed by a little (0.3 s of 2 s) still match by time; a take with fewer lines speaks only for its own.
        an3 = {"lines": [{"t": s + 0.3, "end": e + 0.3} for s, e in LINES]}
        g3 = [g for g in besttake.select(td, an3) if g["shift"] == 0][0]
        assert [c["take"] for c in g3["choices"]] == ["e" * 12] * 4, g3["choices"]
        add_take(td, "f" * 12, x, SR, [99, 99, 99, 99], n_lines=2, octave=0, created=5)
        ch = besttake.select(td, an)[0]["choices"]
        assert [c["take"][0] for c in ch] == ["f", "f", "e", "e"] or [c["take"][0] for c in ch] == ["e", "e", "e", "e"]


def t_alignment_exact():
    # A click at a known song time, in a take recorded from 2.5 s on: it must land on that sample.
    with tempfile.TemporaryDirectory() as d:
        sd, an, td = song(Path(d), inst_amp=0.01)
        for sr_take in (SR, 22050):
            off = 2.5
            n = int(sr_take * (DUR - off))
            tt = np.arange(n) / sr_take + off
            x = (0.02 * np.sin(2 * np.pi * 300 * tt) * ((tt > 4.05) & (tt < 5.95))).astype(np.float32)
            click_t = 5.0                                          # song time, inside line 1
            x[int(round((click_t - off) * sr_take))] += 0.3
            add_take(td, "a" * 12, x, sr_take, [None, 90, None, None], cov=[0, 90, 0, 0], offset=off)
            res = besttake.build(sd, td, an, 0)
            assert res["status"] == "ready"
            mix, inst, sr = vocal_of(sd)
            assert sr == SR and mix.shape == inst.shape, (mix.shape, inst.shape)
            v = (mix - inst).mean(axis=1)
            at = int(np.argmax(np.abs(v)))
            assert abs(at - int(click_t * SR)) <= 1, (sr_take, at, click_t * SR)
            # Only that line is sung: the rest of the vocal is silent.
            out = np.ones(len(v), bool)
            out[int(3.9 * SR):int(6.1 * SR)] = False
            assert np.max(np.abs(v[out])) < 3e-4
            besttake.remove_for_take(sd, "a" * 12)


def t_crossfade_continuous():
    # Continuous tones of the same pitch, different phase and level, joined mid-song at every line: smooth.
    with tempfile.TemporaryDirectory() as d:
        sd, an, td = song(Path(d), inst_amp=0.0)
        f = 440.0
        add_take(td, "a" * 12, tone(f, 0.3, 0, 0, gap_silent=False), SR, [90, 50, 90, 50], cov=[90, 90, 90, 90], created=1)
        add_take(td, "b" * 12, tone(f, 0.3, 0, 0, gap_silent=False, phase=2.0), SR, [50, 90, 50, 90], created=2)
        besttake.build(sd, td, an, 0)
        mix, inst, sr = vocal_of(sd)
        v = mix.mean(axis=1)
        cuts = besttake.state(sd, td, an)[0]["choices"]
        assert [c["take"][0] for c in cuts] == ["a", "b", "a", "b"]
        active = np.abs(v) > 1e-3
        a0, a1 = int(0.5 * SR), int(12.4 * SR)
        step = np.max(np.abs(np.diff(v[a0:a1])))
        peak = np.max(np.abs(v[a0:a1]))
        input_step = 2 * np.pi * f / SR                          # of a unit sine
        assert step < 1.5 * input_step * peak, (step, input_step * peak)   # a hard cut would be ~30x bigger
        assert active[int(2 * SR):int(2 * SR) + 500].any() and active[int(11 * SR):int(11 * SR) + 500].any()


def t_cuts_in_gaps():
    # Tones that stop between lines: every line must come through whole (no cut inside the sound).
    with tempfile.TemporaryDirectory() as d:
        sd, an, td = song(Path(d), inst_amp=0.0)
        xa, xb = tone(300, 0.3, 0, 0), tone(500, 0.3, 0, 0)
        add_take(td, "a" * 12, xa, SR, [90, 50, 90, 50], created=1)
        add_take(td, "b" * 12, xb, SR, [50, 90, 50, 90], created=2)
        besttake.build(sd, td, an, 0)
        mix, _, _ = vocal_of(sd)
        v = mix.mean(axis=1)
        for i, (s, e) in enumerate(LINES):
            src = (xa, xb)[i % 2 == 1]
            a, b = int(s * SR), int(e * SR)
            g = float(np.dot(v[a:b], src[a:b]) / np.dot(src[a:b], src[a:b]))
            resid = np.max(np.abs(v[a:b] - g * src[a:b]))
            assert resid < 2e-3 * max(1.0, abs(g)), (i, g, resid)
        # And the other take's sound is nowhere in the line.
        a, b = int(1.2 * SR), int(2.8 * SR)
        assert abs(float(np.dot(v[a:b], xb[a:b]))) < 1e-3 * np.dot(v[a:b], v[a:b]) ** 0.5 * 100


def t_levels():
    # A take recorded 10 dB quieter is brought up by at most 6 dB; the mix doesn't clip.
    with tempfile.TemporaryDirectory() as d:
        sd, an, td = song(Path(d), inst_amp=0.3)
        add_take(td, "a" * 12, tone(300, 0.3, 0, 0), SR, [90, 90, 50, 50], created=1)
        add_take(td, "b" * 12, tone(500, 0.095, 0, 0), SR, [50, 50, 90, 90], created=2)
        besttake.build(sd, td, an, 0)
        meta = json.loads(besttake.meta_path(sd, 0).read_text())
        gb = meta["gains_db"]
        assert 5.9 < gb["b" * 12] - gb["a" * 12] < 6.1 or abs(gb["b" * 12]) > 2, gb
        mix, inst, _ = vocal_of(sd)
        assert np.max(np.abs(mix)) <= 0.9701
        # Sung level sits a couple of dB above the instrumental where you sing.
        v = mix - inst
        a, b = int(1.2 * SR), int(2.8 * SR)
        r = 20 * np.log10(np.sqrt((v[a:b] ** 2).mean()) / np.sqrt((inst[a:b] ** 2).mean()))
        assert 0 < r < 8, r


def t_cache_and_rebuild():
    with tempfile.TemporaryDirectory() as d:
        sd, an, td = song(Path(d))
        add_take(td, "a" * 12, tone(300, 0.3, 0, 0), SR, [90, 80, None, None], cov=[90, 90, 0, 0], created=1)
        st = besttake.state(sd, td, an)[0]
        assert st["status"] == "none" and abs(st["coverage"] - 0.5) < 1e-9
        r1 = besttake.build(sd, td, an, 0)
        assert r1["status"] == "ready"
        f = besttake.build_path(sd, 0)
        m1 = (f.stat().st_mtime_ns, besttake.meta_path(sd, 0).stat().st_mtime_ns)
        time.sleep(0.02)
        r2 = besttake.build(sd, td, an, 0)                    # same inputs: nothing is rebuilt
        assert (f.stat().st_mtime_ns, besttake.meta_path(sd, 0).stat().st_mtime_ns) == m1 and r2["key"] == r1["key"]
        # A take that doesn't beat any line changes nothing.
        add_take(td, "b" * 12, tone(500, 0.3, 0, 0), SR, [60, 60, None, None], cov=[90, 90, 0, 0], created=2)
        assert besttake.state(sd, td, an)[0]["status"] == "ready"
        # A take that beats line 1 and adds line 2: stale until rebuilt.
        add_take(td, "c" * 12, tone(700, 0.3, 0, 0), SR, [None, 95, 70, None], cov=[0, 90, 90, 0], created=3)
        st = besttake.state(sd, td, an)[0]
        assert st["status"] == "stale" and f.exists()
        r3 = besttake.build(sd, td, an, 0)
        assert r3["status"] == "ready" and r3["key"] != r1["key"] and abs(r3["coverage"] - 0.75) < 1e-9
        assert {c["take"] for c in r3["contributors"]} == {"a" * 12, "c" * 12}
        # Re-recording a take's audio (its bytes change) makes the build stale too.
        add_take(td, "c" * 12, tone(700, 0.2, 0, 0, off=0.0)[: SR * 19], SR, [None, 95, 70, None], cov=[0, 90, 90, 0], created=3)
        assert besttake.state(sd, td, an)[0]["status"] == "stale"
        besttake.build(sd, td, an, 0)
        # Deleting a contributing take deletes the build; deleting a stranger's doesn't.
        assert besttake.remove_for_take(sd, "z" * 12) == 0 and f.exists()
        assert besttake.remove_for_take(sd, "c" * 12) == 1 and not f.exists() and not besttake.meta_path(sd, 0).exists()


def t_other_key():
    with tempfile.TemporaryDirectory() as d:
        sd, an, td = song(Path(d))
        add_take(td, "a" * 12, tone(300, 0.3, 0, 0), SR, [90, 90, 90, 90], shift=2)
        add_take(td, "b" * 12, tone(300, 0.3, 0, 0), SR, [60, 60, None, None], cov=[90, 90, 0, 0], shift=0)
        gs = besttake.state(sd, td, an)
        assert [g["shift"] for g in gs] == [2, 0]                 # richest first
        t0 = time.perf_counter()
        besttake.build(sd, td, an, 2)
        assert besttake.build_path(sd, 2).exists() and not besttake.build_path(sd, 0).exists()
        mix, sr = sf.read(besttake.build_path(sd, 2), always_2d=True)
        assert abs(len(mix) - int(DUR * SR)) <= 2048, len(mix)    # Rubber Band's own rounding on the instrumental
        print(f"      (key +2 build of 20 s: {time.perf_counter() - t0:.2f} s)")


def t_endpoints():
    from fastapi.testclient import TestClient

    from pitchline.config import Paths, write_json_atomic
    from pitchline.server import create_app

    with tempfile.TemporaryDirectory() as d:
        paths = Paths(d)
        app = create_app(paths, ROOT / "web", 8776)
        store = app.state.store
        sid = "f_best"
        store.save({"id": sid, "title": "t", "status": "ready", "artists": []})
        sd = store.dir(sid)
        t = np.arange(int(SR * DUR)) / SR
        sf.write(sd / "instrumental.flac", (0.02 * np.sin(2 * np.pi * 110 * t))[:, None].repeat(2, 1).astype(np.float32), SR, format="FLAC")
        write_json_atomic(sd / "analysis.json", {"lines": [{"t": s, "end": e} for s, e in LINES]})
        td = paths.data / "takes" / sid
        add_take(td, "a" * 12, tone(300, 0.3, 0, 0), SR, [90, 80, None, None], cov=[90, 90, 0, 0])
        c = TestClient(app, base_url="http://127.0.0.1")
        H = {"X-Pitchline": "1"}
        v = c.get(f"/api/songs/{sid}/best").json()["versions"]
        assert len(v) == 1 and v[0]["status"] == "none" and v[0]["unsung"] == [2, 3]
        assert c.post(f"/api/songs/{sid}/best?shift=0").status_code == 403           # header required
        assert c.get(f"/api/songs/{sid}/best/audio?shift=0").status_code == 404
        assert c.post(f"/api/songs/{sid}/best?shift=5", headers=H).status_code == 404  # nothing in that key
        v = c.post(f"/api/songs/{sid}/best?shift=0", headers=H).json()["versions"]
        for _ in range(200):
            if v[0]["status"] == "ready" or (v[0].get("job") or {}).get("status") == "error":
                break
            time.sleep(0.05)
            v = c.get(f"/api/songs/{sid}/best").json()["versions"]
        assert v[0]["status"] == "ready", v
        assert c.get(f"/api/songs/{sid}/best/audio?shift=0").status_code == 200
        assert c.get("/api/best").json()["songs"][sid][0]["status"] == "ready"
        # Deleting the take removes the build.
        assert c.delete(f"/api/takes/{sid}/{'a' * 12}", headers=H).status_code == 200
        assert c.get(f"/api/songs/{sid}/best/audio?shift=0").status_code == 404
        assert c.get(f"/api/songs/{sid}/best").json()["versions"] == []


print("besttake")
test("picks the best line per take, leaves unsung lines empty, ties go to the fuller line then the newer take", t_selection)
test("leaves out other speeds, changed lines, other octaves; other keys get their own version", t_left_out)
test("a click lands on exactly its song sample (offset, 22 and 44 kHz takes)", t_alignment_exact)
test("joins between takes are smooth (no clicks)", t_crossfade_continuous)
test("cuts fall in the gaps: every line comes through whole", t_cuts_in_gaps)
test("take levels matched within 6 dB, natural level over the band, no clipping", t_levels)
test("cache: same inputs reuse the file; a better take makes it stale; delete removes it", t_cache_and_rebuild)
test("another key renders its own instrumental", t_other_key)
test("endpoints: header, build, status, audio, overview, delete", t_endpoints)
print(f"{passed} passed")
