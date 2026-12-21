"""Precise pitch of a recorded take (voice.py) and the take audio endpoints.

  <app python> tests/voice_test.py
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

from pitchline import voice  # noqa: E402

SR = 48000
passed = 0


def test(label, fn):
    global passed
    fn()
    passed += 1
    print(f"  ok  {label}")


def sing(notes, sr=SR, noise_db=-62.0, seed=1):
    """A voice-like tone: harmonics falling 12 dB/octave, 5.5 Hz vibrato, silences between notes.

    notes: [(start_s, end_s, midi)]. Returns (signal, per-10ms truth midi with NaN for silence)."""
    rng = np.random.default_rng(seed)
    dur = max(e for _, e, _ in notes) + 0.5
    n = int(dur * sr)
    t = np.arange(n) / sr
    f0 = np.zeros(n)
    for s, e, m in notes:
        k = (t >= s) & (t < e)
        f0[k] = 440 * 2 ** ((m - 69) / 12) * 2 ** (0.25 / 12 * np.sin(2 * np.pi * 5.5 * (t[k] - s)))
    ph = 2 * np.pi * np.cumsum(f0) / sr
    x = sum((0.25 / h) * np.sin(h * ph) for h in range(1, 12))
    x = np.where(f0 > 0, x, 0.0) + 10 ** (noise_db / 20) * rng.standard_normal(n)
    frames = np.arange(int(dur / 0.01))
    truth = np.full(len(frames), np.nan)
    for s, e, m in notes:
        truth[(frames * 0.01 >= s + 0.03) & (frames * 0.01 < e - 0.03)] = m
    return x.astype(np.float32), truth


NOTES = [(0.5, 1.4, 50.0), (1.6, 2.5, 55.3), (2.7, 3.6, 59.0), (3.8, 4.9, 62.7), (5.1, 6.0, 47.0)]


def check_line(res, truth, i0=0):
    midi = res["midi"]
    m = ~np.isnan(truth[i0:i0 + len(midi)])
    t = truth[i0:i0 + len(midi)]
    voiced = ~np.isnan(midi[m])
    err = np.abs(midi[m][voiced] - t[m][voiced]) * 100
    # vibrato is +-25 c around the note: compare to the note centre with that leeway
    return voiced.mean(), np.mean(err < 50), np.median(err)


def t_precise():
    x, truth = sing(NOTES)
    res = voice.analyze(x, SR, 0, len(truth))
    rec, acc, med = check_line(res, truth)
    assert rec > 0.95, f"voiced {rec:.3f}"
    assert acc > 0.99, f"within 50 c {acc:.3f}"
    assert med < 22, f"median error {med:.1f} c (vibrato is +-25 c)"
    silent = np.isnan(truth) & (np.arange(len(truth)) * 0.01 < 0.45)
    assert np.isnan(res["midi"][silent]).all(), "silence before the first note stays unvoiced"


def t_offset_speed():
    # A loop at 80% speed: the recording starts 1.0 s into the played (slowed) audio. Song frame i
    # sits at buffer time i * 0.01 / 0.8, so a note sung at buffer 1.5-2.4 s is at song 1.2-1.92 s.
    x, _ = sing([(0.5, 1.4, 57.0)])
    res = voice.analyze(x, SR, 100, 220, offset=1.0, speed=0.8)
    midi = res["midi"]
    song_t = np.arange(100, 220) * 0.01
    inside = (song_t > 1.25) & (song_t < 1.88)
    outside = (song_t < 1.15) | (song_t > 1.97)
    assert np.mean(np.abs(midi[inside] - 57) < 0.5) > 0.95, "note lands on the song timeline"
    assert np.isnan(midi[outside]).all(), "nothing outside the note"


def t_align():
    x, truth = sing(NOTES)
    res = voice.analyze(x, SR, 0, len(truth))
    live = np.concatenate([np.full(2, np.nan), res["midi"][:-2]])  # live line 2 frames late
    lag, agree, agree0 = voice.align_lag(res["midi"], live)
    assert lag == 2 and agree > 0.95, (lag, agree, agree0)


def t_bleed_stays_unvoiced():
    # Music leaking from headphones at -50 dBFS under a -12 dBFS voice is not you singing.
    x, truth = sing(NOTES)
    t = np.arange(len(x)) / SR
    bleed = 10 ** (-50 / 20) * np.sin(2 * np.pi * 196 * t)
    y = (x + bleed).astype(np.float32)
    res = voice.analyze(y, SR, 0, len(truth))
    ft = np.arange(len(truth)) * 0.01
    gaps = ~np.any([(ft > s - 0.08) & (ft < e + 0.08) for s, e, _ in NOTES], axis=0)  # well clear of notes
    share = np.mean(~np.isnan(res["midi"][gaps]))
    assert gaps.sum() > 50 and share < 0.05, f"bleed voiced in {share:.2f} of the gaps"


def t_retention():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        for k, overall in enumerate([90, 50, 60, 70, 40]):
            tid = f"{k:012x}"
            (d / f"{tid}.json").write_text(json.dumps({"id": tid, "created": k, "overall": overall, "mode": "full"}))
            (d / f"{tid}.flac").write_bytes(b"x")
        removed = voice.prune_recordings(d, 2)
        left = sorted(p.stem for p in d.glob("*.flac"))
        assert left == [f"{0:012x}", f"{3:012x}", f"{4:012x}"], left  # best (90) + last two
        assert sorted(removed) == [f"{1:012x}", f"{2:012x}"]


def t_full_band():
    # A take keeps the top of the voice (breath, consonants, air above 11 kHz) that 22.05 kHz cut off,
    # a slower recording keeps its own rate, and a take saved at 22.05 kHz still reads back as before.
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        t = np.arange(SR * 2) / SR
        x = (0.3 * np.sin(2 * np.pi * 440 * t) + 0.05 * np.sin(2 * np.pi * 15000 * t)).astype(np.float32)
        info = voice.save_recording(d / "new.flac", x, SR)
        y, sr = sf.read(d / "new.flac", dtype="float32")
        assert sr == info["sr"] == voice.AUDIO_SR == 44100 and abs(info["duration"] - 2.0) < 0.01
        spec = np.abs(np.fft.rfft(y))
        freqs = np.fft.rfftfreq(len(y), 1 / sr)
        assert spec[(freqs > 14500) & (freqs < 15500)].max() > 0.1 * spec[(freqs > 400) & (freqs < 480)].max()
        info = voice.save_recording(d / "slow.flac", x[: SR // 2][::3], 16000)
        assert info["sr"] == 16000 and sf.info(str(d / "slow.flac")).samplerate == 16000
        sf.write(d / "old.flac", x[::2][: 22050], 22050, format="FLAC", subtype="PCM_16")  # an older take
        y, sr = sf.read(d / "old.flac", dtype="float32")
        assert sr == 22050 and len(y) == 22050


def t_endpoints():
    from fastapi.testclient import TestClient

    from pitchline.config import Paths, write_json_atomic
    from pitchline.server import create_app

    with tempfile.TemporaryDirectory() as d:
        paths = Paths(d)
        app = create_app(paths, ROOT / "web", 8774)
        app.state.settings.update({"take_audio_keep": 1, "vocal_range": {"low": 46, "high": 71}})
        song_id = "f_test"
        app.state.store.save({"id": song_id, "title": "t", "status": "ready", "artists": []})
        c = TestClient(app, base_url="http://127.0.0.1")
        H = {"X-Pitchline": "1"}
        x, truth = sing(NOTES)
        live = [int(round(m * 100)) if m == m else 0 for m in truth]
        ids = []
        for k in range(2):
            r = c.post("/api/takes", headers=H, content=json.dumps({"song_id": song_id, "overall": 70 + k, "mode": "full",
                                                                    "user": {"start": 0, "cents": live}}))
            ids.append(r.json()["id"])
            wav = io.BytesIO()
            sf.write(wav, x, SR, format="WAV", subtype="PCM_16")
            r = c.post(f"/api/takes/{song_id}/{ids[-1]}/voice?offset=0&speed=1", headers=H, content=wav.getvalue())
            assert r.status_code == 200, r.text
            assert r.json()["audio"]["sr"] == voice.AUDIO_SR
            for _ in range(300):
                st = c.get(f"/api/takes/{song_id}/{ids[-1]}/voice").json()
                if st["status"] in ("done", "error"):
                    break
                time.sleep(0.1)
            assert st["status"] == "done", st
            ref = st["refined"]
            assert ref["start"] == 0 and len(ref["cents"]) == len(live) and len(ref["rms"]) == len(live)
            assert ref["shift"] == 0 and ref["agreement"] > 0.95, {k: ref[k] for k in ("lag", "shift", "agreement")}
            got = np.array([v / 100 if v > 0 else np.nan for v in ref["cents"]])
            both = ~np.isnan(got) & ~np.isnan(truth)
            assert np.mean(np.abs(got[both] - truth[both]) < 0.5) > 0.98
        # Rescored by the page: kept, with the live line for comparison.
        r = c.put(f"/api/takes/{song_id}/{ids[1]}", headers=H, json={"overall": 75, "pitch_source": "refined",
                                                                  "user_live": {"start": 0, "cents": live}, "id": "nope"})
        assert r.status_code == 200
        t = c.get(f"/api/takes/{song_id}/{ids[1]}").json()
        assert t["overall"] == 75 and t["pitch_source"] == "refined" and t["id"] == ids[1] and t["audio_available"]
        a = c.get(f"/api/takes/{song_id}/{ids[1]}/audio")
        assert a.status_code == 200 and a.headers["content-type"] == "audio/flac"
        y, sr = sf.read(io.BytesIO(a.content))
        assert sr == voice.AUDIO_SR and y.ndim == 1 and abs(len(y) / sr - len(x) / SR) < 0.01
        # Keep 1: the newer take (75, also the best) keeps its recording, the older one loses it.
        assert not c.get(f"/api/takes/{song_id}/{ids[0]}").json()["audio_available"]
        assert c.post(f"/api/takes/{song_id}/{ids[0]}/voice", content=b"junk").status_code == 403  # header required
        assert c.post(f"/api/takes/{song_id}/{ids[0]}/voice", headers=H, content=b"junk").status_code == 400
        c.delete(f"/api/takes/{song_id}/{ids[1]}", headers=H)
        assert not (paths.data / "takes" / song_id / f"{ids[1]}.flac").exists()
        _ = write_json_atomic


print("voice")
test("refined line: voiced through notes, on pitch, silent between", t_precise)
test("refined line lands on song frames at any offset and speed", t_offset_speed)
test("cross-correlation finds a live line that trails", t_align)
test("headphone bleed between phrases stays unvoiced", t_bleed_stays_unvoiced)
test("retention: last N recordings plus the best full take", t_retention)
test("recordings keep the full band at 44.1 kHz; older 22.05 kHz files still read", t_full_band)
test("endpoints: upload, refine, rescore, serve audio, prune, delete", t_endpoints)
print(f"{passed} passed")
