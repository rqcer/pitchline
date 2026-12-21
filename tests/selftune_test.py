"""Hear yourself in tune (selftune.py) and its endpoints. Silent: nothing is played.

  <app python> tests/selftune_test.py
"""

import io
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402

from pitchline import selftune, voice  # noqa: E402

SR = 22050
passed = 0


def test(label, fn):
    global passed
    fn()
    passed += 1
    print(f"  ok  {label}")


def voice_like(notes, sr=SR, vib_cents=30.0, vib_hz=5.5, burst=None, seed=0):
    """Harmonic tone with formant-like peaks and vibrato; optional noise burst (a consonant).

    notes: [(start_s, end_s, midi)]. Returns (signal, sung line per 10 ms frame, NaN = silent)."""
    rng = np.random.default_rng(seed)
    dur = max(e for _, e, _ in notes) + 0.4
    n = int(dur * sr)
    t = np.arange(n) / sr
    midi = np.full(n, np.nan)
    env = np.zeros(n)
    for s, e, m in notes:
        sel = (t >= s) & (t < e)
        midi[sel] = m + vib_cents / 100 * np.sin(2 * np.pi * vib_hz * (t[sel] - s))
        env[sel] = np.minimum(1, np.minimum((t[sel] - s) / 0.03, (e - t[sel]) / 0.03))
    f0 = 440 * 2 ** ((np.nan_to_num(midi, nan=57.0) - 69) / 12)
    ph = 2 * np.pi * np.cumsum(f0) / sr
    y = np.zeros(n)
    for h in range(1, 20):
        fh = f0 * h
        amp = (1 / h) * (1 + 2 * np.exp(-((fh - 700) / 250) ** 2) + 1.5 * np.exp(-((fh - 1200) / 300) ** 2))
        y += amp * np.sin(h * ph) * (fh < sr / 2)
    y = 0.25 * y / np.max(np.abs(y)) * env + 0.001 * rng.standard_normal(n)
    if burst:
        a, b = int(burst[0] * sr), int(burst[1] * sr)
        y[a:b] += 0.05 * rng.standard_normal(b - a)
    line = np.array([midi[min(n - 1, int(round(k * 0.01 * sr)))] for k in range(int(dur / 0.01))])
    return y.astype(np.float32), line


def hf_spikes(x, sr=SR):
    from scipy.ndimage import median_filter
    from scipy.signal import stft

    f, _, z = stft(x, sr, nperseg=512, noverlap=384)
    hf = 10 * np.log10(np.sum(np.abs(z[f > 5000]) ** 2, axis=0) + 1e-12)
    return (hf - median_filter(hf, size=9, mode="nearest") > 12) & (hf > np.percentile(hf, 50))


def note_medians(sig, notes):
    m = voice.analyze(sig, SR, 0, int((len(sig) / SR) * 100), device="cpu")["midi"]
    out = []
    for s, e, _ in notes:
        seg = m[int(s * 100) + 10: int(e * 100) - 10]
        seg = seg[np.isfinite(seg)]
        out.append((float(np.median(seg)), float(np.percentile(seg, 95) - np.percentile(seg, 5))))
    return out


SHARP = [(0.3, 2.3, 57.4), (2.7, 4.7, 60.4)]       # 40 cents sharp, with vibrato
TARGET = np.array([[0.3, 2.3, 57.0], [2.7, 4.7, 60.0]])


def t_sharp_vibrato():
    x, line = voice_like(SHARP, burst=(2.42, 2.58))
    y, st = selftune.tune(x, SR, 0, line, TARGET)
    assert len(y) == len(x) and y.dtype == np.float32
    assert st["notes_tuned"] == 2 and st["notes_kept"] == 0, st
    before, after = note_medians(x, SHARP), note_medians(y, SHARP)
    for (mb, vb), (ma, va), (_, _, tg) in zip(before, after, TARGET):
        assert abs(mb - tg) * 100 > 30, (mb, tg)            # the input really is sharp
        assert abs(ma - tg) * 100 < 10, (ma, tg)            # the output is on the note
        assert 0.7 < va / vb < 1.3, (va, vb)                # vibrato kept, not flattened
    # No clicks: no new high-frequency bursts, no sample jumps beyond the input's.
    sx, sy = hf_spikes(x), hf_spikes(y)
    near = np.convolve(sx.astype(int), np.ones(5, int), "same") > 0
    assert int((sy & ~near).sum()) == 0
    assert np.max(np.abs(np.diff(y))) < 1.2 * np.max(np.abs(np.diff(x))) + 1e-3


def t_unvoiced_copied():
    x, line = voice_like(SHARP, burst=(2.42, 2.58))
    y, _ = selftune.tune(x, SR, 0, line, TARGET)
    a, b = int(2.40 * SR), int(2.60 * SR)               # the consonant between the notes
    assert np.array_equal(y[a:b], x[a:b])
    assert np.array_equal(y[: int(0.25 * SR)], x[: int(0.25 * SR)])  # silence before the first note


def t_plan_octave_cap_boundaries():
    notes = np.array([[0.0, 1.0, 60.0], [1.0, 2.0, 62.0], [2.2, 3.0, 64.0]])
    line = np.full(300, np.nan)
    line[5:115] = 48.3        # sung an octave below, 30 c sharp, and late into the next note
    line[115:195] = 50.2      # the next note, an octave below, 20 c sharp
    line[225:290] = 59.0      # 5 semitones from 64 (and 7 from its octave): a different note
    segs = selftune.plan(line, 0, notes)
    tuned = [s for s in segs if s.status == "tuned"]
    assert len(tuned) == 2, segs
    assert abs(tuned[0].corr + 0.3) < 1e-6 and tuned[0].note == 0
    assert abs(tuned[1].corr + 0.2) < 1e-6 and tuned[1].note == 1
    assert abs(tuned[0].b - 115) <= 1, tuned[0]          # the cut follows your voice, not the melody
    kept = [s for s in segs if s.status == "kept"]
    assert len(kept) == 1 and kept[0].corr == 0.0
    curve = selftune.correction_curve(300, segs)
    assert abs(curve[60] + 0.3) < 1e-6 and abs(curve[150] + 0.2) < 1e-6 and abs(curve[260]) < 1e-6
    assert np.all(np.abs(np.diff(curve)) < 0.11)        # glides, never jumps
    # The scorer's lag: you sang everything 150 ms late -> still matched to the right notes.
    late = np.full(300, np.nan)
    late[20:110] = 60.4
    late[115:200] = 61.6
    segs = selftune.plan(late, 0, notes[:2], lag=15)
    assert [s.note for s in segs if s.status == "tuned"] == [0, 1]


def t_offset_speed_alignment():
    # A take sung at 80% speed whose recording starts 1.0 s into the played timeline.
    x, line_rec = voice_like([(0.3, 1.8, 57.4)])
    speed, offset = 0.8, 1.0
    # Song frame j sits at recording second j*0.01/speed - offset: build the line on song frames.
    j0 = int(round(offset * speed / 0.01))
    n = int(len(x) / SR * speed / 0.01)
    rec_t = (np.arange(j0, j0 + n) * 0.01) / speed - offset
    line = np.interp(rec_t, np.arange(len(line_rec)) * 0.01, np.nan_to_num(line_rec, nan=-1))
    line[(line < 0) | ~np.isfinite(line)] = np.nan
    notes = np.array([[(j0 * 0.01) + 0.3 * speed, (j0 * 0.01) + 1.8 * speed, 57.0]])
    y, st = selftune.tune(x, SR, j0, line, notes, offset=offset, speed=speed)
    assert st["notes_tuned"] == 1 and len(y) == len(x)
    (ma, _), = note_medians(y, [(0.3, 1.8, 57.0)])
    assert abs(ma - 57.0) * 100 < 10, ma


def t_endpoints():
    from fastapi.testclient import TestClient

    from pitchline.config import Paths, write_json_atomic
    from pitchline.server import create_app

    with tempfile.TemporaryDirectory() as d:
        paths = Paths(d)
        app = create_app(paths, ROOT / "web", 8775)
        app.state.settings.update({"take_audio_keep": 5})
        song_id = "f_tune"
        store = app.state.store
        store.save({"id": song_id, "title": "t", "status": "ready", "artists": []})
        write_json_atomic(store.dir(song_id) / "analysis.json",
                          {"hop": 0.01, "tuning_cents": 0, "notes": [{"s": s, "e": e, "p": p, "n": int(p)} for s, e, p in TARGET]})
        c = TestClient(app, base_url="http://127.0.0.1")
        H = {"X-Pitchline": "1"}
        x, line = voice_like(SHARP)
        cents = [int(round(m * 100)) if m == m else 0 for m in line]
        ids = []
        for k, overall in enumerate((70, 80)):
            r = c.post("/api/takes", headers=H, content=json.dumps({
                "song_id": song_id, "overall": overall, "mode": "full", "shift": 0, "speed": 1,
                "user": {"start": 0, "cents": cents}}))
            tid = r.json()["id"]
            ids.append(tid)
            p = paths.data / "takes" / song_id / f"{tid}.json"
            t = json.loads(p.read_text())   # as voice.py leaves a take after its precise pass
            t.update(audio={"sr": SR, "offset": 0.0, "speed": 1.0}, user_refined={"start": 0, "cents": cents, "shift": 0})
            write_json_atomic(p, t)
            sf.write(p.with_suffix(".flac"), x, SR, format="FLAC", subtype="PCM_16")
        tid = ids[1]
        base = f"/api/takes/{song_id}/{tid}/tuned"
        assert c.post(base).status_code == 403                       # header required
        assert c.get(base + "/audio").status_code == 404             # not rendered yet
        st = c.post(base, headers=H).json()
        for _ in range(200):
            if st["status"] in ("done", "error"):
                break
            time.sleep(0.05)
            st = c.get(base).json()
        assert st["status"] == "done", st
        assert st["stats"]["notes_tuned"] == 2 and st["offset"] == 0.0
        a = c.get(base + "/audio")
        assert a.status_code == 200 and a.headers["content-type"] == "audio/flac"
        y, sr = sf.read(io.BytesIO(a.content), dtype="float32")
        assert sr == SR and len(y) == len(x)
        assert c.post(base, headers=H).json()["status"] == "done"    # already there: no second render
        # The practice page in another key and speed: Rubber Band on the tuned take.
        q = "?shift=2&speed=0.8"
        st = c.post(base + q, headers=H).json()
        for _ in range(400):
            if st["status"] in ("done", "error"):
                break
            time.sleep(0.05)
            st = c.get(base + q).json()
        assert st["status"] == "done" and st["dshift"] == 2 and st["stretch"] == 0.8, st
        v, vsr = sf.read(io.BytesIO(c.get(base + "/audio" + q).content), dtype="float32")
        assert vsr == SR and abs(len(v) / (len(x) / 0.8) - 1) < 0.01
        assert c.get(base + "?shift=7&speed=1").status_code == 409   # too far from the key it was sung in
        # The guide: the better of the recent full takes with a recording.
        g = c.get(f"/api/songs/{song_id}/guide-take").json()["take"]
        assert g["id"] == tid and g["shift"] == 0 and g["speed"] == 1.0
        tdir = paths.data / "takes" / song_id
        assert len(list(tdir.glob(f"{tid}.tuned*.flac"))) == 2
        # The tuned files never count as recordings, and go when the recording is pruned.
        sf.write(tdir / f"{ids[0]}.tuned.flac", x, SR, format="FLAC", subtype="PCM_16")
        removed = voice.prune_recordings(tdir, 1)
        assert removed == [ids[0]] and not list(tdir.glob(f"{ids[0]}*.flac")), removed
        assert (tdir / f"{tid}.flac").exists() and len(list(tdir.glob(f"{tid}.tuned*.flac"))) == 2
        sf.write(tdir / "aaaaaaaaaaaa.tuned.flac", x, SR, format="FLAC", subtype="PCM_16")  # orphan
        voice.prune_recordings(tdir, 5)
        assert not (tdir / "aaaaaaaaaaaa.tuned.flac").exists()
        # Deleting the take deletes its tuned files.
        c.delete(f"/api/takes/{song_id}/{tid}", headers=H)
        assert not list(tdir.glob(f"{tid}*"))


def t_guide_prefers_whole_song():
    # A short take (a verse, then Finish) with a better score must not become the whole song's guide.
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        def take(tid, created, overall, rng, mode="full"):
            (d / f"{tid}.json").write_text(json.dumps({"id": tid, "created": created, "overall": overall, "mode": mode, "range": rng}))
            (d / f"{tid}.flac").write_bytes(b"")
        take("aaaaaaaaaaa1", 1, 68, [0, 336])
        take("aaaaaaaaaaa2", 2, 75, [20, 49])
        assert selftune.pick_guide(d)["id"] == "aaaaaaaaaaa1"
        take("aaaaaaaaaaa3", 3, 71, [5, 330])  # a better whole-song take wins
        assert selftune.pick_guide(d)["id"] == "aaaaaaaaaaa3"
        for f in d.glob("aaaaaaaaaaa[13].*"):
            f.unlink()
        assert selftune.pick_guide(d)["id"] == "aaaaaaaaaaa2"  # only a short one: still a guide


print("selftune")
test("a sharp note with vibrato lands within 10 cents, vibrato kept, same length, no clicks", t_sharp_vibrato)
test("consonants and silence are copied sample for sample", t_unvoiced_copied)
test("notes: octave you sang, cap for wrong notes, cuts follow your voice, glides", t_plan_octave_cap_boundaries)
test("recording offset and practice speed line up", t_offset_speed_alignment)
test("endpoints: render, serve, other key/speed, guide take, prune, delete", t_endpoints)
test("the guide is a take that covers most of the song, not a short better one", t_guide_prefers_whole_song)
print(f"{passed} passed")
