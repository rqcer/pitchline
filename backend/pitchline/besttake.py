"""Your best version of a song: the best take of each lyric line, stitched and mixed with the instrumental.

Honest by construction: your voice as recorded, with only a gain per take and short crossfades at the
joins. No pitch correction, no effects.

Rules (each one has a reason):
- Only full-song takes sung at 100% speed. A stretched take would change your timing, and the practice
  tempo is not the song's; there is nothing honest to put on the song's timeline from it.
- One version per key shift. A take sung in another key can't share a mix with this instrumental. Within
  a key the takes also have to agree on the octave you sang (you often drop high melodies an octave): a
  line that jumps an octave from its neighbours doesn't sound like one singer.
- The per-line pitch score decides (the one already in the take). Lines you did not sing, or sang for
  less than half their length, stay empty ("not sung yet"); they are never filled from another voice.
- A take's line scores are matched to the song's current lyric lines by time overlap (the analysis
  re-times lines now and then, and a take keeps the lines it was scored on). No match, no contribution.
- Cuts fall in the quietest place of the gap between two lines (summed over both takes), never knowingly
  inside a sung word, and join with a 30 ms equal-power crossfade. Lines that come from the same take
  stay one continuous piece.
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

import numpy as np

from .audio_io import read_audio, resample, write_flac

VERSION = 1
HOP = 0.01
FADE = 0.030            # crossfade length
MIN_COVERAGE = 50       # % of a line that must have been sung for the take to count for it
MIN_OVERLAP = 0.7       # a take's line must overlap the song's current line this much (see _map_lines)
VOCAL_OVER_BAND = 2.0   # dB: sung level above the instrumental's level where you sing
MAX_TAKE_GAIN_DB = 6.0
PEAK = 0.97
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def build_path(song_dir: Path, shift: int) -> Path:
    return song_dir / "best" / f"best_s{int(shift):+d}.flac"


def meta_path(song_dir: Path, shift: int) -> Path:
    return build_path(song_dir, shift).with_suffix(".json")


# ---- choosing ----------------------------------------------------------------------------------
def candidates(takes_dir: Path, lines: list[dict]) -> tuple[list[dict], dict]:
    """Takes that can contribute: {id, shift, octave, created, overall, offset, rshift, bytes, sr, dur,
    score[i], cov[i]}. Second value counts the takes left out and why."""
    skipped: dict[str, int] = {}
    out = []

    def skip(why: str):
        skipped[why] = skipped.get(why, 0) + 1

    for jp in sorted(takes_dir.glob("*.json")) if takes_dir.exists() else []:
        if "." in jp.stem or not jp.with_suffix(".flac").exists():
            continue
        try:
            t = json.loads(jp.read_text())
        except (OSError, ValueError):
            continue
        audio = t.get("audio") or {}
        if t.get("mode") == "loop":
            skip("section take")
            continue
        speed = float(audio.get("speed") or t.get("speed") or 1.0)
        if abs(speed - 1.0) > 0.01:
            skip("not at 100% speed")
            continue
        score, cov = _map_lines(t.get("lines") or [], lines)
        if not any(v is not None for v in score):
            skip("lines changed since the take")
            continue
        out.append({
            "id": jp.stem, "shift": int(t.get("shift") or 0), "octave": int(t.get("octave") or 0),
            "created": float(t.get("created") or 0), "overall": t.get("overall"),
            "offset": float(audio.get("offset") or 0.0),
            "rshift": int((t.get("user_refined") or {}).get("shift") or 0),  # the re-measure moved the line this many frames
            "bytes": int(audio.get("bytes") or jp.with_suffix(".flac").stat().st_size),
            "sr": int(audio.get("sr") or 0), "dur": float(audio.get("duration") or 0),
            "score": score, "cov": cov})
    return out, skipped


def _map_lines(take_lines: list[dict], lines: list[dict]) -> tuple[list, list]:
    """The take's per-line pitch score and coverage for each of the song's current lines. The lyric
    lines get re-timed when the analysis improves (up to about a second), and a take keeps the lines it
    was scored on, so a line matches by time: the take's line that overlaps it for at least 70% of the
    longer of the two. A line with no such match gets None (that take can't speak for it)."""
    score, cov = [], []
    for ln in lines:
        a, b = float(ln["t"]), float(ln["end"])
        best, best_r = None, 0.0
        for o in take_lines:
            oa, ob = float(o.get("t", 0)), float(o.get("end", 0))
            r = (min(b, ob) - max(a, oa)) / max(b - a, ob - oa, 1e-6)
            if r > best_r:
                best, best_r = o, r
        if best is not None and best_r >= MIN_OVERLAP:
            score.append(best.get("pitch"))
            cov.append(best.get("coverage"))
        else:
            score.append(None)
            cov.append(None)
    return score, cov


def _usable(c: dict, i: int, line: dict) -> bool:
    """Take c sang line i well enough, and its recording spans the line."""
    s, cv = c["score"][i], c["cov"][i]
    if s is None or cv is None or cv < MIN_COVERAGE:
        return False
    a = c["offset"] + c["rshift"] * HOP
    return a <= float(line["t"]) - FADE and (not c["dur"] or a + c["dur"] >= float(line["end"]) + FADE)


def select(takes_dir: Path, analysis: dict) -> list[dict]:
    """One group per key shift, richest first: choices (per line: take id and pitch score, or None),
    contributors, coverage, the key of the inputs (changes when a better take arrives)."""
    lines = analysis.get("lines") or []
    cands, skipped = candidates(takes_dir, lines)
    groups = []
    for shift in sorted({c["shift"] for c in cands}):
        pool = [c for c in cands if c["shift"] == shift]
        # The octave you sang in: the one that wins the most lines over the whole pool.
        wins: dict[int, int] = {}
        for i, ln in enumerate(lines):
            best = _best_for(pool, i, ln)
            if best:
                wins[best["octave"]] = wins.get(best["octave"], 0) + 1
        octave = max(wins, key=lambda o: (wins[o], o)) if wins else pool[0]["octave"]
        other = [c for c in pool if c["octave"] != octave]
        pool = [c for c in pool if c["octave"] == octave]
        choices = []
        for i, ln in enumerate(lines):
            b = _best_for(pool, i, ln)
            choices.append({"line": i, "take": b["id"], "pitch": b["score"][i]} if b else {"line": i, "take": None, "pitch": None})
        sung = [c for c in choices if c["take"]]
        used = {}
        for c in sung:
            used[c["take"]] = used.get(c["take"], 0) + 1
        byid = {c["id"]: c for c in pool}
        contributors = sorted(({"take": k, "lines": n, "created": byid[k]["created"], "overall": byid[k]["overall"]}
                               for k, n in used.items()), key=lambda c: c["created"])
        sk = dict(skipped)
        if other:
            sk["sung in another octave"] = len(other)
        groups.append({
            "shift": shift, "octave": octave, "lines_total": len(lines), "lines_sung": len(sung),
            "coverage": round(len(sung) / len(lines), 3) if lines else 0.0,
            "choices": choices, "contributors": contributors,
            "unsung": [c["line"] for c in choices if not c["take"]],
            "takes_considered": len(pool), "left_out": sk,
            "inputs": [{"take": k, "bytes": byid[k]["bytes"], "offset": round(byid[k]["offset"], 4), "rshift": byid[k]["rshift"]}
                       for k in sorted(used)]})
    groups.sort(key=lambda g: (-g["lines_sung"], -max((c["created"] for c in g["contributors"]), default=0)))
    return groups


def _best_for(pool: list[dict], i: int, line: dict) -> dict | None:
    ok = [c for c in pool if _usable(c, i, line)]
    # Best pitch; a fuller line breaks ties, then the newer take.
    return max(ok, key=lambda c: (c["score"][i], c["cov"][i], c["created"])) if ok else None


def input_key(group: dict, analysis: dict, inst: Path) -> str:
    h = hashlib.sha1()
    h.update(json.dumps([VERSION, group["shift"], group["octave"], [[c["take"], c["pitch"]] for c in group["choices"]], group["inputs"],
                         [[round(float(l["t"]), 2), round(float(l["end"]), 2)] for l in analysis.get("lines", [])],
                         inst.stat().st_size if inst.exists() else 0]).encode())
    return h.hexdigest()[:16]


def state(song_dir: Path, takes_dir: Path, analysis: dict) -> list[dict]:
    """Every key's version with its status: none (never built), ready (matches the takes now), stale (built,
    but the takes have changed since: playable, rebuild to include the change)."""
    inst = song_dir / "instrumental.flac"
    out = []
    for g in select(takes_dir, analysis):
        key = input_key(g, analysis, inst)
        try:
            built = json.loads(meta_path(song_dir, g["shift"]).read_text())
        except (OSError, ValueError):
            built = None
        has = built is not None and build_path(song_dir, g["shift"]).exists()
        status = "none" if not has else ("ready" if built.get("key") == key else "stale")
        out.append({**{k: v for k, v in g.items() if k != "inputs"}, "key": key, "status": status,
                    "built": ({k: built[k] for k in ("key", "created", "seconds", "contributors", "coverage", "lines_sung")
                               if k in built} if has else None)})
    return out


def remove_for_take(song_dir: Path, take_id: str) -> int:
    """A take was deleted: drop every build that used it (the page then offers a fresh one)."""
    n = 0
    for mp in (song_dir / "best").glob("best_s*.json") if (song_dir / "best").exists() else []:
        try:
            used = {c["take"] for c in json.loads(mp.read_text()).get("contributors", [])}
        except (OSError, ValueError):
            used = {take_id}
        if take_id in used:
            mp.unlink(missing_ok=True)
            mp.with_suffix(".flac").unlink(missing_ok=True)
            n += 1
    return n


# ---- cutting and mixing ------------------------------------------------------------------------
class Source:
    """A take's recording on the output timeline (zero outside what was recorded)."""

    def __init__(self, x: np.ndarray, start: int):
        self.x, self.start = x, start

    def get(self, a: int, b: int) -> np.ndarray:
        out = np.zeros(max(0, b - a), dtype=np.float32)
        lo, hi = max(a, self.start), min(b, self.start + len(self.x))
        if hi > lo:
            out[lo - a:hi - a] = self.x[lo - self.start:hi - self.start]
        return out


def pick_cut(sa: Source | None, sb: Source | None, lo: float, hi: float, sr: int) -> int:
    """Sample for a crossfade centre in [lo, hi] s: where both takes are quietest over the fade span, the
    middle of the gap breaking ties. A missing source (an unsung line) adds nothing."""
    half = FADE / 2
    mid = (lo + hi) / 2
    width = max(hi - lo, 0.30)               # lines that touch still get a small search window
    lo, hi = mid - min(width, 3.0) / 2, mid + min(width, 3.0) / 2
    step = max(1, int(sr * 0.005))
    a0, a1 = int((lo - half) * sr), int((hi + half) * sr)
    energy = np.zeros(a1 - a0, dtype=np.float64)
    for s in (sa, sb):
        if s is not None:
            energy += s.get(a0, a1).astype(np.float64) ** 2
    cs = np.concatenate([[0.0], np.cumsum(energy)])
    centres = np.arange(int(lo * sr), int(hi * sr) + 1, step) - a0
    if len(centres) == 0:
        return int(mid * sr)
    w = int(FADE * sr)
    e = cs[np.minimum(centres + w // 2, len(energy))] - cs[np.maximum(centres - w // 2, 0)]
    dist = np.abs((centres + a0) / sr - mid) / max(width, 1e-3)
    score = (e / (w + 1) + 1e-12) * (1 + 0.5 * dist)   # equally quiet: lean to the middle of the gap
    return int(centres[int(np.argmin(score))] + a0)


def _fade_curves(n: int) -> tuple[np.ndarray, np.ndarray]:
    u = (np.arange(n) + 0.5) / n
    return np.cos(u * np.pi / 2).astype(np.float32), np.sin(u * np.pi / 2).astype(np.float32)


def stitch(sources: dict[str, Source], lines: list[dict], choice: list[str | None], n_out: int, sr: int) -> np.ndarray:
    """The mono vocal on the song's timeline from the per-line choices."""
    n = len(lines)
    L = [(float(l["t"]), float(l["end"])) for l in lines]
    src = lambda k: sources[choice[k]] if 0 <= k < n and choice[k] else None  # noqa: E731
    cuts = []   # cuts[k+1]: sample of the cut between line k and k+1 (k = -1: before the first, n-1: after the last)
    for k in range(-1, n):
        lo = L[k][1] if k >= 0 else L[0][0] - 0.5
        hi = L[k + 1][0] if k + 1 < n else L[n - 1][1] + 0.5
        if k + 1 < n and k >= 0 and lo > hi:
            lo = hi = (lo + hi) / 2
        cuts.append(pick_cut(src(k), src(k + 1), lo, hi, sr))
    # No cut inside a run of lines from one take.
    out = np.zeros(n_out, dtype=np.float32)
    half = int(FADE * sr / 2)
    k = 0
    while k < n:
        if not choice[k]:
            k += 1
            continue
        k2 = k
        while k2 + 1 < n and choice[k2 + 1] == choice[k]:
            k2 += 1
        a, b = cuts[k], cuts[k2 + 1]            # cuts[k] is the cut before line k
        if b <= a:
            k = k2 + 1
            continue
        s = sources[choice[k]]
        wa, wb = a - half, b + half
        seg = s.get(wa, wb).copy()
        down, up = _fade_curves(2 * half)       # equal power: in = sin, out = cos
        seg[:2 * half] *= up
        seg[-2 * half:] *= down
        lo_i, hi_i = max(wa, 0), min(wb, n_out)
        if hi_i > lo_i:
            out[lo_i:hi_i] += seg[lo_i - wa:hi_i - wa]
        k = k2 + 1
    return out


def _active_rms(x: np.ndarray, sr: int) -> float:
    """RMS over the loud 20 ms frames (within 25 dB of the 95th percentile), so pauses don't count."""
    w = max(1, int(sr * 0.02))
    m = len(x) // w
    if m == 0:
        return 0.0
    fr = np.sqrt((x[:m * w].reshape(m, w).astype(np.float64) ** 2).mean(axis=1))
    if fr.max() <= 0:
        return 0.0
    keep = fr >= np.percentile(fr, 95) * 10 ** (-25 / 20)
    return float(np.sqrt((fr[keep] ** 2).mean()))


def build(song_dir: Path, takes_dir: Path, analysis: dict, shift: int) -> dict:
    """Build (or reuse) the version for `shift`; returns its status entry."""
    import time

    from .render import render

    shift = int(shift)
    with _locks_guard:
        lock = _locks.setdefault(str(song_dir) + str(shift), threading.Lock())
    with lock:
        t0 = time.perf_counter()
        st = next((s for s in state(song_dir, takes_dir, analysis) if s["shift"] == shift), None)
        if st is None:
            raise ValueError("no take with a recording in this key")
        if st["status"] == "ready":
            return st
        inst_path = render(song_dir, "instrumental", shift, 1.0)
        inst, sr = read_audio(inst_path)
        n_out = inst.shape[1]
        lines = analysis["lines"]
        choice = [c["take"] for c in st["choices"]]
        used = sorted({c for c in choice if c})
        group = next(g for g in select(takes_dir, analysis) if g["shift"] == shift)
        sources: dict[str, Source] = {}
        for tid in used:
            x, xsr = read_audio(takes_dir / f"{tid}.flac")
            x = resample(x.mean(axis=0), xsr, sr)
            meta = next(i for i in group["inputs"] if i["take"] == tid)
            sources[tid] = Source(x.astype(np.float32), int(round((meta["offset"] + meta["rshift"] * HOP) * sr)))
        # Each take's sung level over its own lines, brought to the middle one (at most 6 dB), no more:
        # loud and soft lines keep their natural difference.
        spans: dict[str, list[tuple[int, int]]] = {tid: [] for tid in used}
        for i, tid in enumerate(choice):
            if tid:
                spans[tid].append((int(lines[i]["t"] * sr), int(lines[i]["end"] * sr)))
        lvl = {}
        for tid in used:
            parts = [sources[tid].get(a, b) for a, b in spans[tid]]
            lvl[tid] = max(_active_rms(np.concatenate(parts), sr), 1e-6)
        med = float(np.median(list(lvl.values())))
        lim = 10 ** (MAX_TAKE_GAIN_DB / 20)
        gains = {tid: float(np.clip(med / lvl[tid], 1 / lim, lim)) for tid in used}
        for tid in used:
            sources[tid].x = sources[tid].x * gains[tid]
        vocal = stitch(sources, lines, choice, n_out, sr)
        # Natural level: the sung part sits VOCAL_OVER_BAND dB above the band where you sing, then the
        # whole mix is scaled only if it would clip.
        sing = np.abs(vocal) > 1e-4
        active_v = _active_rms(vocal, sr)
        mono_inst = inst.mean(axis=0)
        active_i = _active_rms(mono_inst[sing], sr) if sing.any() else _active_rms(mono_inst, sr)
        if active_i < 1e-5:                       # a silent instrumental: leave the voice at a sane level
            active_i = 0.05
        g = (active_i * 10 ** (VOCAL_OVER_BAND / 20) / active_v) if active_v > 0 else 1.0
        mix = inst + (vocal * g)[None, :]
        peak = float(np.max(np.abs(mix))) if mix.size else 0.0
        if peak > PEAK:
            mix = mix * (PEAK / peak)
        out = build_path(song_dir, shift)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.stem + ".tmp.flac")
        write_flac(tmp, mix, sr)
        tmp.replace(out)
        secs = round(time.perf_counter() - t0, 2)
        meta = {"key": st["key"], "version": VERSION, "created": time.time(), "seconds": secs, "shift": shift,
                "choices": st["choices"], "contributors": st["contributors"], "coverage": st["coverage"],
                "lines_sung": st["lines_sung"], "gains_db": {k: round(20 * float(np.log10(v)), 2) for k, v in gains.items()},
                "samples": int(mix.shape[1]), "sr": sr}
        mp = meta_path(song_dir, shift)
        tmpj = mp.with_name(mp.name + ".tmp")
        tmpj.write_text(json.dumps(meta))
        tmpj.replace(mp)
        return next(s for s in state(song_dir, takes_dir, analysis) if s["shift"] == shift)
