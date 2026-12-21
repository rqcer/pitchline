"""Tests for RoFormer separation plumbing and non-blocking song updates.

    PYTHONPATH=backend python tests/separation_test.py

The real-model check runs only when the Mel-RoFormer checkpoint is in the app's models folder
(or PITCHLINE_MODELS points at a folder that has it).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from pitchline import roformer  # noqa: E402

passed = 0
failed = 0


def test(name):
    def deco(fn):
        global passed, failed
        try:
            fn()
            passed += 1
            print(f"  ok  {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  FAIL {name}\n       {type(e).__name__}: {e}")
        return fn
    return deco


class Scale(torch.nn.Module):
    """Stand-in network: returns k * input as its one stem."""

    def __init__(self, k=1.0):
        super().__init__()
        self.k = k

    def forward(self, x):
        return (self.k * x).unsqueeze(1)


roformer.SPECS["_test"] = {"chunk": 4410, "overlap": 2}


@test("chunks overlap and fade into each other without seams (any length)")
def _():
    rng = np.random.default_rng(1)
    for n in (1000, 2205, 4410, 9999, 44100 + 123):
        x = rng.standard_normal((2, n)).astype(np.float32)
        y = roformer.separate(Scale(), x, "_test", "cpu", batch_size=3)
        assert y.shape == x.shape, (n, y.shape)
        err = np.max(np.abs(y - x))
        assert err < 1e-5, f"length {n}: max error {err}"


@test("output is scaled exactly (weights normalise)")
def _():
    x = np.random.default_rng(2).standard_normal((2, 30000)).astype(np.float32)
    y = roformer.separate(Scale(0.5), x, "_test", "cpu", batch_size=2)
    assert np.allclose(y, 0.5 * x, atol=1e-5)


@test("progress reaches 1")
def _():
    seen = []
    roformer.separate(Scale(), np.zeros((2, 20000), np.float32), "_test", "cpu", progress=seen.append)
    assert seen and abs(seen[-1] - 1.0) < 1e-9 and all(a <= b for a, b in zip(seen, seen[1:]))


@test("rotary embedding rotates interleaved pairs by position x frequency")
def _():
    rot = roformer.RotaryEmbedding(8)
    t = torch.randn(2, 3, 5, 8)
    out = rot.rotate_queries_or_keys(t)
    pos = torch.arange(5, dtype=torch.float32)
    ang = torch.outer(pos, rot.freqs.detach())  # (5, 4): one angle per pair
    z = torch.complex(t[..., 0::2], t[..., 1::2]) * torch.exp(1j * ang)
    ref = torch.stack((z.real, z.imag), dim=-1).flatten(-2)
    assert torch.allclose(out, ref, atol=1e-5), (out - ref).abs().max()


@test("every supported checkpoint builds with the parameter count its file implies")
def _():
    for name, spec in roformer.SPECS.items():
        if name == "_test":
            continue
        net = (roformer.BSRoformer if spec["arch"] == "bs" else roformer.MelBandRoformer)(**spec["params"])
        n = sum(p.numel() for p in net.parameters())
        assert 2.0e7 < n < 3.0e8, (name, n)


def _models_dir() -> Path:
    env = os.environ.get("PITCHLINE_MODELS")
    if env:
        return Path(env) / "roformer"
    return Path.home() / "Library/Application Support/Pitchline/data/models/roformer"


roformer.configure(_models_dir())


@test("Mel-RoFormer separates the simulated singer from the backing (if downloaded)")
def _():
    if not roformer.is_downloaded("mel_roformer_kim"):
        print("       (skipped: model not downloaded)")
        return
    from pitchline.audio_io import read_audio

    d = Path(__file__).resolve().parents[1] / ".devdata" / "testsong"
    if not (d / "test_song.wav").exists():
        print("       (skipped: run scripts/make_test_song.py first)")
        return
    mix, sr = read_audio(d / "test_song.wav")
    voc, _ = read_audio(d / "test_vocal.wav")
    mix = mix if mix.shape[0] == 2 else np.tile(mix.reshape(1, -1), (2, 1))
    voc = voc.mean(axis=0) if voc.ndim == 2 else voc
    n = min(mix.shape[-1], voc.shape[-1], 12 * sr)
    dev = "mps" if torch.backends.mps.is_available() else "cpu"
    net = roformer.load("mel_roformer_kim", dev)
    est = roformer.separate(net, mix[:, :n].astype(np.float32), "mel_roformer_kim", dev).mean(axis=0)
    ref = voc[:n]
    sdr = 10 * np.log10(np.sum(ref ** 2) / np.sum((ref - est) ** 2))
    assert sdr > 4, f"vocal SDR {sdr:.1f} dB"  # Demucs htdemucs_ft scores 1.4 dB on this song
    print(f"       vocal SDR on the simulated song: {sdr:.1f} dB")


@test("lead melody: lead notes kept, gaps in real lyric lines filled near the lead's register, ad-libs not")
def _():
    from pitchline import leadmelody, wordsync

    hop, n = 0.01, 1000
    allv, lead = np.full(n, np.nan), np.full(n, np.nan)
    allv[0:300] = lead[0:300] = 60.0       # both agree
    allv[300:400] = 64.0                    # the lead model dropped this, inside a lyric line, near the lead's register
    allv[400:500] = 79.0                    # far above the lead's register: an ad-lib or harmony
    lead[500:700], allv[500:700] = 62.0, 66.0  # both sing, different notes: the lead wins
    allv[750:850] = 61.0                    # inside an ad-lib line
    ref = lambda m: {"midi": m, "conf": np.where(np.isnan(m), 0.0, 0.9), "rms_db": np.full(n, -20.0), "gate_db": -50.0}
    lines = [{"t": 0.0, "end": 5.0, "text": "a real line here"}, {"t": 5.0, "end": 7.4, "text": "another line"},
             {"t": 7.5, "end": 8.6, "text": "(Yeah)"}]
    out, st = leadmelody.merge(ref(allv), ref(lead), lines, hop, wordsync.is_adlib)
    m = out["midi"]
    assert np.all(m[0:300] == 60) and np.all(m[300:400] == 64), "gap filled"
    assert np.all(np.isnan(m[400:500])), "far register not filled"
    assert np.all(m[500:700] == 62), "lead wins where both sing"
    assert np.all(np.isnan(m[750:850])), "ad-lib line not filled"
    assert st["source"] == "lead" and st["filled_s"] == 1.0, st


@test("lead melody: if the lead model heard almost nothing, the full-vocal melody is kept")
def _():
    from pitchline import leadmelody, wordsync

    n = 500
    allv = np.full(n, 60.0)
    lead = np.full(n, np.nan)
    lead[:10] = 60.0
    ref = lambda m: {"midi": m, "conf": np.ones(n), "rms_db": np.full(n, -20.0), "gate_db": -50.0}
    out, st = leadmelody.merge(ref(allv), ref(lead), [], 0.01, wordsync.is_adlib)
    assert st["source"] == "vocals" and np.all(out["midi"] == 60.0)


# ---- non-blocking re-analysis --------------------------------------------------------------

def _store(tmp: Path):
    from pitchline.config import Paths, Settings
    from pitchline.songs import JobQueue, SongStore

    os.environ["PITCHLINE_DATA"] = str(tmp)
    paths = Paths(tmp)
    paths.songs.mkdir(parents=True, exist_ok=True)
    store = SongStore(paths)
    settings = Settings(paths.data / "settings.json")
    d = paths.songs / "song1"
    d.mkdir()
    (d / "source.wav").write_bytes(b"x")
    (d / "instrumental.flac").write_text("old inst")
    (d / "vocals.flac").write_text("old vocals")
    (d / "analysis.json").write_text(json.dumps({"lines": [{"t": 1.0, "end": 2.0, "text": "mine"}],
                                                 "lyrics": {"source": "manual", "plain": ""}}))
    (d / "renders").mkdir()
    (d / "renders" / "instrumental_s+2_r100.flac").write_text("old render")
    store.save({"id": "song1", "title": "T", "artists": [], "status": "ready", "analysis_version": 2,
                "source": {"kind": "file", "path": str(d / "source.wav")}})
    return store, JobQueue(store, settings), d


def _wait(jobs, job_id, timeout=10.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = jobs.get(job_id)
        if j and j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.02)
    raise TimeoutError(job_id)


@test("updating a ready song keeps it singable, then swaps the new analysis in")
def _():
    import pitchline.pipeline as pipeline

    with tempfile.TemporaryDirectory() as tmp:
        store, jobs, d = _store(Path(tmp))
        gate, seen = threading.Event(), {}

        def fake_analyze(src, out_dir, meta, **kw):
            seen["status_during"] = store.get("song1")["status"]
            seen["out_dir"] = Path(out_dir)
            seen["lyrics"] = kw.get("lyrics")
            gate.wait(5)
            out = Path(out_dir)
            (out / "instrumental.flac").write_text("new inst")
            (out / "vocals.flac").write_text("new vocals")
            (out / "lead.flac").write_text("new lead")
            a = {"duration": 10.0, "key": {"name": "C major"}, "tempo": 100.0, "range": {"low": 50, "high": 60},
                 "lines": [], "separation": {"model": "mel_roformer_kim"}}
            (out / "analysis.json").write_text(json.dumps(a))
            return a

        orig = pipeline.analyze
        pipeline.analyze = fake_analyze
        try:
            job = jobs.submit("song1")
            time.sleep(0.2)
            mid = store.get("song1")
            assert mid["status"] == "ready" and mid["updating"] == job["id"], mid
            assert (d / "instrumental.flac").read_text() == "old inst"
            gate.set()
            done = _wait(jobs, job["id"])
        finally:
            pipeline.analyze = orig
            jobs.stop()
        assert done["status"] == "done", done
        assert seen["status_during"] == "ready"
        assert seen["out_dir"] == d / ".update"
        assert seen["lyrics"] and seen["lyrics"]["source"] == "manual", seen["lyrics"]
        s = store.get("song1")
        assert s["status"] == "ready" and not s.get("updating") and s["analysis_version"] != 2, s
        assert (d / "instrumental.flac").read_text() == "new inst"
        assert (d / "lead.flac").read_text() == "new lead"
        assert not (d / "renders").exists(), "old key-change renders removed"
        assert not (d / ".update").exists()


@test("a failed update leaves the song and its files as they were")
def _():
    import pitchline.pipeline as pipeline

    with tempfile.TemporaryDirectory() as tmp:
        store, jobs, d = _store(Path(tmp))

        def boom(src, out_dir, meta, **kw):
            (Path(out_dir) / "instrumental.flac").write_text("half written")
            raise RuntimeError("separation exploded")

        orig = pipeline.analyze
        pipeline.analyze = boom
        try:
            job = jobs.submit("song1")
            done = _wait(jobs, job["id"])
        finally:
            pipeline.analyze = orig
            jobs.stop()
        assert done["status"] == "error"
        s = store.get("song1")
        assert s["status"] == "ready" and not s.get("updating") and "exploded" in s["update_error"], s
        assert (d / "instrumental.flac").read_text() == "old inst"
        assert (d / "renders" / "instrumental_s+2_r100.flac").exists()
        assert not (d / ".update").exists()


print(f"{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
