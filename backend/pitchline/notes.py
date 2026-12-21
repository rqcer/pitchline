"""Turn a continuous pitch contour into discrete notes and phrases."""

from __future__ import annotations

import numpy as np

from .pitch import HOP_S, UNSURE_SAL, keep_leap, runs, usual_range


def _smooth(seg: np.ndarray, k: int) -> np.ndarray:
    if len(seg) < 3 or k <= 1:
        return seg.copy()
    k = min(k, len(seg) if len(seg) % 2 else len(seg) - 1)
    pad = k // 2
    padded = np.pad(seg, pad, mode="edge")
    kernel = np.ones(k) / k
    return np.convolve(padded, kernel, mode="valid")


def segment_notes(midi: np.ndarray, tuning_cents: float = 0.0, hop: float = HOP_S,
                  split_st: float = 0.65, hold_frames: int = 5, min_note_s: float = 0.07,
                  rms_db: np.ndarray | None = None) -> list[dict]:
    """Segment voiced regions into notes.

    A new note starts when the vibrato-smoothed pitch leaves the current note's running median by
    more than `split_st` semitones for at least `hold_frames` frames. The smoothing puts that point
    at the end of the pitch change, so each boundary between touching notes is then moved to where
    the raw contour actually changes (_place_boundaries). With the loudness contour `rms_db`, a note
    is also split where the level dips sharply between two syllables on the same pitch (_split_at_dips).
    Returns [{"s": start_s, "e": end_s, "p": median_midi, "n": target_midi_int}].
    """
    tune = tuning_cents / 100.0
    notes: list[dict] = []
    for s, e in runs(~np.isnan(midi)):
        seg = midi[s:e]
        sm = _smooth(seg, 11)  # ~110 ms window removes most vibrato
        start = 0
        i = 1
        cur = [sm[0]]
        while i < len(seg):
            med = float(np.median(cur[-40:]))
            if abs(sm[i] - med) > split_st:
                # Confirm the departure lasts `hold_frames` frames.
                j_end = min(len(seg), i + hold_frames)
                if all(abs(sm[j] - med) > split_st * 0.8 for j in range(i, j_end)) and j_end - i >= min(hold_frames, len(seg) - i):
                    notes.append(_make_note(seg[start:i], s + start, s + i, hop, tune))
                    start = i
                    cur = [sm[i]]
                    i += 1
                    continue
            cur.append(sm[i])
            i += 1
        notes.append(_make_note(seg[start:], s + start, e, hop, tune))

    # Merge very short notes (slides, scoops) into the neighbour they connect to.
    merged: list[dict] = []
    for nt in notes:
        if merged and nt["e"] - nt["s"] < min_note_s and abs(merged[-1]["e"] - nt["s"]) < 1e-6:
            merged[-1]["e"] = nt["e"]
            continue
        merged.append(nt)
    # A short note at the start of a run gets absorbed by the following note.
    out: list[dict] = []
    i = 0
    while i < len(merged):
        nt = merged[i]
        if (nt["e"] - nt["s"] < min_note_s and i + 1 < len(merged)
                and abs(merged[i + 1]["s"] - nt["e"]) < 1e-6):
            merged[i + 1]["s"] = nt["s"]
            i += 1
            continue
        if nt["e"] - nt["s"] >= min_note_s * 0.8:
            out.append(nt)
        i += 1
    # Join consecutive notes with the same target and (almost) no gap.
    final: list[dict] = []
    for nt in out:
        if final and final[-1]["n"] == nt["n"] and nt["s"] - final[-1]["e"] <= 0.03:
            prev = final[-1]
            dur_a, dur_b = prev["e"] - prev["s"], nt["e"] - nt["s"]
            prev["p"] = round((prev["p"] * dur_a + nt["p"] * dur_b) / (dur_a + dur_b), 3)
            prev["e"] = nt["e"]
            continue
        final.append(nt)
    final = _place_boundaries(midi, final, hop)
    return final if rms_db is None else _split_at_dips(final, np.asarray(rms_db, dtype=np.float64), hop)


def _split_at_dips(notes: list[dict], rms_db: np.ndarray, hop: float, depth_db: float = 12.0,
                   win: int = 15, min_part: int = 10) -> list[dict]:
    """Split notes where the level drops >= depth_db below the louder part on both sides (within
    +-win frames) and comes back: a consonant or breath between two notes on the same pitch that
    the voicing bridged. Each part keeps >= min_part frames.

    On the synthetic set: note F-measure 70.0% -> 71.7%, with offsets 54.0% -> 57.3%; reverb and
    doubled vocals are not hurt at 12 dB (they are at 9 dB and below)."""
    out = []
    for nt in notes:
        todo, parts = [(int(round(nt["s"] / hop)), int(round(nt["e"] / hop)))], []
        while todo:
            s, e = todo.pop()
            best = None
            for v in range(s + min_part, min(e, len(rms_db) - 1) - min_part):
                if rms_db[v] > rms_db[v - 1] or rms_db[v] > rms_db[v + 1]:
                    continue
                depth = min(rms_db[max(s, v - win):v].max(), rms_db[v + 1:min(e, v + win + 1)].max()) - rms_db[v]
                if depth >= depth_db and (best is None or depth > best[1]):
                    best = (v, depth)
            if best:
                todo += [(s, best[0]), (best[0], e)]
            else:
                parts.append((s, e))
        for s, e in sorted(parts):
            out.append({**nt, "s": round(s * hop, 3), "e": round(e * hop, 3)})
    return out


def _place_boundaries(midi: np.ndarray, notes: list[dict], hop: float, win: int = 10,
                      keep_s: float = 0.08) -> list[dict]:
    """Move each boundary between two touching notes (within +-win frames) to the frame that best
    splits the raw contour between their pitches (least total distance to each side's pitch). A note
    keeps at least keep_s (or its own length if shorter), so no new blips appear.

    The 110 ms smoothing in segment_notes detects a change only once it is complete, and the steps
    on the way are merged into the earlier note, so notes started ~50 ms late after every pitch
    change. On the synthetic set this lifts the note F-measure from 66% to 70% (with offsets 50%
    to 54%; leaps and runs 50% to 62%)."""
    keep = int(round(keep_s / hop))
    for a, b in zip(notes, notes[1:]):
        if abs(a["e"] - b["s"]) > 1e-6 or a["n"] == b["n"]:
            continue
        sa, mid, eb = (int(round(a["s"] / hop)), int(round(a["e"] / hop)), int(round(b["e"] / hop)))
        lo = max(sa + min(keep, mid - sa), mid - win)
        hi = min(eb - min(keep, eb - mid), mid + win)
        x = midi[lo:hi]
        if hi <= lo or np.isnan(x).any():
            continue
        to_a, to_b = np.abs(x - a["p"]), np.abs(x - b["p"])
        cost = np.concatenate([[0.0], np.cumsum(to_a)]) + to_b.sum() - np.concatenate([[0.0], np.cumsum(to_b)])
        a["e"] = b["s"] = round((lo + int(np.argmin(cost))) * hop, 3)
    return notes


def _make_note(seg: np.ndarray, i0: int, i1: int, hop: float, tune: float) -> dict:
    core = seg
    if len(seg) > 8:  # ignore attack / release frames for the pitch estimate
        a = max(1, len(seg) // 6)
        core = seg[a: len(seg) - a // 2]
    p = float(np.median(core))
    return {"s": round(i0 * hop, 3), "e": round(i1 * hop, 3), "p": round(p, 3),
            "n": int(round(p - tune))}


# Pitch trackers sometimes lock onto the 2nd/3rd harmonic (or a sub-harmonic) for a whole note.
_CORRECTIONS = (-12, -19, -24, 12)


def fix_harmonic_errors(midi: np.ndarray, notes: list[dict], hop: float = HOP_S,
                        max_run: int = 4, sal: np.ndarray | None = None) -> tuple[np.ndarray, list[dict]]:
    """Fold notes that jump ~an octave (or octave+fifth) away from their melodic neighbours.

    A run of 1-4 notes is corrected when it sits >= 9 semitones from the notes on both sides
    (>= 11 if only one side exists) and moving it by a harmonic interval lands it within
    4 semitones (3 for one side) of them. Real octave leaps rarely return immediately, so they
    are left alone. With the salience map `sal` (pitch.extract_reference's "sal"), a run inside the
    song's usual range also needs the map to show energy at the new pitch (pitch.keep_leap): a real
    leap up and back shows nothing an octave below, a tracker locked onto a harmonic still shows the
    true pitch.
    """
    midi = midi.copy()
    span = usual_range(midi)
    notes = [dict(n) for n in notes]
    for _ in range(3):
        changed = False
        for length in range(1, max_run + 1):
            i = 0
            while i + length <= len(notes):
                run = notes[i:i + length]
                pitches = [n["n"] for n in run]
                if (max(pitches) - min(pitches) > 7
                        or any(run[k + 1]["s"] - run[k]["e"] > 0.6 for k in range(length - 1))):
                    i += 1
                    continue
                ctx = []
                if i > 0 and run[0]["s"] - notes[i - 1]["e"] < 1.2:
                    ctx.append(notes[i - 1]["n"])
                if i + length < len(notes) and notes[i + length]["s"] - run[-1]["e"] < 1.2:
                    ctx.append(notes[i + length]["n"])
                if not ctx:
                    i += 1
                    continue
                med = float(np.median(pitches))
                d = [med - c for c in ctx]
                need, lim = (9, 4) if len(ctx) == 2 else (11, 3)
                if not all(abs(x) >= need for x in d) or len({x > 0 for x in d}) > 1:
                    i += 1
                    continue
                best = None
                for c in _CORRECTIONS:
                    if (c > 0) == (d[0] > 0):  # must move toward the context
                        continue
                    nd = max(abs(x + c) for x in d)
                    if nd <= lim and (best is None or nd < best[1]) and not _keep(midi, sal, run, c, hop, span):
                        best = (c, nd)
                if best:
                    c = best[0]
                    for n in run:
                        a, b = int(round(n["s"] / hop)), int(round(n["e"] / hop))
                        midi[a:b] += c
                        n["p"] = round(n["p"] + c, 3)
                        n["n"] += c
                    changed = True
                i += 1
        if not changed:
            break
    # Neighbouring notes may now share a pitch: join them.
    merged: list[dict] = []
    for nt in notes:
        if merged and merged[-1]["n"] == nt["n"] and nt["s"] - merged[-1]["e"] <= 0.03:
            prev = merged[-1]
            da, db = prev["e"] - prev["s"], nt["e"] - nt["s"]
            prev["p"] = round((prev["p"] * da + nt["p"] * db) / (da + db), 3)
            prev["e"] = nt["e"]
        else:
            merged.append(nt)
    return midi, merged


def _keep(midi: np.ndarray, sal: np.ndarray | None, run: list[dict], step: int, hop: float, span) -> bool:
    if sal is None:
        return False
    idx = np.concatenate([np.arange(int(round(n["s"] / hop)), int(round(n["e"] / hop))) for n in run])
    idx = idx[idx < min(len(midi), len(sal))]
    idx = idx[~np.isnan(midi[idx])]
    return bool(idx.size) and keep_leap(sal[idx], midi[idx], step, span)


def mark_unsure(notes: list[dict], sal_at: np.ndarray | None, hop: float = HOP_S,
                min_sal: float = UNSURE_SAL) -> list[dict]:
    """Flag notes ("u": 1) whose traced pitch has little support in the trackers' salience map (median
    over the note below min_sal): overlapping voices, breathy or quiet singing. The highway draws
    them faded instead of as firm targets. In the user's takes (17 songs, 37 takes) they sang such
    notes in tune 37% of the time against 57% for the others; 7% of notes are flagged."""
    if sal_at is None:
        return notes
    for nt in notes:
        a, b = int(round(nt["s"] / hop)), min(len(sal_at), int(round(nt["e"] / hop)))
        if b > a and float(np.median(sal_at[a:b])) < min_sal:
            nt["u"] = 1
        else:
            nt.pop("u", None)
    return notes


def group_phrases(notes: list[dict], gap_s: float = 0.4) -> list[dict]:
    """Group notes into phrases separated by rests of at least `gap_s`."""
    phrases: list[dict] = []
    for nt in notes:
        if phrases and nt["s"] - phrases[-1]["e"] < gap_s:
            phrases[-1]["e"] = nt["e"]
            phrases[-1]["count"] += 1
        else:
            phrases.append({"s": nt["s"], "e": nt["e"], "count": 1})
    return [p for p in phrases if p["e"] - p["s"] > 0.25]


def melody_range(notes: list[dict]) -> dict:
    if not notes:
        return {"low": None, "high": None}
    # Ignore the extreme 2% of note-time so a single stray note doesn't define the range.
    vals = np.repeat([n["n"] for n in notes], [max(1, int((n["e"] - n["s"]) / 0.05)) for n in notes])
    return {"low": int(np.percentile(vals, 1)), "high": int(np.percentile(vals, 99)),
            "min": int(vals.min()), "max": int(vals.max())}
