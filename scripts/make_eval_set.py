"""Synthetic singing with a known melody, for measuring how well Pitchline traces a song's melody.

Each condition is a short "song" that stresses one thing real recordings do to a pitch tracker:
vibrato and slides, breathy onsets and consonants, reverb and doubled vocals, backing harmonies,
octave leaps and fast runs, low and high (falsetto-like) registers, quiet passages, and a dense mix
with instruments playing in the singer's range. Every song is written as:

  <cond>/vocal.wav    the whole vocal track (lead + any doubles/harmonies + reverb), as a perfect
                      separator would return it
  <cond>/mix.wav      vocal track + accompaniment, 44.1 kHz stereo (what the separator gets)
  <cond>/truth.json   the lead singer's f0 every 10 ms (MIDI, null = not singing; frame k is centred
                      on k * 10 ms) and the notes as written [{s, e, midi}]

Usage:  python scripts/make_eval_set.py OUT_DIR [--seed 1] [--only cond,cond]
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
HOP = 441
CTRL = 220  # control-rate hop for formants and harmonic amplitudes (5 ms)

# Formants (Hz) and bandwidths for a few vowels, two voice types (Peterson & Barney style values).
FORMANTS = {
    "female": {"a": ([850, 1220, 2810, 3800, 4950], [80, 90, 120, 150, 200]),
               "e": ([600, 2060, 2840, 3800, 4950], [70, 100, 120, 150, 200]),
               "i": ([310, 2790, 3310, 3900, 4950], [50, 100, 150, 150, 200]),
               "o": ([590, 920, 2710, 3800, 4950], [70, 80, 120, 150, 200]),
               "u": ([370, 950, 2670, 3800, 4950], [50, 80, 120, 150, 200])},
    "male": {"a": ([730, 1090, 2440, 3400, 4500], [80, 90, 120, 130, 200]),
             "e": ([530, 1840, 2480, 3400, 4500], [60, 100, 120, 130, 200]),
             "i": ([270, 2290, 3010, 3400, 4500], [50, 100, 150, 130, 200]),
             "o": ([570, 840, 2410, 3400, 4500], [70, 80, 120, 130, 200]),
             "u": ([300, 870, 2240, 3400, 4500], [50, 80, 120, 130, 200])},
}
NASAL = ([250, 1000, 2200, 3300, 4500], [60, 200, 200, 200, 250])
MAJOR = [0, 2, 4, 5, 7, 9, 11]

BASE = dict(reg=(57, 69), sex="female", tempo=100, vib=(5.6, 35), legato=0.3, slide=0.08, scoop=0.25,
            fall=0.1, breath=0.05, tilt=1.1, cons=0.35, plosive=0.2, soft=0.1, reverb=0.12, rt60=1.2,
            double=False, harm=False, leaps=0.08, octave=0.0, runs=0.0, quiet=0.0, nasal=0.15,
            lead=0.25, arp=0.35, pad=0.5, var_db=1.0, seconds=48)
CONDITIONS = {
    "plain": {},
    "vibrato_slides": dict(vib=(6.2, 85), legato=0.75, slide=0.7, scoop=0.6, fall=0.35, reg=(55, 70)),
    "breathy_consonants": dict(breath=0.35, cons=1.0, plosive=0.6, soft=0.6, tilt=1.5),
    "reverb_double": dict(reverb=0.38, rt60=2.6, double=True),
    "harmonies": dict(harm=True, double=True, reverb=0.2),
    "leaps_runs": dict(leaps=0.3, octave=0.25, runs=0.45, tempo=118, reg=(55, 72)),
    "low": dict(reg=(40, 55), sex="male", tilt=1.0),
    "high_falsetto": dict(reg=(70, 84), tilt=2.1, breath=0.25, vib=(5.2, 25)),
    "quiet": dict(quiet=0.5, breath=0.12),
    "dense_mix": dict(lead=1.0, arp=0.9, pad=0.8, var_db=-3.0, double=True),
}


def midi_to_hz(m):
    return 440.0 * 2.0 ** ((np.asarray(m, dtype=float) - 69.0) / 12.0)


def smoothstep(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3 - 2 * x)


# ---- melody ------------------------------------------------------------------------------------

def scale_notes(lo, hi, tonic):
    return [m for m in range(lo - 12, hi + 13) if (m - tonic) % 12 in MAJOR]


def write_melody(p, rng, total):
    """Phrases of notes on a major scale inside the register, with rests between phrases."""
    beat = 60.0 / p["tempo"]
    lo, hi = p["reg"]
    tonic = lo + int(rng.integers(0, 5))
    scale = [m for m in scale_notes(lo, hi, tonic) if lo <= m <= hi]
    notes, t = [], 1.5
    while t < total - 3.0:
        k = int(rng.integers(len(scale) // 4, 3 * len(scale) // 4 + 1))
        n_notes = int(rng.integers(4, 10))
        quiet = rng.random() < p["quiet"]
        gain = float(rng.uniform(-26, -16)) if quiet else float(rng.uniform(-4, 0))
        phrase = []
        i = 0
        while i < n_notes and t < total - 2.0:
            if p["runs"] and rng.random() < p["runs"] and i < n_notes - 3:
                # A fast run: 4-7 sixteenths stepping through the scale.
                step = 1 if rng.random() < 0.5 else -1
                for _ in range(int(rng.integers(4, 8))):
                    k = int(np.clip(k + step, 0, len(scale) - 1))
                    phrase.append({"s": t, "dur": beat / 4, "midi": scale[k], "run": True})
                    t += beat / 4
                i += 3
                continue
            if p["octave"] and rng.random() < p["octave"] and phrase:
                midi = phrase[-1]["midi"] + (12 if phrase[-1]["midi"] + 12 <= hi + 2 else -12)
                k = int(np.argmin(np.abs(np.array(scale) - midi)))
            else:
                if rng.random() < p["leaps"]:  # a leap of a third to a sixth
                    step = int(rng.integers(2, 6)) * (1 if rng.random() < 0.5 else -1)
                else:
                    step = int(rng.integers(-2, 3))
                k = int(np.clip(k + step, 0, len(scale) - 1))
                midi = scale[k]
            dur = beat * float(rng.choice([0.5, 0.5, 1, 1, 1, 1.5, 2, 3]))
            phrase.append({"s": t, "dur": dur, "midi": int(midi), "run": False})
            t += dur
            i += 1
        for nt in phrase:
            nt["gain"] = gain + float(rng.uniform(-1.5, 1.5))
        notes.extend(phrase)
        t += beat * float(rng.choice([1, 2, 2, 3, 4]))
    # Articulation: legato notes join the previous one (maybe with a slide); others leave a gap.
    for i, nt in enumerate(notes):
        prev = notes[i - 1] if i else None
        joined = prev is not None and abs(prev["s"] + prev["dur"] - nt["s"]) < 1e-6
        nt["legato"] = bool(joined and (nt["run"] or rng.random() < p["legato"]))
        nt["slide"] = float(rng.uniform(0.06, 0.2)) if nt["legato"] and not nt["run"] and rng.random() < p["slide"] else 0.0
        nt["vowel"] = str(rng.choice(list("aeiou")))
        nt["onset"] = None
        if not nt["legato"]:
            r = rng.random()
            if r < p["plosive"] * p["cons"]:
                nt["onset"] = str(rng.choice(["t", "k", "p"]))
            elif r < p["cons"]:
                nt["onset"] = str(rng.choice(["s", "sh", "f", "h"]))
            elif rng.random() < p["nasal"]:
                nt["onset"] = "m"
        nt["soft"] = bool(not nt["legato"] and rng.random() < p["soft"])
        nt["scoop"] = bool(not nt["legato"] and rng.random() < p["scoop"])
        nxt = notes[i + 1] if i + 1 < len(notes) else None
        nxt_joined = nxt is not None and abs(nt["s"] + nt["dur"] - nxt["s"]) < 1e-6
        nt["fall"] = bool(not nxt_joined and nt["dur"] >= 0.4 and rng.random() < p["fall"])
    for i, nt in enumerate(notes):  # the singer breathes / articulates before non-legato notes
        nxt = notes[i + 1] if i + 1 < len(notes) else None
        gap = 0.0
        if nxt is not None and abs(nt["s"] + nt["dur"] - nxt["s"]) < 1e-6 and not nxt["legato"]:
            gap = min(0.35 * nt["dur"], 0.05 + (0.09 if nxt["onset"] in ("s", "sh", "f", "h", "t", "k", "p") else 0.0))
        nt["e"] = nt["s"] + nt["dur"] - gap
    return notes, tonic


# ---- voice -------------------------------------------------------------------------------------

def tract_gain(f, formants, bws):
    """Cascade formant (vocal tract) magnitude response at frequencies f, unity at DC."""
    g = np.ones_like(f)
    for F, B in zip(formants, bws):
        g *= F * F / np.sqrt((F * F - f * f) ** 2 + (f * B) ** 2)
    return g


def render_voice(notes, total, rng, p, cents=0.0, delay=0.0, vowel=None):
    """Additive voice: harmonics shaped by time-varying formants, breath noise, consonant noise.

    Returns (audio, f0 midi per sample (NaN where silent), envelope shape 0..1 per sample)."""
    n = int(total * SR)
    t = np.arange(n) / SR
    f0 = np.full(n, np.nan)
    shape = np.zeros(n)
    gain = np.zeros(n)
    noise_bus = np.zeros(n)
    nctrl = n // CTRL + 2
    ctrl_form = np.zeros((nctrl, 5))
    ctrl_bw = np.zeros((nctrl, 5))
    have = np.zeros(nctrl, dtype=bool)
    voices = FORMANTS[p["sex"]]
    # Slow pitch wander (about 8 cents, half-second time constant), as real singers drift around a note.
    nd = n // HOP + 2
    drift = signal.lfilter([1.0], [1.0, -0.98], rng.standard_normal(nd)) * 0.08 * math.sqrt(1 - 0.98 ** 2)
    drift = np.interp(np.arange(n), np.arange(nd) * HOP, drift)
    prev_end = None
    for i, nt in enumerate(notes):
        s, e = nt["s"] + delay, nt["e"] + delay
        i0, i1 = int(s * SR), min(n, int(e * SR))
        if i1 - i0 < 10:
            continue
        seg_t = t[i0:i1] - s
        dur = e - s
        m = nt["midi"] + cents / 100.0
        pitch = np.full(i1 - i0, float(m))
        if nt["scoop"]:  # start below the note and rise into it
            depth = rng.uniform(0.5, 1.5)
            pitch -= depth * (1 - smoothstep(seg_t / rng.uniform(0.05, 0.1)))
        if nt["legato"] and prev_end is not None:  # even without a slide, a change takes ~30 ms
            w = smoothstep(seg_t / max(nt["slide"], 0.03))
            pitch = prev_end + (pitch - prev_end) * w
        rate, depth_c = p["vib"]
        if dur > 0.45 and depth_c > 0:
            r = rate * rng.uniform(0.9, 1.1)
            fade = smoothstep((seg_t - rng.uniform(0.18, 0.3)) / 0.25)
            dc = depth_c * rng.uniform(0.7, 1.15) / 100.0
            pitch += fade * dc * np.sin(2 * np.pi * r * seg_t + rng.uniform(0, 6.28))
        if nt["fall"]:  # fall off the end of the note
            fl = rng.uniform(0.08, 0.15)
            pitch -= rng.uniform(1.0, 3.0) * smoothstep((seg_t - (dur - fl)) / fl)
        pitch += drift[i0:i1]
        f0[i0:i1] = pitch
        prev_end = float(pitch[-1])
        # Amplitude: a soft (breathy) or normal attack unless joined to the previous note.
        att = 0.0 if nt["legato"] else (rng.uniform(0.07, 0.12) if nt["soft"] else rng.uniform(0.015, 0.03))
        nxt = notes[i + 1] if i + 1 < len(notes) else None
        joined = nxt is not None and nxt["legato"]
        rel = 0.0 if joined else min(0.08, 0.3 * dur)
        env = np.ones(i1 - i0)
        if att > 0:
            env *= smoothstep(seg_t / att)
        if rel > 0:
            env *= smoothstep((dur - seg_t) / rel)
        if nt["legato"]:
            env *= 1 - 0.25 * np.exp(-seg_t / 0.03)  # small dip at a legato change
        if nt["fall"]:
            env *= np.clip(1 - 0.6 * smoothstep((seg_t - (dur - 0.15)) / 0.15), 0, 1)
        shape[i0:i1] = np.maximum(shape[i0:i1], env)
        gain[i0:i1] = 10 ** (nt["gain"] / 20)
        # Formants for this note (vowel), with a nasal start for "m" onsets.
        c0, c1 = i0 // CTRL, min(nctrl, i1 // CTRL + 1)
        fv, bv = voices[vowel or nt["vowel"]]
        ctrl_form[c0:c1] = fv
        ctrl_bw[c0:c1] = bv
        have[c0:c1] = True
        if nt["onset"] == "m":
            cn = min(c1, c0 + int(0.06 * SR / CTRL))
            ctrl_form[c0:cn], ctrl_bw[c0:cn] = NASAL
            gain[i0:min(i1, i0 + int(0.06 * SR))] *= 0.35
        # Unvoiced onsets: consonant noise in the gap before the note.
        if nt["onset"] in ("s", "sh", "f", "h", "t", "k", "p"):
            noise_bus += consonant(nt["onset"], s, nt["gain"], n, rng, voices[nt["vowel"]])
    # Smooth formant movement between notes (~40 ms) and fill silent stretches.
    if have.any():
        idx = np.arange(nctrl)
        for j in range(5):
            ctrl_form[:, j] = np.interp(idx, idx[have], ctrl_form[have, j])
            ctrl_bw[:, j] = np.interp(idx, idx[have], ctrl_bw[have, j])
        k = int(0.04 * SR / CTRL) | 1
        ker = np.ones(k) / k
        for j in range(5):
            ctrl_form[:, j] = np.convolve(np.pad(ctrl_form[:, j], k // 2, mode="edge"), ker, mode="valid")
            ctrl_bw[:, j] = np.convolve(np.pad(ctrl_bw[:, j], k // 2, mode="edge"), ker, mode="valid")
    voiced = ~np.isnan(f0)
    idx = np.arange(n)
    f0_fill = np.interp(idx, idx[voiced], f0[voiced]) if voiced.any() else np.full(n, 60.0)
    hz = midi_to_hz(f0_fill) * (1 + 0.0015 * signal.lfilter([1], [1, -0.95], rng.standard_normal(n)) / 4)  # jitter
    phase = 2 * np.pi * np.cumsum(hz) / SR
    amp = shape * gain * (1 + 0.04 * signal.lfilter([1], [1, -0.99], rng.standard_normal(n)) / 7)  # shimmer
    # Harmonic amplitudes at control rate, then interpolated.
    tc = np.arange(nctrl) * CTRL
    hz_c = np.interp(tc, idx, hz)
    out = np.zeros(n)
    tilt = p["tilt"]
    for k in range(1, 60):
        fk = k * hz_c
        if np.all(fk > 10000):
            break
        a = tract_gain(fk, ctrl_form.T, ctrl_bw.T) * k ** (-tilt)
        a[fk > 10000] = 0.0
        out += np.interp(idx, tc, a) * np.sin(k * phase)
    voice = out * amp
    voice /= np.percentile(np.abs(voice[amp > 0.3 * amp.max()]), 99.5) + 1e-9 if (amp > 0).any() else 1.0
    # Breath noise rides on the voicing (louder in breathy/falsetto conditions).
    bn = signal.sosfilt(signal.butter(2, [500, 7000], "band", fs=SR, output="sos"), rng.standard_normal(n))
    bn /= np.std(bn) + 1e-9
    voice += p["breath"] * 0.35 * bn * amp * (0.6 + 0.4 * np.abs(np.sin(phase / 2)))
    voice += noise_bus
    return voice, np.where(shape > 0, f0, np.nan), shape, gain


def consonant(kind, at, gain_db, n, rng, vowel_formants):
    """A consonant's noise just before `at` (the vowel onset)."""
    g = 10 ** (gain_db / 20)
    out = np.zeros(n)

    def place(sig, start):
        a = int(start * SR)
        b = min(n, a + len(sig))
        if a < 0 or a >= n:
            return
        out[a:b] += sig[: b - a]

    if kind in ("s", "sh", "f"):
        dur = rng.uniform(0.07, 0.13)
        band = {"s": [4000, 9500], "sh": [1800, 5500], "f": [1000, 9000]}[kind]
        lvl = {"s": 0.35, "sh": 0.35, "f": 0.12}[kind]
        x = signal.sosfilt(signal.butter(3, band, "band", fs=SR, output="sos"), rng.standard_normal(int(dur * SR)))
        tt = np.arange(len(x)) / SR
        x *= smoothstep(tt / 0.02) * smoothstep((dur - tt) / 0.015) * lvl / (np.std(x) + 1e-9)
        place(x * g, at - dur - 0.005)
    elif kind == "h":  # breathy onset: aspiration shaped by the coming vowel
        dur = rng.uniform(0.06, 0.12)
        x = rng.standard_normal(int(dur * SR))
        y = np.zeros_like(x)
        for F, B in zip(*vowel_formants):
            b, a = signal.iirpeak(F, F / B, fs=SR)
            y += signal.lfilter(b, a, x)
        tt = np.arange(len(y)) / SR
        y *= smoothstep(tt / 0.03) * 0.25 / (np.std(y) + 1e-9)
        place(y * g, at - dur + 0.01)
    else:  # plosive: closure (silence), burst, short aspiration
        band = {"t": [3000, 9000], "k": [1200, 4000], "p": [300, 2500]}[kind]
        bl = rng.uniform(0.006, 0.012)
        x = signal.sosfilt(signal.butter(2, band, "band", fs=SR, output="sos"), rng.standard_normal(int(bl * SR)))
        x *= np.exp(-np.arange(len(x)) / (0.003 * SR)) * 0.9 / (np.max(np.abs(x)) + 1e-9)
        asp = rng.uniform(0.02, 0.045)
        y = signal.sosfilt(signal.butter(2, [800, 6000], "band", fs=SR, output="sos"), rng.standard_normal(int(asp * SR)))
        y *= np.linspace(1, 0.3, len(y)) * 0.15 / (np.std(y) + 1e-9)
        place(x * g, at - bl - asp)
        place(y * g, at - asp)
    return out


def reverb(x, rng, rt60, wet):
    """Stereo reverb: decaying noise with a few early reflections, darker as it decays."""
    n_ir = int(rt60 * SR)
    tt = np.arange(n_ir) / SR
    out = []
    for ch in range(2):
        ir = rng.standard_normal(n_ir) * np.exp(-6.9 * tt / rt60)
        lo = signal.sosfilt(signal.butter(1, 2500, fs=SR, output="sos"), ir)
        ir = lo + (ir - lo) * np.exp(-6.9 * tt / (0.35 * rt60))
        ir[: int(0.012 * SR)] = 0
        for d, g in ((0.017, 0.5), (0.029, 0.35), (0.041, 0.3)):
            ir[int((d + 0.004 * ch) * SR)] += g
        ir /= np.sqrt(np.sum(ir ** 2))
        out.append(signal.fftconvolve(x, ir)[: len(x)])
    wetsig = np.stack(out)
    return (1 - wet) * np.stack([x, x]) + wet * wetsig * 1.4


# ---- accompaniment -------------------------------------------------------------------------------

def karplus(freq, dur, rng, decay=0.996):
    """Plucked string (Karplus-Strong): a noise burst through a damped comb filter."""
    n = int(dur * SR)
    period = max(2, int(SR / freq))
    x = np.zeros(n)
    x[:period] = rng.uniform(-1, 1, min(period, n))
    a = np.zeros(period + 2)
    a[0], a[period], a[period + 1] = 1.0, -decay * 0.5, -decay * 0.5
    return signal.lfilter([1.0], a, x)


def accompaniment(notes, tonic, total, rng, p):
    n = int(total * SR)
    mix = np.zeros((2, n))
    beat = 60.0 / p["tempo"]
    bar = 4 * beat

    def add(sig, start, gain, pan=0.0):
        a = int(start * SR)
        if a >= n:
            return
        b = min(n, a + len(sig))
        mix[0, a:b] += sig[: b - a] * gain * math.cos((pan + 1) * math.pi / 4)
        mix[1, a:b] += sig[: b - a] * gain * math.sin((pan + 1) * math.pi / 4)

    degrees = [0, 5, 3, 4]  # I vi IV V
    lo = p["reg"][0]
    lp = signal.butter(2, 2200, fs=SR, output="sos")
    n_bars = int(total / bar) + 1
    voiced = np.zeros(int(total / 0.01) + 2, dtype=bool)  # where the singer sings (for call-and-response)
    for nt in notes:
        voiced[int(nt["s"] / 0.01):int(nt["e"] / 0.01)] = True
    for b in range(n_bars):
        start = b * bar
        deg = degrees[b % 4]
        root = tonic + MAJOR[deg]
        chord = [root + MAJOR[(deg + k) % 7] - MAJOR[deg] + (12 if (deg + k) >= 7 else 0) for k in (0, 2, 4)]
        # keep the chord in the vocal register (the hard case for separation)
        chord = [c + 12 * round((max(lo, 55) + 6 - c) / 12) for c in chord]
        tt = np.arange(int(bar * SR)) / SR
        env = smoothstep(tt / 0.1) * smoothstep((bar - tt) / 0.2)
        pad = np.zeros_like(tt)
        for c in chord:
            for det in (-0.08, 0.08):
                pad += signal.sawtooth(2 * np.pi * midi_to_hz(c + det) * tt + rng.uniform(0, 6.28))
        add(signal.sosfilt(lp, pad) * env, start, 0.035 * p["pad"], -0.4)
        add(signal.sosfilt(lp, pad) * env, start, 0.035 * p["pad"], 0.4)
        bass_m = root - 12 * ((root - 36) // 12)
        for q in range(4):  # bass
            bt = np.arange(int(beat * SR)) / SR
            f = midi_to_hz(bass_m)
            bs = (np.sin(2 * np.pi * f * bt) + 0.35 * signal.sawtooth(2 * np.pi * f * bt)) * np.exp(-bt / 0.4)
            add(bs * smoothstep(bt / 0.005), start + q * beat, 0.25)
        for q in range(4):  # drums
            bt = np.arange(int(0.25 * SR)) / SR
            if q in (0, 2):
                fk = 50 + 90 * np.exp(-bt / 0.03)
                add(np.sin(2 * np.pi * np.cumsum(fk) / SR) * np.exp(-bt / 0.12), start + q * beat, 0.5)
            else:
                sn = signal.sosfilt(signal.butter(2, [900, 6000], "band", fs=SR, output="sos"), rng.standard_normal(len(bt)))
                sn = sn * np.exp(-bt / 0.07) + 0.4 * np.sin(2 * np.pi * 190 * bt) * np.exp(-bt / 0.05)
                add(sn, start + q * beat, 0.2)
            for h in range(2):
                ht = np.arange(int(0.05 * SR)) / SR
                hat = signal.sosfilt(signal.butter(2, 7000, "high", fs=SR, output="sos"), rng.standard_normal(len(ht)))
                add(hat * np.exp(-ht / 0.015), start + (q + h / 2) * beat, 0.06, 0.5)
        if p["arp"] > 0:  # plucked arpeggio in the singer's range, eighth notes
            arp = sorted(chord) + [sorted(chord)[0] + 12]
            for q in range(8):
                m = arp[[0, 1, 2, 3, 2, 1, 2, 3][q]]
                pl = karplus(midi_to_hz(m), beat * 0.9, rng)
                add(pl * 0.5, start + q * beat / 2, 0.12 * p["arp"], 0.3)
    if p["lead"] > 0:
        # A vocal-like synth lead (saw + vibrato) answering the singer in their range, mostly in
        # the gaps: the kind of instrument that bleeds into a separated vocal track.
        scale = [m for m in scale_notes(*p["reg"], tonic) if p["reg"][0] <= m <= p["reg"][1] + 5]
        t = 0.5
        k = len(scale) // 2
        while t < total - 1:
            dur = beat * float(rng.choice([0.5, 1, 1, 2]))
            fr = voiced[int(t / 0.01):int((t + dur) / 0.01)]
            if fr.size and (fr.mean() < 0.3 or rng.random() < 0.25):
                k = int(np.clip(k + rng.integers(-2, 3), 0, len(scale) - 1))
                tt = np.arange(int(dur * SR)) / SR
                f = midi_to_hz(scale[k] + 0.3 * np.sin(2 * np.pi * 5.5 * tt) * smoothstep((tt - 0.2) / 0.2))
                ph = 2 * np.pi * np.cumsum(f) / SR
                x = signal.sawtooth(ph) + 0.5 * signal.square(ph * 1.003)
                x = signal.sosfilt(signal.butter(2, 3000, fs=SR, output="sos"), x)
                add(x * smoothstep(tt / 0.04) * smoothstep((dur - tt) / 0.06), t, 0.09 * p["lead"], -0.2)
            t += dur
    return mix


# ---- one condition -------------------------------------------------------------------------------

def make(cond: str, out: Path, seed: int):
    p = {**BASE, **CONDITIONS[cond]}
    rng = np.random.default_rng(seed * 1000 + list(CONDITIONS).index(cond))
    total = float(p["seconds"])
    notes, tonic = write_melody(p, rng, total)
    lead, f0, shape, gain = render_voice(notes, total, rng, p)
    vox = np.stack([lead, lead])
    if p["double"]:  # the singer doubled their own line: a second take, a little off in time and pitch
        dbl, *_ = render_voice(notes, total, np.random.default_rng(rng.integers(1 << 30)), p,
                               cents=float(rng.uniform(5, 12) * rng.choice([-1, 1])), delay=float(rng.uniform(0.012, 0.03)))
        vox[0] += 0.55 * dbl
        vox[1] += 0.45 * dbl
    if p["harm"]:  # backing harmony a third (or sixth) away on about half the phrases, as "ooh"s
        scale = scale_notes(p["reg"][0] - 12, p["reg"][1] + 12, tonic)
        harm = []
        for nt in notes:
            if int(nt["s"] / 4) % 2 == 0:
                continue
            k = scale.index(nt["midi"]) if nt["midi"] in scale else None
            if k is None:
                continue
            h = dict(nt)
            h["midi"] = scale[k + (2 if (k % 3) else -2)] if 0 <= k - 2 and k + 2 < len(scale) else nt["midi"] + 4
            h["onset"] = None
            harm.append(h)
        if harm:
            hv, *_ = render_voice(harm, total, np.random.default_rng(rng.integers(1 << 30)), p, vowel="u",
                                  delay=0.01)
            vox[0] += 0.42 * hv
            vox[1] += 0.5 * hv
    if p["reverb"] > 0:
        vox = reverb(vox.mean(axis=0), rng, p["rt60"], p["reverb"])
    acc = accompaniment(notes, tonic, total, rng, p)
    # Vocal-to-accompaniment ratio, measured on the loud parts.
    loud = shape > 0.5
    v_rms = np.sqrt(np.mean(vox[:, loud] ** 2)) if loud.any() else 1.0
    a_rms = np.sqrt(np.mean(acc[:, loud] ** 2)) + 1e-9
    acc *= v_rms / a_rms * 10 ** (-p["var_db"] / 20)
    mix = vox + acc
    peak = np.max(np.abs(mix)) / 0.89
    mix, vox = mix / peak, vox / peak
    d = out / cond
    d.mkdir(parents=True, exist_ok=True)
    sf.write(d / "mix.wav", mix.T, SR, subtype="PCM_16")
    sf.write(d / "vocal.wav", vox.T, SR, subtype="PCM_16")
    sf.write(d / "accomp.wav", (acc / peak).T, SR, subtype="PCM_16")
    n_frames = 1 + int(total * SR) // HOP
    fr = np.arange(n_frames) * HOP
    fr = fr[fr < len(f0)]
    # Singing where the voice is clearly sounding (attack/release tails below 20% are left out).
    f0_fr = np.where(shape[fr] >= 0.2, f0[fr], np.nan)
    truth = {
        "cond": cond, "seed": seed, "tonic": tonic, "params": {k: v for k, v in p.items()},
        "hop": 0.01,
        "f0": [None if np.isnan(v) else round(float(v), 3) for v in f0_fr],
        "notes": [{"s": round(nt["s"], 3), "e": round(nt["e"], 3), "midi": int(nt["midi"]),
                   "run": nt["run"], "slide": nt["slide"] > 0, "gain": round(nt["gain"], 1)} for nt in notes],
    }
    (d / "truth.json").write_text(json.dumps(truth))
    return len(notes), total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--only", default="")
    args = ap.parse_args()
    conds = [c for c in args.only.split(",") if c] or list(CONDITIONS)
    for c in conds:
        k, total = make(c, args.out, args.seed)
        print(f"{c:20s} {k:4d} notes  {total:.0f}s")


if __name__ == "__main__":
    main()
