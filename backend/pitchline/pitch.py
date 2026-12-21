"""Reference melody extraction from an isolated vocal stem.

Two trackers read the singing's pitch: RMVPE (rmvpe.py: a model trained to read the singing voice's
pitch inside full mixes) and CREPE "full". Both give a salience map on the same 360-bin, 20-cent grid
every 10 ms. RMVPE decides where someone is singing; the pitch is the peak of the two maps averaged
(30% RMVPE, 70% CREPE). The contour is then cleaned: voicing from RMVPE's confidence plus a loudness
gate, octave-jump repair, a short median filter and short-blip removal.

Why: on synthetic songs with a known melody (scripts/make_eval_set.py: 10 conditions x 2 seeds,
traced after the real RoFormer separation), RMVPE's voicing cut frames wrongly traced as sung from 32%
to 18% of the silent frames and raised the note F-measure from 58% to 66% against CREPE tiny, but on
stacked harmonies RMVPE alone sometimes follows the backing line (80% raw pitch accuracy vs 92% for
CREPE full). The averaged map keeps RMVPE's voicing and gets 87% there, and 90.8% overall (RMVPE 90.1%).
If one tracker can't run, the other is used alone.

Octave repairs (here and in notes.fix_harmonic_errors) leave a stretch of 80 ms or more where it is
when it lies inside the song's usual range and the salience map shows nothing at the other octave:
less than SUPPORT_MIN of the salience at the traced pitch (keep_leap). A tracker that locked onto a harmonic still
shows the true pitch in its map; a real leap shows nothing an octave away. Unchecked, the repairs
folded true leaps: on the synthetic set's leaps and runs they caused 8-12% octave errors. Stretches
outside the usual range are still folded as before: in the user's takes on real songs, the unsupported
stretches an octave below the range were sub-octave errors (the user sang them in the octave of the
notes around them).
"""

from __future__ import annotations

import logging
from typing import Callable

import numpy as np

from .audio_io import frame_rms_db, resample
from .errors import Cancelled

log = logging.getLogger(__name__)

HOP_S = 0.01
CREPE_SR = 16000
# Bump when the traced melody changes enough that saved songs should be re-traced (refresh_melody in
# pipeline.py does that from the saved vocal track, without separating again).
# 4: octave repairs need salience support (real leaps kept); note bars start where the pitch changes
# and split at syllable dips. 3: RMVPE voicing + RMVPE/CREPE-full averaged pitch (harmonies); 2: RMVPE
MELODY_VERSION = 5
# Voicing threshold per tracker: RMVPE's peak salience / CREPE's periodicity (tuned on the eval set).
VOICING = {"rmvpe+crepe": 0.3, "rmvpe": 0.3, "crepe-full": 0.35, "crepe-tiny": 0.35}
RMVPE_WEIGHT = 0.3  # share of RMVPE in the averaged salience map (the rest is CREPE full)
SUPPORT_MIN = 0.1  # an octave repair needs this share of the traced pitch's salience at its target
# Continuity (follow): the pitch line is the best path through the salience map, not each frame's peak.
JUMP_FREE = 3     # bins (20 cents) the line may move per 10 ms at no cost: vibrato, slides
JUMP_SLOPE = 0.25  # cost per further bin, in log-salience units
JUMP_CAP = 4.0    # the most any jump costs: a real note change pays it once, a hop to a harmony and back twice
SAL_FLOOR = 0.02  # added to the salience before the log, so near-silent frames don't steer the path
SPIKE_ST, SPIKE_MAX_S = 4.0, 0.2  # bridge_spikes: excursions this far (semitones) and this short (s)
UNSURE_SAL = 0.5  # notes.mark_unsure: a note whose traced pitch has less salience than this is drawn as unsure
FMIN, FMAX = 55.0, 1400.0


def hz_to_midi(hz):
    hz = np.asarray(hz, dtype=np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        return 69.0 + 12.0 * np.log2(hz / 440.0)


def midi_to_hz(m):
    return 440.0 * 2.0 ** ((np.asarray(m, dtype=np.float64) - 69.0) / 12.0)


def runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """Start/end (exclusive) index pairs of consecutive True runs."""
    m = np.concatenate([[False], np.asarray(mask, dtype=bool), [False]])
    d = np.diff(m.astype(np.int8))
    starts = np.flatnonzero(d == 1)
    ends = np.flatnonzero(d == -1)
    return list(zip(starts.tolist(), ends.tolist()))


def crepe_salience(x16: np.ndarray, device: str = "cpu", model: str = "full",
                   progress: Callable[[float], None] | None = None) -> np.ndarray:
    """(T, 360) CREPE activations (0..1) for 16 kHz mono audio, frame k centred on k * 10 ms."""
    import torch
    import torchcrepe

    audio = torch.from_numpy(np.ascontiguousarray(x16, dtype=np.float32))[None]
    hop = int(CREPE_SR * HOP_S)
    total = 1 + audio.shape[1] // hop
    probs = []
    done = 0
    with torch.no_grad():
        for frames in torchcrepe.preprocess(audio, CREPE_SR, hop, 2048, device, pad=True):
            probs.append(torchcrepe.infer(frames, model, device, embed=False).float().cpu())
            done += frames.shape[0]
            if progress:
                progress(min(1.0, done / total))
    return torch.cat(probs, dim=0).numpy()


def crepe_pitch(x16: np.ndarray, device: str = "cpu", model: str = "full",
                progress: Callable[[float], None] | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Run CREPE on 16 kHz mono audio. Returns (hz, periodicity) per 10 ms frame (Viterbi decoding)."""
    import torch
    import torchcrepe

    sal = crepe_salience(x16, device, model, progress)
    probabilities = torch.from_numpy(sal).T[None].contiguous()  # (1, 360, T)
    with torch.no_grad():
        hz, periodicity = torchcrepe.postprocess(probabilities, fmin=FMIN, fmax=FMAX,
                                                 decoder=torchcrepe.decode.viterbi,
                                                 return_periodicity=True)
    return hz[0].numpy().astype(np.float64), periodicity[0].numpy().astype(np.float64)


def _median_filter_runs(midi: np.ndarray, k: int = 5) -> np.ndarray:
    from scipy.ndimage import median_filter

    out = midi.copy()
    for s, e in runs(~np.isnan(midi)):
        if e - s >= k:
            out[s:e] = median_filter(midi[s:e], size=k, mode="nearest")
    return out


def octave_support(sal: np.ndarray | None, midi: np.ndarray, step: float) -> np.ndarray:
    """Per frame: the salience within a semitone of midi + step, as a share of the salience at midi
    (0 where unvoiced). All ones when there is no salience map (no check)."""
    if sal is None:
        return np.ones(len(midi))
    from . import rmvpe

    n = min(len(midi), len(sal))
    out = np.zeros(len(midi))
    ok = ~np.isnan(midi[:n])
    if not ok.any():
        return out
    idx = np.flatnonzero(ok)
    m = midi[:n][ok]

    def to_bin(v):
        return np.round((1200.0 * np.log2(midi_to_hz(v) / 10.0) - rmvpe.CENTS0) / 20.0).astype(int)

    b0 = np.clip(to_bin(m), 0, sal.shape[1] - 1)
    bt = to_bin(m + step)
    best = np.zeros(len(idx))
    for d in range(-5, 6):  # +-1 semitone on the 20-cent grid
        b = bt + d
        inside = (b >= 0) & (b < sal.shape[1])
        best = np.maximum(best, np.where(inside, sal[idx, np.clip(b, 0, sal.shape[1] - 1)], 0.0))
    out[idx] = best / np.maximum(sal[idx, b0].astype(np.float64), 1e-3)
    return out


def salience_at(sal: np.ndarray | None, midi: np.ndarray) -> np.ndarray | None:
    """Per frame: the salience map's value at the traced pitch (best within +-40 cents), 0 where
    unvoiced. None without a map."""
    if sal is None:
        return None
    from . import rmvpe

    n = min(len(midi), len(sal))
    out = np.zeros(len(midi), dtype=np.float32)
    idx = np.flatnonzero(~np.isnan(midi[:n]))
    if not len(idx):
        return out
    b = np.round((1200.0 * np.log2(midi_to_hz(midi[idx]) / 10.0) - rmvpe.CENTS0) / 20.0).astype(int)
    best = np.zeros(len(idx), dtype=np.float32)
    for d in range(-2, 3):
        best = np.maximum(best, sal[idx, np.clip(b + d, 0, sal.shape[1] - 1)].astype(np.float32))
    out[idx] = best
    return out


def usual_range(midi: np.ndarray) -> tuple[float, float]:
    """The song's usual sung range (MIDI): 10th to 90th percentile of the voiced frames, +-3 semitones."""
    v = midi[~np.isnan(midi)]
    if v.size < 100:
        return (np.inf, -np.inf)  # too little singing to tell: no stretch counts as inside
    lo, hi = np.percentile(v, [10, 90])
    return float(lo) - 3.0, float(hi) + 3.0


def keep_leap(sal: np.ndarray | None, midi: np.ndarray, step: float, span: tuple[float, float]) -> bool:
    """True when a stretch should stay where it is rather than move by `step` semitones: an octave
    (or, for whole notes, octave + fifth or two octaves) move, at least 80 ms long, the salience map
    shows nothing at the new pitch and the stretch lies inside the song's usual range. Shorter blips
    are tracker errors rather than melody.

    The larger steps come from notes.fix_harmonic_errors. Unchecked, its one-sided rule moved a whole
    confidently traced phrase ending (salience 0.9, nothing 19 semitones down) onto a stray low note
    before it; the user sang it where it was traced."""
    if sal is None or np.count_nonzero(~np.isnan(midi)) < 8 or min(abs(abs(step) - k) for k in (12.0, 19.0, 24.0)) > 0.5:
        return False
    if not span[0] <= float(np.nanmedian(midi)) <= span[1]:
        return False
    return float(np.median(octave_support(sal, midi, step))) < SUPPORT_MIN


def repair_octaves(midi: np.ndarray, sal: np.ndarray | None = None) -> np.ndarray:
    """Fold short excursions that sit ~an octave away from the local median, unless the salience map
    (if given) says they are real (keep_leap)."""
    from scipy.ndimage import median_filter

    out = midi.copy()
    span = usual_range(midi)
    for s, e in runs(~np.isnan(midi)):
        seg = out[s:e]
        if len(seg) < 8:
            continue
        ref = median_filter(seg, size=min(41, len(seg) | 1), mode="nearest")
        diff = seg - ref
        k = np.round(diff / 12.0)
        bad = (k != 0) & (np.abs(diff - 12.0 * k) < 1.5)
        if sal is not None and bad.any():
            for a, b in runs(bad):
                if keep_leap(sal[s + a:s + b], seg[a:b], -12.0 * float(np.median(k[a:b])), span):
                    bad[a:b] = False
        seg[bad] -= 12.0 * k[bad]
        out[s:e] = seg
    return out


def clean_contour(hz: np.ndarray, periodicity: np.ndarray, rms_db: np.ndarray,
                  min_periodicity: float = 0.35, rel_gate_db: float = 32.0,
                  min_run: int = 6, max_gap: int = 3, sal: np.ndarray | None = None):
    """Voicing decision + cleanup. Returns (midi with NaN for unvoiced, voicing confidence)."""
    n = min(len(hz), len(periodicity), len(rms_db))
    hz, periodicity, rms_db = hz[:n], periodicity[:n], rms_db[:n]
    loud = rms_db[np.isfinite(rms_db)]
    ref_level = np.percentile(loud, 97) if loud.size else -20.0
    gate = max(ref_level - rel_gate_db, -62.0)
    level_ok = rms_db > gate
    voiced = (periodicity >= min_periodicity) & level_ok & (hz > 50)
    # Close tiny gaps inside voiced regions.
    for s, e in runs(~voiced):
        if 0 < s and e < n and e - s <= max_gap:
            voiced[s:e] = True
    midi = np.where(voiced, hz_to_midi(np.maximum(hz, 1.0)), np.nan)
    midi = repair_octaves(midi, sal)
    midi = _median_filter_runs(midi, 5)
    midi = bridge_spikes(midi)
    # Drop blips shorter than min_run frames.
    for s, e in runs(~np.isnan(midi)):
        if e - s < min_run:
            midi[s:e] = np.nan
    # Confidence combines periodicity and how far above the gate we are.
    level_conf = np.clip((rms_db - gate) / 12.0, 0.0, 1.0)
    conf = np.where(np.isnan(midi), 0.0, np.clip(periodicity, 0, 1) * (0.5 + 0.5 * level_conf))
    return midi, conf, float(gate)


def _bin_range() -> tuple[int, int]:
    from . import rmvpe

    cents = 1200.0 * np.log2(np.array([FMIN, FMAX]) / 10.0)
    return (max(0, int(np.floor((cents[0] - rmvpe.CENTS0) / 20.0))),
            int(np.ceil((cents[1] - rmvpe.CENTS0) / 20.0)))


def _peak(sal: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Sub-bin pitch (Hz) and peak value of a salience map, searched within FMIN..FMAX."""
    from . import rmvpe

    lo, hi = _bin_range()
    sal = sal.copy()
    sal[:, :lo] = 0.0
    sal[:, hi:] = 0.0
    peak = np.argmax(sal, axis=1)
    return rmvpe.bins_to_hz(rmvpe.local_average(sal, peak)), sal[np.arange(len(sal)), peak].astype(np.float64)


def continuity_path(sal: np.ndarray, free: int = JUMP_FREE, slope: float = JUMP_SLOPE,
                    cap: float = JUMP_CAP, floor: float = SAL_FLOOR) -> np.ndarray:
    """Best path (one bin per frame) through a (T, bins) salience map: the sum of each frame's
    log(salience + floor) minus a cost per move of min(slope * (bins moved - free), cap).

    Why: the frame-by-frame peak hops for 30-100 ms onto a harmony, a backing vocal or a consonant
    whenever that is momentarily louder (17 songs: 306 such excursions of > 4 semitones that come
    back within 300 ms, median 40 ms; in the user's takes they kept singing the line around the
    excursion 203 times and sang the excursion 73 times). A hop away and back pays the cap twice,
    so it only happens when the other pitch clearly wins for long enough; a real note change pays
    it once and lands within a frame or two."""
    T, B = sal.shape
    if T == 0:
        return np.zeros(0, dtype=np.int64)
    logp = np.log(sal.astype(np.float32) + np.float32(floor))
    ramp = np.arange(B, dtype=np.float32) * np.float32(slope)
    acc = np.empty((T, B), dtype=np.float32)
    d = logp[0] - logp[0].max()
    acc[0] = d
    for t in range(1, T):
        e = d.copy()  # free moves: the best score within +-free bins
        for k in range(1, free + 1):
            np.maximum(e[k:], d[:-k], out=e[k:])
            np.maximum(e[:-k], d[k:], out=e[:-k])
        # linear cost beyond that (two running maxima), capped
        g = np.maximum(np.maximum.accumulate(e + ramp) - ramp, np.maximum.accumulate((e - ramp)[::-1])[::-1] + ramp)
        np.maximum(g, -cap, out=g)  # d.max() is 0
        d = g + logp[t]
        d -= d.max()
        acc[t] = d
    bins = np.arange(B)
    path = np.empty(T, dtype=np.int64)
    path[-1] = int(np.argmax(acc[-1]))
    for t in range(T - 2, -1, -1):
        cost = np.minimum(slope * np.maximum(np.abs(bins - path[t + 1]) - free, 0), cap)
        path[t] = int(np.argmax(acc[t] - cost))
    return path


def follow(sal: np.ndarray) -> np.ndarray:
    """Sub-bin pitch (Hz) along continuity_path, searched within FMIN..FMAX."""
    from . import rmvpe

    lo, hi = _bin_range()
    path = continuity_path(sal[:, lo:hi]) + lo
    return rmvpe.bins_to_hz(rmvpe.local_average(sal, path))


def bridge_spikes(midi: np.ndarray, depth: float = SPIKE_ST, max_s: float = SPIKE_MAX_S) -> np.ndarray:
    """Replace short excursions inside a voiced run (more than `depth` semitones from the pitch on
    both sides, back within `max_s`) with a line between the pitches either side. They are what is
    left after continuity: a consonant, a crack or another voice with no trace of the line under it
    (the user sang through them, at the pitch around them). Octave blips are repair_octaves' job."""
    out = midi.copy()
    k = max(1, int(round(max_s / HOP_S)))
    for s, e in runs(~np.isnan(midi)):
        if e - s < 3:
            continue
        seg = out[s:e]
        i = 1
        while i < len(seg) - 1:
            j = i
            while j < len(seg) and abs(seg[j] - seg[i - 1]) > depth:
                j += 1
            if j > i and j < len(seg) and j - i <= k and abs(seg[j] - seg[i - 1]) <= depth:
                seg[i:j] = np.interp(np.arange(i, j), [i - 1, j], [seg[i - 1], seg[j]])
            i = max(j, i + 1)
        out[s:e] = seg
    return out


def rmvpe_salience(x16: np.ndarray, device: str = "cpu",
                   progress: Callable[[float], None] | None = None) -> np.ndarray:
    """RMVPE's (T, 360) salience for 16 kHz mono audio. Fetches the weights (181 MB,
    fingerprint-checked) the first time; retries on CPU if the GPU path fails."""
    from . import rmvpe

    if not rmvpe.is_downloaded():
        rmvpe.download()
    try:
        return rmvpe.salience(x16, CREPE_SR, device, progress)
    except Cancelled:
        raise
    except Exception:  # noqa: BLE001 - a GPU path can fail; CPU always works
        if device == "cpu":
            raise
        log.warning("RMVPE on %s failed; retrying on CPU", device, exc_info=True)
        return rmvpe.salience(x16, CREPE_SR, "cpu", progress)


def rmvpe_pitch(x16: np.ndarray, device: str = "cpu",
                progress: Callable[[float], None] | None = None) -> tuple[np.ndarray, np.ndarray]:
    """RMVPE alone on 16 kHz mono audio: (hz, peak salience) per 10 ms frame."""
    return _peak(rmvpe_salience(x16, device, progress))


def _crepe_salience_any(x16, device, progress):
    try:
        return crepe_salience(x16, device, "full", progress)
    except Cancelled:
        raise
    except Exception:  # noqa: BLE001 - fall back to CPU if the GPU path breaks
        if device == "cpu":
            raise
        return crepe_salience(x16, "cpu", "full", progress)


def track(x16: np.ndarray, device: str = "cpu", progress: Callable[[float], None] | None = None,
          tracker: str = "auto") -> tuple[np.ndarray, np.ndarray, str]:
    """Pitch + voicing confidence per 10 ms from the best trackers available.

    tracker: "auto" (RMVPE + CREPE full averaged; either alone if the other can't run), "rmvpe",
    "crepe-full" or "crepe-tiny". Returns (hz, confidence, tracker used)."""
    hz, conf, used, _ = _track(x16, device, progress, tracker)
    return hz, conf, used


def _track(x16, device, progress, tracker):
    """track() plus the salience map the pitch was read from (None for CREPE's own decoder)."""
    part = (lambda a, b: (lambda f: progress(a + (b - a) * f))) if progress else (lambda a, b: None)
    if tracker in ("auto", "rmvpe"):
        try:
            sal_r = rmvpe_salience(x16, device, part(0.0, 0.1 if tracker == "auto" else 1.0))
        except Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - no weights (offline) or a broken file: use CREPE
            if tracker == "rmvpe":
                raise
            log.warning("RMVPE unavailable (%s); tracing the melody with CREPE", exc)
            sal_r = None
        if sal_r is not None:
            hz_r, conf_r = _peak(sal_r)
            if tracker == "rmvpe":
                return follow(sal_r), conf_r, "rmvpe", sal_r
            try:
                sal_c = _crepe_salience_any(x16, device, part(0.1, 1.0))
            except Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("CREPE failed (%s); using RMVPE alone", exc)
                return hz_r, conf_r, "rmvpe", sal_r
            n = min(len(sal_r), len(sal_c))
            sal = RMVPE_WEIGHT * sal_r[:n] + (1.0 - RMVPE_WEIGHT) * sal_c[:n]
            return follow(sal), conf_r[:n], "rmvpe+crepe", sal
    model = "tiny" if tracker == "crepe-tiny" else "full"
    try:
        hz, per = crepe_pitch(x16, device=device, model=model, progress=progress)
    except Cancelled:
        raise
    except Exception:  # noqa: BLE001 - fall back to CPU if the GPU path breaks
        if device == "cpu":
            raise
        hz, per = crepe_pitch(x16, device="cpu", model=model, progress=progress)
    return hz, per, f"crepe-{model}", None


def extract_reference(vocals: np.ndarray, sr: int, device: str = "cpu",
                      progress: Callable[[float], None] | None = None, tracker: str = "auto") -> dict:
    """Full reference-pitch extraction from a (channels, n) or (n,) vocal stem."""
    mono = vocals.mean(axis=0) if vocals.ndim == 2 else vocals
    x16 = resample(mono.astype(np.float32), sr, CREPE_SR)
    hz, conf, used, sal = _track(x16, device, progress, tracker)
    rms = frame_rms_db(x16, CREPE_SR, HOP_S)
    if sal is not None:
        sal = sal.astype(np.float16)  # kept for the octave repairs after the leak filter (~4 MB a minute)
    midi, conf, gate = clean_contour(hz, conf, rms, min_periodicity=VOICING[used], sal=sal)
    n = len(midi)
    return {"midi": midi, "conf": conf, "rms_db": rms[:n], "gate_db": gate, "tracker": used,
            "sal": None if sal is None else sal[:n]}


def estimate_tuning(midi: np.ndarray, conf: np.ndarray | None = None) -> float:
    """Global tuning offset in cents (how far the singer/track sits from A440 equal temperament)."""
    m = midi[~np.isnan(midi)]
    if m.size < 50:
        return 0.0
    dev = (m - np.round(m)) * 2 * np.pi  # circular mean of the fractional part
    ang = np.angle(np.mean(np.exp(1j * dev)))
    return float(ang / (2 * np.pi) * 100.0)
