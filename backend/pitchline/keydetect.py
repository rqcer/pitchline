"""Key, tuning, tempo and beat detection.

Key detection combines three pitch-class distributions and correlates them with
major/minor key profiles (Krumhansl-Kessler + Temperley, averaged):
  * harmonic chroma of the instrumental (chords),
  * bass chroma of the instrumental (roots, which point at the tonic),
  * the reference melody's note histogram (duration weighted, phrase endings emphasised).
"""

from __future__ import annotations

import numpy as np

NOTE_NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
# Spellings that read naturally for each key (sharps for sharp keys, flats for flat keys).
MAJOR_NAMES = ["C", "Db", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
MINOR_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "Bb", "B"]

_KK_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_KK_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
_TP_MAJOR = np.array([5.0, 2.0, 3.5, 2.0, 4.5, 4.0, 2.0, 4.5, 2.0, 3.5, 1.5, 4.0])
_TP_MINOR = np.array([5.0, 2.0, 3.5, 4.5, 2.0, 4.0, 2.0, 4.5, 3.5, 2.0, 1.5, 4.0])


def _z(v: np.ndarray) -> np.ndarray:
    v = np.asarray(v, dtype=np.float64)
    s = v.std()
    return (v - v.mean()) / s if s > 1e-12 else np.zeros_like(v)


MAJOR = (_z(_KK_MAJOR) + _z(_TP_MAJOR)) / 2
MINOR = (_z(_KK_MINOR) + _z(_TP_MINOR)) / 2


def key_name(tonic: int, mode: str) -> str:
    names = MAJOR_NAMES if mode == "major" else MINOR_NAMES
    return f"{names[tonic % 12]} {mode}"


def key_scores(pc: np.ndarray) -> np.ndarray:
    """Correlation of a 12-bin pitch-class vector with all 24 keys: [major x12, minor x12]."""
    v = _z(pc)
    out = np.zeros(24)
    for t in range(12):
        out[t] = np.dot(v, np.roll(MAJOR, t)) / 12.0
        out[12 + t] = np.dot(v, np.roll(MINOR, t)) / 12.0
    return out


def melody_histogram(notes: list[dict], t0: float = 0.0, t1: float = 1e9) -> np.ndarray:
    hist = np.zeros(12)
    for i, nt in enumerate(notes):
        s, e = max(nt["s"], t0), min(nt["e"], t1)
        if e <= s:
            continue
        w = e - s
        nxt = notes[i + 1]["s"] if i + 1 < len(notes) else 1e9
        if nxt - nt["e"] > 0.4:  # phrase-final notes tend to be stable scale tones
            w *= 1.6
        hist[nt["n"] % 12] += w
    return hist


def _chromas(y: np.ndarray, sr: int, hop: int):
    import librosa

    chroma = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=hop, bins_per_octave=36, n_octaves=6,
                                        fmin=librosa.note_to_hz("C2"))
    # Bass register only (C1-B2, ~33-123 Hz): where bass guitars/synth bass put the chord roots.
    bass = np.abs(librosa.cqt(y, sr=sr, hop_length=hop, fmin=librosa.note_to_hz("C1"),
                              n_bins=24, bins_per_octave=12))
    bass_raw = bass.reshape(2, 12, -1).sum(axis=0)
    bass_chroma = bass_raw / (bass_raw.max(axis=0, keepdims=True) + 1e-9)
    rms = librosa.feature.rms(y=y, frame_length=hop * 2, hop_length=hop)[0]
    n = min(chroma.shape[1], bass_chroma.shape[1], len(rms))
    return chroma[:, :n], bass_chroma[:, :n], rms[:n], bass_raw[:, :n]


def tonic_evidence(bass_raw: np.ndarray, frames_per_s: float, beats: list[float], notes: list[dict],
                   duration: float) -> np.ndarray:
    """How much each pitch class behaves like 'home' (0..~1 per class).

    Relative major/minor keys share all their notes; what separates them is which note the music
    rests on: the bass root on most beats, the chords the song starts and ends on, and the notes
    melody phrases end on.
    """
    E = np.zeros(12)
    edges = list(beats) if len(beats) >= 8 else list(np.arange(0.0, duration, 0.5))
    roots, weights = [], []
    for a, b in zip(edges[:-1], edges[1:]):
        fa = int(a * frames_per_s)
        fb = max(fa + 1, int(b * frames_per_s))
        seg = bass_raw[:, fa:fb].sum(axis=1)
        if seg.max() > 0:
            roots.append(int(np.argmax(seg)))
            weights.append(float(seg.max()))
    if roots:
        wts = np.array(weights)
        wts = np.minimum(wts / (np.median(wts) + 1e-9), 3.0)  # loud-bass beats count more, capped
        hist = np.bincount(roots, weights=wts, minlength=12)
        E += 0.35 * hist / (hist.max() + 1e-9)
        k = max(4, len(roots) // 16)
        E[np.bincount(roots[:k], minlength=12).argmax()] += 0.1
        E[np.bincount(roots[-k:], minlength=12).argmax()] += 0.2
    pe = np.zeros(12)
    for i, nt in enumerate(notes):
        nxt = notes[i + 1]["s"] if i + 1 < len(notes) else 1e9
        if nxt - nt["e"] > 0.35:
            pe[nt["n"] % 12] += nt["e"] - nt["s"]
    if pe.max() > 0:
        E += 0.25 * pe / pe.max()
    if notes:
        E[notes[-1]["n"] % 12] += 0.1
    return E


# Weights for the major-vs-relative-minor decision, tuned on scripts/eval_key.py
# (97.9% exact on songs that end on their home chord; relative-key confusion is the main miss
# on songs that fade out mid-loop).
MODE_PROFILE_WEIGHT = 0.5
MODE_LEADING_TONE_WEIGHT = 1.0


def decide_mode(scores: np.ndarray, home: np.ndarray, chroma_mean: np.ndarray) -> tuple[np.ndarray, dict]:
    """Two-step key decision.

    1. The scale (7-note collection) comes from the profile scores: a major key and its relative
       minor share the collection, so take the best collection.
    2. Major vs relative minor is decided mainly by which tonic the music treats as home
       (bass roots, opening/closing chords, phrase-ending notes), plus the raised 7th (leading
       tone) that minor-key songs often use, with the profile difference as a small tie-breaker.
    Returns (adjusted scores whose argmax is the decided key, confidence info).
    """
    coll = np.array([max(scores[t], scores[12 + (t + 9) % 12]) for t in range(12)])
    ranked = np.argsort(coll)[::-1]
    t_major = int(ranked[0])
    t_minor = (t_major + 9) % 12
    i_major, i_minor = t_major, 12 + t_minor
    raised7 = chroma_mean[(t_minor + 11) % 12]
    natural7 = chroma_mean[(t_minor + 10) % 12]
    leading = raised7 / (raised7 + natural7 + 1e-9)  # ~0 in natural minor / major, high with V-i cadences
    d = (home[t_minor] - home[t_major]) + MODE_PROFILE_WEIGHT * (scores[i_minor] - scores[i_major]) \
        + MODE_LEADING_TONE_WEIGHT * max(0.0, leading - 0.25)
    out = scores.copy()
    top = float(scores.max())
    winner, loser = (i_minor, i_major) if d > 0 else (i_major, i_minor)
    out[winner] = top + 0.05 + min(0.2, abs(d) * 0.2)
    out[loser] = top + 0.04
    scale_conf = float(np.clip((coll[ranked[0]] - coll[ranked[1]]) / 0.12, 0.0, 1.0))
    mode_conf = float(np.clip(abs(d) / 0.35, 0.0, 1.0))
    return out, {"scale": round(scale_conf, 3), "mode": round(mode_conf, 3),
                 "overall": round(scale_conf * (0.5 + 0.5 * mode_conf), 3)}


def _combine(chroma_mean, bass_mean, mel_hist):
    parts = [(0.5, chroma_mean), (0.2, bass_mean)]
    if mel_hist.sum() > 0:
        parts.append((0.3, mel_hist))
    total = sum(w for w, _ in parts)
    return sum(w * key_scores(v) for w, v in parts) / total


def detect(inst_mono: np.ndarray, sr: int, notes: list[dict]) -> dict:
    """Detect key (with confidence and alternatives), key changes, tuning, tempo and beats."""
    import librosa

    y = inst_mono.astype(np.float32)
    if sr != 22050:
        y = librosa.resample(y, orig_sr=sr, target_sr=22050)
        sr = 22050
    hop = 2048
    duration = len(y) / sr

    # Fraction of a semitone (-0.5..0.5) -> cents.
    tuning = float(librosa.estimate_tuning(y=y, sr=sr)) * 100.0
    chroma, bass, rms, bass_raw = _chromas(y, sr, hop)
    frames_per_s = sr / hop

    tempo, beats = 0.0, []
    try:
        onset_env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=512)
        tempo_arr, beat_frames = librosa.beat.beat_track(onset_envelope=onset_env, sr=sr, hop_length=512)
        tempo = float(np.atleast_1d(tempo_arr)[0])
        beats = [round(float(b), 3) for b in librosa.frames_to_time(beat_frames, sr=sr, hop_length=512)]
    except Exception:  # noqa: BLE001 - tempo is a nice-to-have
        pass

    w = rms / (rms.max() + 1e-9)
    chroma_mean = (chroma * w).sum(axis=1)
    bass_mean = (bass * w).sum(axis=1)
    scores = _combine(chroma_mean, bass_mean, melody_histogram(notes))
    home = tonic_evidence(bass_raw, frames_per_s, beats, notes, duration)
    scores, conf = decide_mode(scores, home, chroma_mean)
    order = np.argsort(scores)[::-1]
    best = int(order[0])

    def describe(idx: int) -> dict:
        mode = "major" if idx < 12 else "minor"
        tonic = idx % 12
        rel_tonic = (tonic + 9) % 12 if mode == "major" else (tonic + 3) % 12
        rel_mode = "minor" if mode == "major" else "major"
        return {"tonic": tonic, "mode": mode, "name": key_name(tonic, mode),
                "relative": key_name(rel_tonic, rel_mode), "score": round(float(scores[idx]), 4)}

    key = describe(best)
    key["confidence"] = conf["overall"]          # how sure we are of the scale and the mode
    key["scale_confidence"] = conf["scale"]      # same notes as the relative key either way
    key["mode_confidence"] = conf["mode"]        # major vs relative minor
    alternatives = [describe(int(i)) for i in order[1:4]]

    # Key changes: windowed analysis, majority-smoothed, segments >= 20 s.
    win, step = 24.0, 8.0
    seg_keys = []
    t = 0.0
    while t + 8.0 < duration:
        a, b = int(t * frames_per_s), int(min(duration, t + win) * frames_per_s)
        if b - a > 10:
            cm = (chroma[:, a:b] * w[a:b]).sum(axis=1)
            bm = (bass[:, a:b] * w[a:b]).sum(axis=1)
            sc = _combine(cm, bm, melody_histogram(notes, t, t + win))
            seg_keys.append((t, int(np.argmax(sc))))
        t += step
    changes = []
    if len(seg_keys) >= 4:
        ks = [k for _, k in seg_keys]
        smooth = [max(set(ks[max(0, i - 1): i + 2]), key=ks[max(0, i - 1): i + 2].count) for i in range(len(ks))]
        cur = smooth[0]
        start = seg_keys[0][0]
        segs = []
        for (t0, _), k in zip(seg_keys, smooth):
            if k != cur:
                segs.append((start, t0, cur))
                cur, start = k, t0
        segs.append((start, duration, cur))
        segs = [s for s in segs if s[1] - s[0] >= 20.0]
        for i in range(1, len(segs)):
            if segs[i][2] != segs[i - 1][2]:
                d = describe(segs[i][2])
                d["t"] = round(float(segs[i][0] + win / 2), 1)
                changes.append(d)

    return {
        "key": key,
        "alternatives": alternatives,
        "key_changes": changes,
        "tuning_cents": round(float(tuning), 1),
        "tempo": round(tempo, 1),
        "beats": beats,
    }
