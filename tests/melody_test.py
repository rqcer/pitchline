"""Fast checks for the melody tracker (RMVPE + fallback), the eval metrics, and refresh_melody.

Run:  python tests/melody_test.py   (the RMVPE checks are skipped when its weights aren't downloaded)
"""

import json
import sys
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from pitchline import pitch, rmvpe  # noqa: E402
import eval_melody as em  # noqa: E402


def tone(f0_hz, secs, sr=44100, start=0.3):
    t = np.arange(int(sr * secs)) / sr
    f = np.interp(t, [0, secs], f0_hz) if np.ndim(f0_hz) else np.full_like(t, f0_hz)
    ph = 2 * np.pi * np.cumsum(f) / sr
    x = sum(np.sin(k * ph) / k ** 1.2 for k in range(1, 15)) * 0.2
    x[: int(start * sr)] = 0
    return x.astype(np.float32)


def test_grid_and_mel():
    assert abs(rmvpe.bins_to_hz(0) - 31.70) < 0.01  # same 20-cent grid as CREPE
    w = rmvpe._mel_filters()
    assert w.shape == (128, 513) and (w >= 0).all() and (w.sum(axis=1) > 0).all()
    sal = np.zeros((3, 360), np.float32)
    sal[:, 100], sal[:, 101] = 1.0, 1.0
    assert np.allclose(rmvpe.local_average(sal), 100.5)


def test_metrics():
    ref = np.array([np.nan, 60, 60, 60, np.nan])
    est = np.array([60, 60, 72, np.nan, np.nan])
    m = em.frame_metrics(est, ref)
    assert abs(m["vr"] - 2 / 3) < 1e-9 and abs(m["vfa"] - 0.5) < 1e-9
    assert abs(m["rpa"] - 1 / 3) < 1e-9 and abs(m["rca"] - 2 / 3) < 1e-9 and abs(m["oct"] - 0.5) < 1e-9
    notes = em.note_metrics([{"s": 0.02, "e": 0.5, "n": 60}, {"s": 1.0, "e": 1.2, "n": 62}],
                            [{"s": 0.0, "e": 0.5, "midi": 60}, {"s": 1.2, "e": 1.5, "midi": 62}])
    assert abs(notes["note_f"] - 0.5) < 1e-9


def test_tracker():
    if not rmvpe.is_downloaded():
        print("  (RMVPE weights not downloaded: skipping tracker checks)")
        return
    x = tone(220.0, 2.0)
    ref = pitch.extract_reference(x, 44100, device="cpu")
    assert ref["tracker"] == "rmvpe+crepe"  # RMVPE voicing, pitch from the averaged RMVPE/CREPE map
    m = ref["midi"][~np.isnan(ref["midi"])]
    assert len(m) > 120, len(m)
    assert abs(np.median(m) - pitch.hz_to_midi(220.0)) < 0.1  # within 10 cents
    assert np.isnan(ref["midi"][:20]).all()  # silence stays unvoiced
    assert len(ref["midi"]) == len(ref["rms_db"]) == 1 + int(len(x) * 16000 / 44100) // 160
    alone = pitch.extract_reference(x, 44100, device="cpu", tracker="rmvpe")  # either tracker alone
    assert alone["tracker"] == "rmvpe" and np.nanmedian(alone["midi"]) - np.median(m) < 0.1
    crepe = pitch.extract_reference(x, 44100, device="cpu", tracker="crepe-full")
    assert crepe["tracker"] == "crepe-full" and abs(np.nanmedian(crepe["midi"]) - np.median(m)) < 0.1


def test_refresh_melody():
    if not rmvpe.is_downloaded():
        return
    from pitchline.pipeline import refresh_melody

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        x = np.concatenate([tone(196.0, 1.5), tone(262.0, 1.5)])
        sf.write(d / "vocals.flac", np.stack([x, x]).T, 44100)
        n = 1 + int(len(x) * 16000 / 44100) // 160
        old = {"version": 3, "hop": 0.01, "duration": len(x) / 44100, "tuning_cents": 0.0,
               "ref": {"cents": [0] * n, "conf": [0] * n, "rms": [-90] * n, "gate_db": -50.0},
               "notes": [], "phrases": [], "lines": [], "melody": {"source": "vocals"},
               "sync": {"version": 1, "leaks_removed_s": 0.0}, "key": {"name": "C major"}}
        new = refresh_melody(d, old, device="cpu")
        assert new["melody"]["tracker"] == "rmvpe+crepe" and new["melody"]["version"] == pitch.MELODY_VERSION == 5
        assert len(new["ref"]["cents"]) == n and len(new["ref"]["conf"]) == n
        assert [nt["n"] for nt in new["notes"]] == [55, 60], new["notes"]
        assert new["key"] == old["key"] and old["notes"] == []  # rest kept, input not modified
        json.dumps(new)
        # With the instrumental there, the key is detected again (it reads the melody's notes too).
        sf.write(d / "instrumental.flac", np.stack([x, x]).T * 0.5, 44100)
        new2 = refresh_melody(d, old, device="cpu")
        assert new2["key"] != old["key"] and new2["key"]["name"] and "key_alternatives" in new2
        assert new2["notes"] == new["notes"] and new2["tuning_cents"] == 0.0


def test_note_boundaries():
    from pitchline.notes import segment_notes

    # Boundaries sit where the pitch changes, not where the 110 ms smoothing finishes the change.
    midi = np.concatenate([np.full(100, 60.0), np.full(40, 64.0), np.full(100, 62.0)])
    midi[100:103] = [61.0, 62.0, 63.0]  # a 30 ms glide into the new note
    notes = segment_notes(midi, 0.0)
    assert [n["n"] for n in notes] == [60, 64, 62], notes
    assert abs(notes[0]["e"] - 1.01) <= 0.011 and notes[1]["s"] == notes[0]["e"]
    assert abs(notes[1]["e"] - 1.40) <= 0.011 and notes[2]["e"] == 2.4
    # Two syllables on one pitch that the voicing bridged: split at a sharp level dip, not a soft one.
    same = np.full(120, 62.0)
    rms = np.full(120, -20.0)
    rms[58:62] = [-28.0, -36.0, -36.0, -28.0]
    assert [(n["s"], n["e"]) for n in segment_notes(same, 0.0, rms_db=rms)] == [(0.0, 0.59), (0.59, 1.2)]
    rms[58:62] = [-23.0, -27.0, -27.0, -23.0]  # 7 dB: vibrato, tremolo or a soft consonant
    assert len(segment_notes(same, 0.0, rms_db=rms)) == 1 and len(segment_notes(same, 0.0)) == 1


def _sal_for(midi, extra=None):
    """A salience map with a peak at each frame's pitch (and optionally at extra[i] semitones from it)."""
    sal = np.zeros((len(midi), 360), np.float32)
    for i, m in enumerate(midi):
        if np.isnan(m):
            continue
        b = int(round((1200 * np.log2(pitch.midi_to_hz(m) / 10.0) - rmvpe.CENTS0) / 20.0))
        sal[i, b] = 0.9
        if extra is not None and not np.isnan(extra[i]):
            sal[i, b + int(round(extra[i] * 5))] = 0.4
    return sal


def test_octave_repairs_need_salience():
    from pitchline.notes import fix_harmonic_errors, segment_notes

    # A real leap up an octave and back (60 -> 72 -> 60) looks like a harmonic error to the
    # note-level repair; inside the song's usual range it may only fold it when the map shows
    # energy an octave below. (The second phrase, around 69, sets that range.)
    midi = np.concatenate([np.full(60, 62.0), np.full(100, 60.0), np.full(30, 72.0), np.full(100, 60.0),
                           np.full(60, 59.0), np.full(50, np.nan), np.full(150, 69.0)])
    leap = slice(160, 190)
    assert np.allclose(pitch.octave_support(_sal_for(midi), midi, -12.0)[leap], 0.0)
    rough = segment_notes(midi, 0.0)
    assert [n["n"] for n in rough] == [62, 60, 72, 60, 59, 69]
    folded, _ = fix_harmonic_errors(midi, rough)  # no map: the old behaviour folds the leap
    assert np.allclose(folded[leap], 60.0)
    kept, notes = fix_harmonic_errors(midi, rough, sal=_sal_for(midi))
    assert np.allclose(kept, midi, equal_nan=True) and [n["n"] for n in notes] == [62, 60, 72, 60, 59, 69]
    lock = np.full(len(midi), np.nan)
    lock[leap] = -12.0  # the tracker locked onto the 2nd harmonic: the true pitch shows too
    fixed, notes = fix_harmonic_errors(midi, rough, sal=_sal_for(midi, lock))
    assert np.allclose(fixed[leap], 60.0) and [n["n"] for n in notes] == [62, 60, 59, 69]
    # An octave below the usual range (a sub-octave error) is folded even without support.
    low = midi.copy()
    low[leap] = 48.0
    fixed, notes = fix_harmonic_errors(low, segment_notes(low, 0.0), sal=_sal_for(low))
    assert np.allclose(fixed[leap], 60.0) and [n["n"] for n in notes] == [62, 60, 59, 69]
    # Frame-level octave repair: same rule for a short excursion inside one voiced run.
    run = np.concatenate([np.full(60, 57.0), np.full(12, 69.0), np.full(60, 57.0), np.full(10, np.nan),
                          np.full(100, 67.0)])
    assert np.allclose(pitch.repair_octaves(run)[60:72], 57.0)
    assert np.allclose(pitch.repair_octaves(run, _sal_for(run)), run, equal_nan=True)
    lock = np.full(len(run), np.nan)
    lock[60:72] = -12.0
    assert np.allclose(pitch.repair_octaves(run, _sal_for(run, lock))[60:72], 57.0)


def test_continuity_tracking():
    # Two voices: the line (60, then a real step up to 64) and a harmony at 67 that is louder than
    # the line for 50 ms and again for 120 ms. The frame peak hops; the followed path stays on the
    # line through the short hop, follows the step within two frames, and gives in to the harmony
    # only where it clearly wins for long enough.
    line = np.r_[np.full(150, 60.0), np.full(150, 64.0)]
    sal = _sal_for(line) * (0.7 / 0.9)
    harm = _sal_for(np.array([67.0]))[0] / 0.9
    sal[:, :] += 0.45 * harm
    sal[60:65] += 0.4 * harm      # 50 ms: the harmony louder than the line (0.85 vs 0.7)
    sal[200:212] += 0.9 * harm    # 120 ms: much louder (1.35 vs 0.7) - lost to it
    lo, hi = pitch._bin_range()
    peak = np.argmax(sal[:, lo:hi], axis=1)
    path = pitch.continuity_path(sal[:, lo:hi])
    to_midi = lambda b: pitch.hz_to_midi(rmvpe.bins_to_hz(np.asarray(b) + lo))
    assert np.all(np.abs(to_midi(peak[60:65]) - 67) < 0.2)       # the frame peak hops
    assert np.all(np.abs(to_midi(path[55:70]) - 60) < 0.2)       # the path holds the line
    assert np.all(np.abs(to_midi(path[152:200]) - 64) < 0.2)     # and follows the real step
    assert np.all(np.abs(to_midi(path[202:210]) - 67) < 0.2)     # a long, clear win still switches
    hz = pitch.follow(sal)
    assert np.all(np.abs(pitch.hz_to_midi(hz[55:70]) - 60) < 0.2)
    assert len(pitch.continuity_path(np.zeros((0, 10), np.float32))) == 0


def test_bridge_spikes():
    # A 40 ms excursion of 7 semitones inside a voiced run is bridged; a 300 ms one (a real note),
    # an excursion at the run's end and a small step are left alone.
    m = np.r_[np.full(50, 60.0), np.full(4, 67.0), np.full(50, 60.0), np.full(30, 67.0), np.full(50, 60.0),
              np.full(20, 62.0), np.full(3, 70.0), np.full(10, np.nan), np.full(40, 55.0)]
    out = pitch.bridge_spikes(m)
    assert np.allclose(out[50:54], 60.0)
    assert np.allclose(out[104:134], 67.0) and np.allclose(out[184:204], 62.0)
    assert np.allclose(out[204:207], 70.0)  # at the end of a run: no way back seen
    assert np.allclose(out, np.r_[out[:50], np.full(4, 60.0), m[54:]], equal_nan=True)
    # A sloped neighbourhood: the bridge is a line between the frames either side.
    s = np.r_[np.linspace(60, 61, 20), np.full(5, 52.0), np.linspace(61, 62, 20)]
    b = pitch.bridge_spikes(s)
    assert np.all((b[20:25] >= 60.9) & (b[20:25] <= 61.1))


def test_octave_fifth_needs_salience():
    # The one-sided harmonic repair would move a confidently traced phrase ending 19 semitones down
    # onto a stray low note before it. Inside the usual range with nothing at the target, it stays.
    from pitchline.notes import fix_harmonic_errors, segment_notes

    midi = np.r_[np.full(200, 58.0), np.full(30, np.nan), np.full(20, 41.0), np.full(10, np.nan),
                 np.full(40, 60.0), np.full(40, 60.0) + 0.0, np.full(200, np.nan), np.full(200, 62.0)]
    rough = segment_notes(midi, 0.0)
    folded, _ = fix_harmonic_errors(midi, rough)
    assert np.allclose(folded[260:340], 41.0)  # no map: moved
    kept, _ = fix_harmonic_errors(midi, rough, sal=_sal_for(midi))
    assert np.allclose(kept[260:340], 60.0)
    lock = np.full(len(midi), np.nan)
    lock[260:340] = -19.0  # locked onto the 3rd harmonic: the true pitch shows in the map
    fixed, _ = fix_harmonic_errors(midi, rough, sal=_sal_for(midi, lock))
    assert np.allclose(fixed[260:340], 41.0)


def test_unsure_notes():
    # A note whose traced pitch has little salience (another voice louder, or breathy singing) is
    # flagged; a well-supported note is not, and nothing is flagged without a map.
    from pitchline.notes import mark_unsure, segment_notes

    midi = np.r_[np.full(50, 60.0), np.full(10, np.nan), np.full(50, 64.0)]
    sal = _sal_for(midi)
    sal[60:110] *= 0.3 / 0.9
    at = pitch.salience_at(sal, midi)
    assert np.allclose(at[:50], 0.9) and np.allclose(at[50:60], 0.0) and np.allclose(at[60:], 0.3)
    assert pitch.salience_at(None, midi) is None
    notes = mark_unsure(segment_notes(midi, 0.0), at)
    assert [n.get("u") for n in notes] == [None, 1]
    assert all("u" not in n for n in mark_unsure(segment_notes(midi, 0.0), None))


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"ok {name}")
