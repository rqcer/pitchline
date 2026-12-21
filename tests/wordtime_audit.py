"""Objective audit of word-by-word lyric timing (align.py) on real songs, without hand labels.

Four kinds of evidence, each weak on its own, combined per word:
1. Model agreement: the aligner's word start against Whisper's and Apple's start for the same lyric
   word (matched in order over the whole song), after removing each recogniser's own bias for the
   song. Both recognisers agreeing with each other against the aligner is the strongest sign.
2. The vocal stem: a word should start near a vocal onset (spectral flux of vocals.flac) and not in
   silence (analysis ref.rms below the song's voice level).
3. Shape: words too short to see (under 60 ms), words held across a long silence, words bunched at a
   line's start or end while the singing goes on.
4. The user's own takes: they sing along, so their voice entrances (user_refined pitch, refined back to
   where their level rose) cluster around the true word starts. After removing each take's own lag, a
   line whose entrances are off the same way is suspect.

Per word a confidence 0..1 and flags, per line a verdict (ok, unsure, suspect, misplaced, squashed),
per song summary numbers. Lyrics are never printed: lines and words go by index and time only.

    python tests/wordtime_audit.py [--data DIR] [--analyses DIR] [--json OUT] [--worst N] [--cache DIR]

--data: a Pitchline data folder (songs/<id>/..., takes/<id>/...); default $PITCHLINE_AUDIT_DATA, else
../data6 next to the repo. Skips (exit 0) when there is none. --analyses DIR: audit the word times in
DIR/<id>/analysis.json instead (audio, recognised words and takes still come from --data), to compare
another aligner run with the saved one. --cache: keep the vocal onset envelopes there (faster reruns).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
from pitchline import wordsync  # noqa: E402

HOP = 0.01
FLASH = 0.06          # a word lit for less than this can't be seen
SIM = 0.85            # a recognised word this similar to the lyric word counts as the same word


# ---- evidence: the vocal stem ---------------------------------------------------------------------

def onset_envelope(vocals: Path, cache: Path | None = None, key: str = "") -> np.ndarray:
    """Spectral-flux onset strength of the vocal stem on the 10 ms grid, scaled so its 99th percentile
    is 1 (log-mel, SuperFlux-style frequency max filter, so vibrato doesn't read as onsets)."""
    if cache is not None:
        p = cache / f"{key}_onset.npy"
        if p.exists():
            return np.load(p)
    import librosa
    import soundfile as sf
    import soxr

    x, sr = sf.read(str(vocals), dtype="float32", always_2d=True)
    x16 = soxr.resample(x.mean(axis=1), sr, 16000).astype(np.float32)
    env = librosa.onset.onset_strength(y=x16, sr=16000, hop_length=160, n_fft=1024, n_mels=64, fmax=8000,
                                       lag=2, max_size=3)
    env = (env / (np.percentile(env, 99) + 1e-9)).astype(np.float32)
    if cache is not None:
        cache.mkdir(parents=True, exist_ok=True)
        np.save(cache / f"{key}_onset.npy", env)
    return env


def onset_peaks(env: np.ndarray, delta: float = 0.06) -> np.ndarray:
    """Onset times (seconds): local maxima of the envelope standing above their surroundings."""
    import librosa

    idx = librosa.util.peak_pick(env, pre_max=3, post_max=3, pre_avg=10, post_avg=10, delta=delta, wait=4)
    return np.asarray(idx, dtype=float) * HOP


# ---- evidence: the recognisers --------------------------------------------------------------------

def match_heard(lines: list[dict], words: list[dict] | None, expect_t: list[float]) -> list[list[tuple | None]]:
    """Per line, per token: (start, end) of the recognised word matched to the token's first part, or
    None. One in-order match over the whole song (wordsync._dp), guided only loosely (4 s) by
    expect_t, each line's LRCLIB time, so the aligner's own timing doesn't choose the match."""
    out = [[None] * len(str(ln.get("text") or "").split()) for ln in lines]
    if not words:
        return out
    sub, owner, expect = [], [], []
    for k, ln in enumerate(lines):
        toks = str(ln.get("text") or "").split()
        for q, tok in enumerate(toks):
            for pi, part in enumerate(wordsync.tokens(tok)):
                sub.append(part)
                owner.append((k, q, pi == 0))
                expect.append(expect_t[k] + 0.35 * q)
    if not sub:
        return out
    for i, j, sim in wordsync._dp(sub, expect, words, 0.0):
        k, q, first = owner[i]
        if first and sim >= SIM:
            out[k][q] = (float(words[j]["s"]), float(words[j]["e"]))
    return out


def lrc_expect(analysis: dict, lines: list[dict]) -> list[float]:
    """Each line's LRCLIB time after word sync's overall shift, or its own time when that's unknown."""
    alt = wordsync.lrc_times(analysis, lines)
    return [float(a) if alt is not None and a is not None else float(ln.get("t", 0.0))
            for a, ln in zip(alt or [None] * len(lines), lines)]


# ---- evidence: the user's takes -------------------------------------------------------------------

def take_entrances(take: dict) -> tuple[np.ndarray, str] | None:
    """Times (song seconds) where the user's voice starts after a pause: the start of a voiced run of
    their refined pitch line (user_refined; the live line when a take has none), moved back to where
    their level first rose above their own voice gate (the consonant), when the level is saved."""
    ur = take.get("user_refined") or {}
    src, kind = (ur, "refined") if ur.get("cents") else (take.get("user") or {}, "live")
    cents = np.asarray(src.get("cents") or [], dtype=float)
    if cents.size < 100 or float(take.get("speed") or 1.0) != 1.0:
        return None
    i0 = int(src.get("start") or 0)
    v = cents > 0
    rms = np.asarray(ur.get("rms") or [], dtype=float) if kind == "refined" else np.zeros(0)
    gate = None
    if rms.size == v.size:
        live = rms[rms > -89]
        if live.size:
            gate = max(np.percentile(live, 97) - 35.0, np.percentile(live, 10) + 8.0, -65.0)
    out = []
    quiet = 0
    for i in range(v.size):
        if not v[i]:
            quiet += 1
            continue
        if quiet >= 8 or (i == 0):
            f = i
            if gate is not None:
                while f > 0 and i - f < 15 and rms[f - 1] > gate and not v[f - 1]:
                    f -= 1
            out.append((i0 + f) * HOP)
        quiet = 0
    return np.asarray(out), kind


# ---- the audit ------------------------------------------------------------------------------------

def _nearest(xs: np.ndarray, t: float, lo: float, hi: float) -> float | None:
    """xs (sorted) - t for the element of xs nearest t inside [t + lo, t + hi], or None."""
    if xs.size == 0:
        return None
    a, b = np.searchsorted(xs, t + lo), np.searchsorted(xs, t + hi, side="right")
    if b <= a:
        return None
    seg = xs[a:b] - t
    return float(seg[np.argmin(np.abs(seg))])


def _robust_bias(d: list[float], lim: float) -> float:
    d = np.asarray([x for x in d if x is not None and abs(x) <= lim])
    return float(np.median(d)) if d.size >= 5 else 0.0


def audit_song(analysis: dict, apple: list[dict] | None, whisper: list[dict] | None,
               env: np.ndarray | None, takes: list[dict]) -> dict:
    """The per-word, per-line and per-song audit of one song's word times."""
    lines = [ln for ln in analysis.get("lines") or [] if str(ln.get("text") or "").split()]
    ref = analysis.get("ref") or {}
    rms = np.asarray(ref.get("rms") or [], dtype=float)
    voiced = np.asarray(ref.get("cents") or [], dtype=float) > 0
    live = rms[rms > -89]
    gate = max(float(ref.get("gate_db") or -60.0), float(np.percentile(live, 95)) - 30.0) if live.size else -60.0
    loud = rms > gate if rms.size else np.zeros(0, dtype=bool)
    peaks = onset_peaks(env) if env is not None else np.zeros(0)
    expect = lrc_expect(analysis, lines)
    m_w = match_heard(lines, whisper, expect)
    m_a = match_heard(lines, apple, expect)

    W = []   # one dict per word
    for k, ln in enumerate(lines):
        ws = ln.get("words") or []
        toks = str(ln.get("text") or "").split()
        for q in range(len(toks)):
            w = ws[q] if q < len(ws) else None
            if not w or w.get("t") is None:
                W.append({"k": k, "q": q, "t": None})
                continue
            W.append({"k": k, "q": q, "t": float(w["t"]), "e": float(w["e"]), "c": float(w.get("c", 0.0)),
                      "tw": m_w[k][q][0] if m_w[k][q] else None, "ta": m_a[k][q][0] if m_a[k][q] else None})
    timed = [x for x in W if x["t"] is not None]
    n_fr = rms.size

    def frac(mask, t0, t1):
        a, b = max(0, int(t0 / HOP)), min(len(mask), int(np.ceil(t1 / HOP)))
        return float(mask[a:b].mean()) if b > a else 0.0

    # Per-song biases: each recogniser's start against the aligner's, the onset detector's lag.
    bias_w = _robust_bias([x["t"] - x["tw"] for x in timed if x["tw"] is not None], 0.5)
    bias_a = _robust_bias([x["t"] - x["ta"] for x in timed if x["ta"] is not None], 0.5)
    for x in timed:
        x["rw"] = None if x["tw"] is None else x["t"] - x["tw"] - bias_w
        x["ra"] = None if x["ta"] is None else x["t"] - x["ta"] - bias_a
        x["don"] = _nearest(peaks, x["t"], -0.25, 0.25)
    bias_on = _robust_bias([x["don"] for x in timed], 0.15)

    # The user's entrances, per take: each take's own lag removed.
    entr = []
    for tk in takes:
        r = take_entrances(tk)
        if r is not None and r[0].size:
            entr.append(r)
    prev_e = -1.0
    for x in timed:
        x["entrance"] = x["t"] - prev_e >= 0.15 or frac(voiced, x["t"] - 0.2, x["t"]) < 0.3 if n_fr else True
        prev_e = x["e"]
    user = [[] for _ in timed]
    for ons, _kind in entr:
        d = [(_nearest(ons, x["t"], -0.5, 0.5) if x["entrance"] else None) for x in timed]
        lag = _robust_bias(d, 0.35)
        for i, di in enumerate(d):
            if di is not None:
                user[i].append(di - lag)

    for i, x in enumerate(timed):
        t, e = x["t"], x["e"]
        flags = []
        score = 0.0
        # recognisers
        # Weak evidence on its own: where both recognisers agreed with each other against the aligner
        # (by more than 0.35 s), the user's entrances sided with the aligner 108 times to 39 and the
        # stem's onsets 69 to 39 (data6, align v4). A gross disagreement (over 1 s) counts more.
        res = [abs(r) for r in (x["rw"], x["ra"]) if r is not None]
        if res:
            if min(res) <= 0.15:
                score += 1.0 if len(res) == 2 and max(res) <= 0.3 else 0.7
            elif min(res) > 0.35:
                both = (x["tw"] is not None and x["ta"] is not None and abs(x["tw"] - x["ta"]) <= 0.2)
                score -= (0.8 if both else 0.5) + (0.7 if min(res) > 1.0 else 0.0)
                flags.append("models_disagree")
        # vocal stem
        if n_fr:
            start_loud = frac(loud, t, t + 0.15)
            word_loud = frac(loud, t, min(e, t + 1.0) if e > t + 0.05 else t + 0.15)
            if start_loud < 0.2 and frac(voiced, t, t + 0.15) == 0:
                score -= 1.5
                flags.append("silent_start")
            if word_loud < 0.1:
                score -= 1.0
                flags.append("silent_word")
            if e - t > 1.5:   # held across a long silence: the next word, or this one, is off
                a, b = int(t / HOP), min(n_fr, int(e / HOP))
                run = best = 0
                for f in loud[a:b]:
                    run = 0 if f else run + 1
                    best = max(best, run)
                if best * HOP >= 1.0 and loud[max(a, b - 30):b].any():
                    score -= 1.0
                    flags.append("spans_silence")
        if x["don"] is not None:
            if abs(x["don"] - bias_on) <= 0.07:
                score += 0.6
                x["onset"] = True
            else:
                x["onset"] = False
        else:
            x["onset"] = False
            score -= 0.3
        # shape
        if e - t < FLASH:
            score -= 2.0
            flags.append("flash")
        # the user
        u = user[i]
        x["user"] = round(float(np.median(u)), 3) if u else None
        if u:
            m = float(np.median(np.abs(u)))
            if m <= 0.15:
                score += 0.4
            elif m > 0.35:
                score -= 0.6
                flags.append("user_off")
        if "flash" in flags:   # lit too briefly to see: a fault however right its start is
            score = min(score, -0.5)
        x["flags"] = flags
        x["score"] = round(score, 2)
        x["conf"] = round(1.0 / (1.0 + np.exp(-1.5 * (score + 0.2))), 3)
        x["verdict"] = "bad" if score <= -1.5 else "suspect" if score < -0.4 else "ok" if score >= 0.5 else "unsure"

    # bunching: 3+ consecutive words under 0.12 s at a line's start or end while the stem sings on
    by_line: dict[int, list[dict]] = {}
    for x in timed:
        by_line.setdefault(x["k"], []).append(x)
    for k, xs in by_line.items():
        short = [x["e"] - x["t"] < 0.12 for x in xs]
        for side in ("start", "end"):
            run = []
            seq = range(len(xs)) if side == "start" else range(len(xs) - 1, -1, -1)
            for j in seq:
                if not short[j]:
                    break
                run.append(j)
            if len(run) >= 3 and n_fr:
                span = (xs[run[-1]]["t"], xs[run[0]]["e"]) if side == "end" else (xs[run[0]]["t"], xs[run[-1]]["e"])
                around = (span[1], span[1] + 1.0) if side == "end" else (span[0] - 1.0, span[0])
                if frac(loud, *around) > 0.5:
                    for j in run:
                        xs[j]["flags"].append("bunched")
                        xs[j]["score"] = round(xs[j]["score"] - 0.7, 2)
                        sc = xs[j]["score"]
                        xs[j]["verdict"] = "bad" if sc <= -1.5 else "suspect" if sc < -0.4 else "ok" if sc >= 0.5 else "unsure"
                        xs[j]["conf"] = round(1.0 / (1.0 + np.exp(-1.5 * (sc + 0.2))), 3)

    line_out = []
    for k, ln in enumerate(lines):
        xs = by_line.get(k, [])
        if not xs:
            line_out.append({"k": k, "t": ln.get("t"), "verdict": "untimed", "words": 0})
            continue
        rs = [r for x in xs for r in ([x["rw"]] if x["rw"] is not None else []) + ([x["ra"]] if x["ra"] is not None else [])]
        model_off = float(np.median(rs)) if len(rs) >= 2 else None
        same_dir = (sum(1 for r in rs if model_off is not None and abs(r) > 0.3 and np.sign(r) == np.sign(model_off))
                    / len(rs)) if rs else 0.0
        us = [u for x in xs for u in user[timed.index(x)]]
        user_off = float(np.median(us)) if len(us) >= 2 else None
        n_bad = sum(x["verdict"] == "bad" for x in xs)
        n_sus = sum(x["verdict"] in ("bad", "suspect") for x in xs)
        n_flash = sum("flash" in x["flags"] for x in xs)
        n_bunch = sum("bunched" in x["flags"] for x in xs)
        silent = sum("silent_start" in x["flags"] or "silent_word" in x["flags"] for x in xs)
        reasons = []
        on_miss = np.mean([not x["onset"] for x in xs])
        user_same = user_off is not None and model_off is not None and abs(user_off) >= 0.2 \
            and np.sign(user_off) == np.sign(model_off)
        if model_off is not None and same_dir >= 0.6 and (abs(model_off) >= 1.0 or (abs(model_off) >= 0.4 and (user_same or on_miss >= 0.5))):
            reasons.append("models")
        if silent >= max(2, 0.5 * len(xs)):
            reasons.append("silence")
        if user_off is not None and abs(user_off) >= 0.35 and len(us) >= 3:
            reasons.append("user")
        if reasons:
            verdict = "misplaced"
        elif n_flash >= 2 or n_bunch >= 3:
            verdict = "squashed"
        elif n_sus >= max(1, 0.3 * len(xs)):
            verdict = "suspect"
        elif np.mean([x["verdict"] == "ok" for x in xs]) >= 0.5:
            verdict = "ok"
        else:
            verdict = "unsure"
        line_out.append({"k": k, "t": round(xs[0]["t"], 2), "end": round(xs[-1]["e"], 2), "words": len(xs),
                         "verdict": verdict, "reasons": reasons, "model_off": None if model_off is None else round(model_off, 3),
                         "user_off": None if user_off is None else round(user_off, 3), "bad": n_bad, "suspect": n_sus,
                         "flash": n_flash, "conf": round(float(np.mean([x["conf"] for x in xs])), 3)})

    rw = np.asarray([abs(x["rw"]) for x in timed if x["rw"] is not None])
    ra = np.asarray([abs(x["ra"]) for x in timed if x["ra"] is not None])
    ue = np.asarray([abs(u) for us in user for u in us])
    cnt = lambda f: int(sum(f in x["flags"] for x in timed))  # noqa: E731
    verdicts = [x["verdict"] for x in timed]
    lv = [ln["verdict"] for ln in line_out]
    summary = {
        "words": len(W), "timed": len(timed),
        "ok": round(verdicts.count("ok") / max(1, len(timed)), 3),
        "suspect": round((verdicts.count("suspect") + verdicts.count("bad")) / max(1, len(timed)), 3),
        "bad": round(verdicts.count("bad") / max(1, len(timed)), 3),
        "conf": round(float(np.mean([x["conf"] for x in timed])) if timed else 0.0, 3),
        "flash": cnt("flash"), "silent_start": cnt("silent_start"), "silent_word": cnt("silent_word"),
        "spans_silence": cnt("spans_silence"), "bunched": cnt("bunched"), "models_disagree": cnt("models_disagree"),
        "whisper_n": int(rw.size), "whisper_p50": round(float(np.median(rw)), 3) if rw.size else None,
        "whisper_p90": round(float(np.percentile(rw, 90)), 3) if rw.size else None,
        "whisper_agree": round(float(np.mean(rw <= 0.15)), 3) if rw.size else None,
        "apple_p90": round(float(np.percentile(ra, 90)), 3) if ra.size else None,
        "bias_whisper": round(bias_w, 3), "bias_apple": round(bias_a, 3), "bias_onset": round(bias_on, 3),
        "onset_hit": round(float(np.mean([x["onset"] for x in timed])), 3) if timed else None,
        "takes": len(entr), "user_n": int(ue.size),
        "user_p50": round(float(np.median(ue)), 3) if ue.size else None,
        "user_p90": round(float(np.percentile(ue, 90)), 3) if ue.size else None,
        "lines": len(line_out), **{f"lines_{v}": lv.count(v) for v in ("ok", "unsure", "suspect", "squashed", "misplaced")},
    }
    words_out = [{k2: x.get(k2) for k2 in ("k", "q", "t", "e", "c", "rw", "ra", "don", "onset", "entrance", "user", "flags", "score", "conf", "verdict")}
                 for x in timed]
    return {"summary": summary, "lines": line_out, "words": words_out}


def load_takes(data: Path, sid: str) -> list[dict]:
    out = []
    for p in sorted((data / "takes" / sid).glob("*.json")) if (data / "takes" / sid).is_dir() else []:
        try:
            out.append(json.loads(p.read_text()))
        except (OSError, ValueError):
            pass
    return out


def audit_data(data: Path, analyses: Path | None = None, cache: Path | None = None,
               songs: list[str] | None = None) -> dict:
    res = {}
    for sd in sorted((data / "songs").iterdir()):
        sid = sd.name
        if songs and sid not in songs:
            continue
        src = (analyses / sid / "analysis.json") if analyses else (sd / "analysis.json")
        if not src.exists():
            continue
        a = json.loads(src.read_text())
        if not any(ln.get("words") for ln in a.get("lines") or []):
            continue
        apple = wordsync.load_words(sd)
        whisper = wordsync.load_whisper_words(sd)
        env = onset_envelope(sd / "vocals.flac", cache, sid) if (sd / "vocals.flac").exists() else None
        res[sid] = audit_song(a, apple, whisper, env, load_takes(data, sid))
    return res


COLS = [("words", "words", "{}"), ("ok", "ok%", "{:.0%}"), ("suspect", "susp%", "{:.1%}"), ("bad", "bad%", "{:.1%}"),
        ("conf", "conf", "{:.2f}"), ("flash", "flash", "{}"), ("silent_start", "silSt", "{}"),
        ("spans_silence", "span", "{}"), ("bunched", "bunch", "{}"), ("models_disagree", "mdis", "{}"),
        ("whisper_p50", "wh50", "{:.2f}"), ("whisper_p90", "wh90", "{:.2f}"), ("whisper_agree", "whOK", "{:.0%}"),
        ("onset_hit", "onset", "{:.0%}"), ("user_n", "userN", "{}"), ("user_p50", "us50", "{:.2f}"),
        ("user_p90", "us90", "{:.2f}"), ("lines", "lines", "{}"), ("lines_misplaced", "misp", "{}"),
        ("lines_squashed", "squa", "{}"), ("lines_suspect", "susL", "{}")]


def fmt(v, f):
    return "-" if v is None else f.format(v)


def print_table(res: dict) -> None:
    print("song".ljust(14) + " ".join(h.rjust(6) for _, h, _ in COLS))
    for sid, r in res.items():
        s = r["summary"]
        print(sid[:13].ljust(14) + " ".join(fmt(s.get(k), f).rjust(6) for k, _, f in COLS))
    tot = totals(res)
    print("ALL".ljust(14) + " ".join(fmt(tot.get(k), f).rjust(6) for k, _, f in COLS))


def totals(res: dict) -> dict:
    """Pooled numbers over all songs (word-weighted rates, summed counts)."""
    ws = [w for r in res.values() for w in r["words"]]
    if not ws:
        return {}
    out = {"words": len(ws)}
    v = [w["verdict"] for w in ws]
    out["ok"] = v.count("ok") / len(ws)
    out["suspect"] = (v.count("suspect") + v.count("bad")) / len(ws)
    out["bad"] = v.count("bad") / len(ws)
    out["conf"] = float(np.mean([w["conf"] for w in ws]))
    for f in ("flash", "silent_start", "silent_word", "spans_silence", "bunched", "models_disagree"):
        out[f] = sum(f in w["flags"] for w in ws)
    rw = np.asarray([abs(w["rw"]) for w in ws if w["rw"] is not None])
    if rw.size:
        out.update(whisper_p50=float(np.median(rw)), whisper_p90=float(np.percentile(rw, 90)),
                   whisper_agree=float(np.mean(rw <= 0.15)))
    out["onset_hit"] = float(np.mean([bool(w["onset"]) for w in ws]))
    ue = []
    for r in res.values():
        ue += [abs(w["user"]) for w in r["words"] if w["user"] is not None]
    out["user_n"] = sum(r["summary"]["user_n"] for r in res.values())
    if ue:
        out.update(user_p50=float(np.median(ue)), user_p90=float(np.percentile(ue, 90)))
    lines = [ln for r in res.values() for ln in r["lines"]]
    out["lines"] = len(lines)
    for vv in ("ok", "unsure", "suspect", "squashed", "misplaced"):
        out[f"lines_{vv}"] = sum(ln["verdict"] == vv for ln in lines)
    return out


def print_worst(res: dict, n: int = 5) -> None:
    order = {"misplaced": 0, "squashed": 1, "suspect": 2, "unsure": 3, "ok": 4, "untimed": 5}
    for sid, r in res.items():
        bad = sorted((ln for ln in r["lines"] if ln["verdict"] in ("misplaced", "squashed", "suspect")),
                     key=lambda ln: (order[ln["verdict"]], ln.get("conf", 1)))[:n]
        if not bad:
            continue
        print(f"{sid[:13]}: " + "; ".join(
            f"line {ln['k']} @{ln['t']:.2f}s {ln['verdict']}" + (f"({','.join(ln['reasons'])})" if ln.get("reasons") else "")
            + (f" model {ln['model_off']:+.2f}" if ln.get("model_off") is not None else "")
            + (f" user {ln['user_off']:+.2f}" if ln.get("user_off") is not None else "")
            + f" flash {ln['flash']} conf {ln['conf']:.2f}" for ln in bad))
        worst_w = sorted(r["words"], key=lambda w: w["score"])[:n]
        print("    words: " + "; ".join(f"{w['k']}.{w['q']} @{w['t']:.2f}s {w['verdict']} [{','.join(w['flags'])}]"
                                          for w in worst_w))


def selftest() -> None:
    """The audit on a made-up song with known faults: line 1 sits 1.5 s late (the recognisers, the
    stem's onsets and the user's take all say so) and line 0 has a 40 ms word."""
    sung = [(1.0, 3.0), (6.0, 8.0)]
    true = [[1.0, 1.5, 2.0, 2.5], [6.0, 6.5, 7.0, 7.5]]
    n = 2000
    rms, cents = np.full(n, -90), np.zeros(n, dtype=int)
    for a, b in sung:
        rms[int(a / HOP):int(b / HOP)], cents[int(a / HOP):int(b / HOP)] = -20, 6000
    env = np.zeros(n, dtype=np.float32)
    for ts in true:
        for t in ts:
            env[int(t / HOP) + 4] = 1.0          # the onset detector peaks a little after the start
    texts = ["amber river under lanterns", "copper birds over harbours"]
    placed = [[(1.0, 1.5), (1.5, 2.0), (2.0, 2.04), (2.04, 3.0)],
              [(7.5, 8.0), (8.0, 8.5), (8.5, 9.0), (9.0, 9.5)]]
    lines = [{"t": p[0][0], "end": p[-1][1], "text": x, "words": [{"t": t, "e": e, "c": 0.5} for t, e in p]}
             for x, p in zip(texts, placed)]
    heard = [{"w": w, "s": t - 0.05, "e": t + 0.3, "c": 0.9} for x, ts in zip(texts, true) for w, t in zip(x.split(), ts)]
    take = {"speed": 1, "user_refined": {"start": 0, "cents": cents.tolist(), "rms": rms.tolist()}}
    analysis = {"hop": HOP, "duration": n * HOP, "lines": lines, "lyrics": {},
                "ref": {"rms": rms.tolist(), "cents": cents.tolist(), "gate_db": -45.0}}
    r = audit_song(analysis, heard, heard, env, [take, take])
    v = {ln["k"]: ln for ln in r["lines"]}
    assert v[1]["verdict"] == "misplaced" and "models" in v[1]["reasons"], v[1]
    assert v[1]["model_off"] > 1.0, v[1]
    w = {(x["k"], x["q"]): x for x in r["words"]}
    assert "flash" in w[(0, 2)]["flags"] and w[(0, 2)]["verdict"] in ("bad", "suspect"), w[(0, 2)]
    assert w[(0, 0)]["verdict"] == "ok" and not w[(0, 0)]["flags"], w[(0, 0)]
    assert "silent_start" in w[(1, 2)]["flags"], w[(1, 2)]
    assert r["summary"]["flash"] == 1 and r["summary"]["lines_misplaced"] == 1, r["summary"]
    print("  ok  audit flags a late line and a flashing word (synthetic)")


def default_data() -> Path | None:
    env = os.environ.get("PITCHLINE_AUDIT_DATA")
    for p in ([Path(env)] if env else []) + [ROOT.parent / "data6"]:
        if (p / "songs").is_dir():
            return p
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", type=Path, default=None)
    ap.add_argument("--analyses", type=Path, default=None)
    ap.add_argument("--json", type=Path, default=None)
    ap.add_argument("--worst", type=int, default=5)
    ap.add_argument("--cache", type=Path, default=None)
    ap.add_argument("--songs", default=None)
    args = ap.parse_args(argv)
    selftest()
    data = args.data or default_data()
    if data is None or not (data / "songs").is_dir():
        print("  skip wordtime audit (no data folder; pass --data or set PITCHLINE_AUDIT_DATA)")
        return 0
    res = audit_data(data, args.analyses, args.cache, args.songs.split(",") if args.songs else None)
    print_table(res)
    if args.worst:
        print_worst(res, args.worst)
    if args.json:
        args.json.write_text(json.dumps({"totals": totals(res), "songs": res}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
