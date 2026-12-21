"""Generate a synthetic "song" with a known vocal melody, for testing Pitchline.

Writes into an output folder:
  test_song.wav        full mix (backing + synthetic voice), 44.1 kHz stereo
  test_song.lrc        synced lyrics sidecar (so lyrics show up without a network lookup)
  test_vocal.wav       the clean synthetic voice alone (ground truth for pitch tracking)
  test_truth.json      melody notes (start, end, midi), key, tempo
  take_*.wav           simulated singer takes (perfect, flat, late, octave-down) for scoring tests

Usage:  python scripts/make_test_song.py OUT_DIR [--bars 16] [--seed 1]
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy import signal

SR = 44100
BPM = 100.0
BEAT = 60.0 / BPM

# A minor / C major progression: Am F C G, one chord per bar (4 beats).
CHORDS = [
    [57, 60, 64],  # Am  (A3 C4 E4)
    [53, 57, 60],  # F   (F3 A3 C4)
    [55, 60, 64],  # C   (G3 C4 E4)  (C/G voicing)
    [55, 59, 62],  # G   (G3 B3 D4)
]
BASS = [45, 41, 48, 43]  # A2 F2 C3 G2

# Melody phrases: list of (beats, midi or None for rest). Each phrase spans 2 bars (8 beats).
PHRASES = [
    [(1, 64), (0.5, 64), (0.5, 62), (1, 60), (1, 62), (2, 64), (2, None)],
    [(1, 67), (1, 69), (1, 67), (1, 64), (3, 62), (1, None)],
    [(0.5, 60), (0.5, 62), (1, 64), (1, 67), (1, 69), (2, 72), (1, 71), (1, None)],
    [(1, 69), (1, 67), (1, 64), (1, 62), (3, 69), (1, None)],
]
LYRICS = [
    "Sing it softly, sing it slow",
    "Follow where the high notes go",
    "Reach a little, climb the line",
    "Hold it steady, right on time",
]

VOWELS = {  # formant frequencies (Hz) and bandwidths for a few vowels (female-ish)
    "a": ([850, 1220, 2810], [80, 90, 120]),
    "e": ([600, 2060, 2840], [70, 100, 120]),
    "i": ([310, 2790, 3310], [50, 100, 150]),
    "o": ([590, 920, 2710], [70, 80, 120]),
    "u": ([370, 950, 2670], [50, 80, 120]),
}


def midi_to_hz(m):
    return 440.0 * 2.0 ** ((np.asarray(m, dtype=float) - 69.0) / 12.0)


def build_melody(n_bars: int, intro_beats: float = 4.0):
    """Returns list of notes dicts and list of lyric lines with times."""
    notes, lines = [], []
    t_beat = intro_beats
    phrase_idx = 0
    while t_beat < intro_beats + n_bars * 4 - 1e-6:
        phrase = PHRASES[phrase_idx % len(PHRASES)]
        lines.append({"t": t_beat * BEAT, "text": LYRICS[phrase_idx % len(LYRICS)]})
        for beats, midi in phrase:
            if midi is not None:
                notes.append({"start": t_beat * BEAT, "end": (t_beat + beats) * BEAT, "midi": midi})
            t_beat += beats
        phrase_idx += 1
    return notes, lines


def synth_voice(notes, total_len, rng, vibrato_cents=35.0, transpose=0.0, cents_fn=None,
                time_shift=0.0):
    """Additive voice synthesis with formants, legato glides, vibrato and breath noise."""
    n = int(total_len * SR)
    t = np.arange(n) / SR
    f0_midi = np.full(n, np.nan)
    amp = np.zeros(n)
    vowel_track = np.zeros(n, dtype=int)
    vowel_names = list(VOWELS)

    for i, note in enumerate(notes):
        s = note["start"] + time_shift
        e = note["end"] + time_shift - 0.04  # small articulation gap
        i0, i1 = max(0, int(s * SR)), min(n, int(e * SR))
        if i1 <= i0:
            continue
        m = note["midi"] + transpose
        if cents_fn is not None:
            m = m + cents_fn(note) / 100.0
        seg_t = t[i0:i1] - s
        dur = e - s
        pitch = np.full(i1 - i0, float(m))
        # Scoop into the note from below (singers do this), ~60 ms.
        scoop = np.clip(1.0 - seg_t / 0.06, 0, 1)
        pitch -= 0.6 * scoop ** 2
        # Vibrato on long notes, fading in after 250 ms.
        if dur > 0.5 and vibrato_cents > 0:
            fade = np.clip((seg_t - 0.25) / 0.2, 0, 1)
            pitch += fade * (vibrato_cents / 100.0) * np.sin(2 * np.pi * 5.6 * seg_t)
        f0_midi[i0:i1] = pitch
        env = np.minimum(1.0, seg_t / 0.03) * np.minimum(1.0, (dur - seg_t) / 0.06)
        env *= 0.85 + 0.15 * rng.random()
        amp[i0:i1] = np.clip(env, 0, 1)
        vowel_track[i0:i1] = i % len(vowel_names)

    voiced = ~np.isnan(f0_midi)
    # Fill pitch through gaps so phase stays continuous (amplitude is 0 there anyway).
    idx = np.arange(n)
    f0_filled = np.interp(idx, idx[voiced], f0_midi[voiced]) if voiced.any() else np.full(n, 60.0)
    hz = midi_to_hz(f0_filled)
    hz *= 1.0 + 0.002 * signal.lfilter([1], [1, -0.999], rng.standard_normal(n)) / 30.0  # jitter
    phase = 2 * np.pi * np.cumsum(hz) / SR

    src = np.zeros(n)
    for k in range(1, 40):
        mask = (k * hz) < 9000
        if not mask.any():
            break
        src += mask * np.sin(k * phase) / (k ** 1.15)
    src += 0.04 * rng.standard_normal(n)  # breath noise

    # Formant filtering per vowel region (filter whole signal per vowel, then select).
    out = np.zeros(n)
    for vi, name in enumerate(vowel_names):
        sel = vowel_track == vi
        if not sel.any():
            continue
        freqs, bws = VOWELS[name]
        y = np.zeros(n)
        for f, bw in zip(freqs, bws):
            q = f / bw
            b, a = signal.iirpeak(f, q, fs=SR)
            y += signal.lfilter(b, a, src) * (1.0 if f < 1000 else 0.6)
        out[sel] = y[sel]
    # Smooth the amplitude envelope (avoid clicks) and apply.
    amp = signal.filtfilt(*signal.butter(2, 40 / (SR / 2)), amp)
    voice = out * amp
    voice /= np.max(np.abs(voice)) + 1e-9
    truth_f0 = np.where(amp > 0.05, f0_midi, np.nan)
    return voice * 0.9, truth_f0


def simple_reverb(x, rng, decay=1.2, mix=0.18):
    n_ir = int(decay * SR)
    ir = rng.standard_normal(n_ir) * np.exp(-np.arange(n_ir) / (decay * SR / 6.9))
    ir[0] = 0
    wet = signal.fftconvolve(x, ir)[: len(x)]
    wet /= np.max(np.abs(wet)) + 1e-9
    return (1 - mix) * x + mix * wet * np.max(np.abs(x))


def synth_backing(total_len, n_bars, intro_beats, rng):
    n = int(total_len * SR)
    out = np.zeros((2, n))

    def add(sig, start, gain, pan=0.0):
        i0 = int(start * SR)
        i1 = min(n, i0 + len(sig))
        if i0 >= n:
            return
        sig = sig[: i1 - i0]
        out[0, i0:i1] += sig * gain * math.cos((pan + 1) * math.pi / 4)
        out[1, i0:i1] += sig * gain * math.sin((pan + 1) * math.pi / 4)

    # Pads / chords: detuned saws through a lowpass, one chord per bar.
    lp = signal.butter(2, 1800 / (SR / 2), output="sos")
    for bar in range(-1, n_bars):
        start = (intro_beats + bar * 4) * BEAT
        if start < 0:
            start, chord_i = 0.0, 0
        else:
            chord_i = bar % 4
        dur = 4 * BEAT
        tt = np.arange(int(dur * SR)) / SR
        env = np.minimum(1, tt / 0.08) * np.minimum(1, (dur - tt) / 0.15)
        chord = np.zeros_like(tt)
        for m in CHORDS[chord_i]:
            for det in (-0.07, 0.07):
                f = midi_to_hz(m + det)
                chord += signal.sawtooth(2 * np.pi * f * tt + rng.random() * 6.28)
        chord = signal.sosfilt(lp, chord) * env
        add(chord, start, 0.05, pan=-0.3)
        add(chord, start, 0.05, pan=0.3)
        # Bass: root note per beat.
        for b in range(4):
            bt = np.arange(int(BEAT * SR)) / SR
            f = midi_to_hz(BASS[chord_i])
            bass = np.sin(2 * np.pi * f * bt) + 0.3 * np.sin(4 * np.pi * f * bt)
            bass *= np.exp(-bt / 0.35) * np.minimum(1, bt / 0.005)
            add(bass, start + b * BEAT, 0.22)
        # Drums.
        for b in range(4):
            bt = np.arange(int(0.25 * SR)) / SR
            if b in (0, 2):  # kick
                f = 50 + 90 * np.exp(-bt / 0.03)
                kick = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-bt / 0.12)
                add(kick, start + b * BEAT, 0.45)
            else:  # snare
                noise = rng.standard_normal(len(bt))
                sn = signal.sosfilt(signal.butter(2, [900 / (SR / 2), 6000 / (SR / 2)], "band", output="sos"), noise)
                sn = sn * np.exp(-bt / 0.07) + 0.4 * np.sin(2 * np.pi * 190 * bt) * np.exp(-bt / 0.05)
                add(sn, start + b * BEAT, 0.18)
            for h in range(2):  # hats on 8ths
                ht = np.arange(int(0.06 * SR)) / SR
                hat = signal.sosfilt(signal.butter(2, 7000 / (SR / 2), "high", output="sos"), rng.standard_normal(len(ht)))
                add(hat * np.exp(-ht / 0.015), start + (b + h * 0.5) * BEAT, 0.06, pan=0.4)
    return out


def to_lrc(lines):
    out = ["[ti:Pitchline Test Song]", "[ar:Pitchline]"]
    for ln in lines:
        m, s = divmod(ln["t"], 60)
        out.append(f"[{int(m):02d}:{s:05.2f}]{ln['text']}")
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--bars", type=int, default=16)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    rng = np.random.default_rng(args.seed)
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)

    intro_beats = 4.0
    notes, lines = build_melody(args.bars, intro_beats)
    total = (intro_beats + args.bars * 4 + 4) * BEAT

    voice, truth_f0 = synth_voice(notes, total, rng)
    voice_wet = simple_reverb(voice, rng)
    backing = synth_backing(total, args.bars, intro_beats, rng)
    mix = backing.copy()
    mix[0] += voice_wet * 0.55
    mix[1] += voice_wet * 0.55
    mix /= np.max(np.abs(mix)) * 1.12

    sf.write(out / "test_song.wav", mix.T, SR, subtype="PCM_16")
    sf.write(out / "test_vocal.wav", voice, SR, subtype="PCM_16")
    sf.write(out / "test_backing.wav", (backing / (np.max(np.abs(backing)) + 1e-9) * 0.9).T, SR, subtype="PCM_16")
    (out / "test_song.lrc").write_text(to_lrc(lines))

    hop = int(SR * 0.01)
    truth = {
        "key": "A minor", "tonic_pc": 9, "mode": "minor", "bpm": BPM,
        "notes": notes, "lines": lines,
        "f0_hop": 0.01,
        "f0": [None if np.isnan(v) else round(float(v), 3) for v in truth_f0[::hop]],
    }
    (out / "test_truth.json").write_text(json.dumps(truth))

    # Simulated takes for scoring tests (voice only, like a mic recording).
    takes = {
        "take_perfect": dict(),
        "take_flat_high": dict(cents_fn=lambda nt: -45.0 if nt["midi"] >= 67 else 0.0),
        "take_late": dict(time_shift=0.15),
        "take_octave_down": dict(transpose=-12.0),
        "take_sloppy": dict(cents_fn=lambda nt: float(rng.normal(0, 40)), vibrato_cents=0.0),
    }
    for name, kw in takes.items():
        v, _ = synth_voice(notes, total, np.random.default_rng(args.seed + 7), **kw)
        v += 0.003 * np.random.default_rng(3).standard_normal(len(v))  # room noise
        sf.write(out / f"{name}.wav", v * 0.5, SR, subtype="PCM_16")
    print(f"wrote {out} ({total:.1f}s, {len(notes)} notes)")


if __name__ == "__main__":
    main()
