"""Habits: places where several of your takes agree with each other and disagree with the original.

When 2+ takes sit on the same other note (same side, within a semitone of each other, more than a
semitone off the judged reference) for 0.3 s or more, that is a repeatable habit, not a slip: a note
learned differently, a held note where the original slides, a harmony, an early or late move onto
the neighbouring note. The method is the one lineaudit used to check the reference line (confirmed
stretches), judged exactly as scoring.js judges: judged frames only (inside a note, 60 ms past its
onset, no ad-lib lines), each take after its lag (+-250 ms), key shift and octave folding.
Everything is read from the saved takes and analysis; no pitch tracking runs at request time.
Nothing here carries lyrics: a stretch is a time, a size and a kind.
"""
from __future__ import annotations

import json
import re
import threading
import warnings
from pathlib import Path

import numpy as np

VERSION = 1
HOP = 0.01
ATTACK = 6              # frames after a note onset that scoring.js leaves unjudged
SMOOTH = 13
MAXLAG = 25
TH = 1.0                # semitones: "off" and "agree"
MIN_S = 0.30
BRIDGE = 15             # frames of nobody-singing bridged inside a stretch
MIN_BAD = 0.7           # share of a take's frames that must be off
MIN_COVER = 0.6
MIN_BASE = 0.6          # a take is a witness only if it is within 1 st of the original on 60% of its frames
MIN_FRAMES = 3000       # ... and covers a real stretch of the song (drops short loop takes)
UNSURE_W = 0.5
MAX_OUT = 12

_INTERJ = set("yeah yea yeh yah ya yuh uh huh hey ay ayy ayo yo woo whoo ha haha mhm uh-huh mm-hmm skrrt brr".split())
_cache: dict = {}
_lock = threading.Lock()


def _fold(d):
    return d - 12 * np.round(d / 12)


def _is_adlib(text) -> bool:  # analysis.js isAdlib
    t = str(text or "").strip()
    if not t:
        return False
    t = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", t).lower().replace("\u2019", "").replace("'", "")
    words = re.findall(r"[\w]+(?:-[\w]+)*", t)
    return True if not words else len(words) <= 2 and all(w in _INTERJ for w in words)


def _mavg(a, k=SMOOTH):
    v = np.isfinite(a)
    x = np.where(v, a, 0.0)
    c = np.r_[0, np.cumsum(x)]
    cn = np.r_[0, np.cumsum(v)]
    n = len(a)
    i = np.arange(n)
    lo, hi = np.maximum(0, i - k // 2), np.minimum(n, i + k // 2 + 1)
    m = cn[hi] - cn[lo]
    with np.errstate(all="ignore"):
        out = np.where(m > 0, (c[hi] - c[lo]) / np.maximum(m, 1), np.nan)
    return np.where(v, out, np.nan)


def _runs(mask):
    m = np.r_[False, np.asarray(mask, bool), False].astype(np.int8)
    d = np.flatnonzero(np.diff(m))
    return list(zip(d[::2].tolist(), d[1::2].tolist()))


def _song(a: dict) -> dict:
    n = len(a["ref"]["cents"])
    c = np.asarray(a["ref"]["cents"], float)
    ref = np.where(c > 0, c / 100, np.nan)
    tune = (a.get("tuning_cents") or 0) / 100
    target = np.full(n, np.nan)
    nidx = np.full(n, -1)
    unsure = np.zeros(n, bool)
    start = np.full(n, -1)
    for k, nt in enumerate(a["notes"]):
        s, e = int(round(nt["s"] / HOP)), min(n, int(round(nt["e"] / HOP)))
        target[s:e], nidx[s:e], start[s:e] = nt["n"] + tune, k, s
        if nt.get("u"):
            unsure[s:e] = True
    lines = a.get("lines") or []
    adl = np.zeros(n, bool)
    for k, ln in enumerate(lines):
        if not ln.get("text") or not _is_adlib(ln["text"]):
            continue
        words = len(re.findall(r"[\w]+", ln["text"]))
        nxt = lines[k + 1]["t"] if k + 1 < len(lines) else 1e9
        end = min(ln.get("end", ln["t"] + 4), nxt, ln["t"] + 1.5 + 0.6 * words)
        adl[max(0, int(round(ln["t"] / HOP))):min(n, int(round(end / HOP)))] = True
    judged = np.isfinite(target) & ~adl & (np.arange(n) - start >= ATTACK)
    return dict(n=n, ref=ref, target=target, nidx=nidx, unsure=unsure, judged=judged, tune=tune, notes=a["notes"])


def _align(S: dict, t: dict) -> dict | None:
    """scoreTake's lag search (hits within 50 c, ties to the smaller lag), then the folded error."""
    n, J, tgt = S["n"], S["judged"], S["target"]
    src = t.get("user_refined") or t.get("user") or {}
    st = int(src.get("start") or 0)
    c = np.array([x if x and x > 0 else np.nan for x in src.get("cents") or []], float) / 100
    if not len(c) or st < 0 or st >= n:
        return None
    raw = np.full(n, np.nan)
    k = min(len(c), n - st)
    raw[st:st + k] = c[:k]
    u = raw - float(t.get("shift") or 0)
    us = _mavg(u)
    idx = np.flatnonzero(J)
    if not len(idx):
        return None

    def hits(L):
        j = idx + L
        ok = (j >= 0) & (j < n)
        v = np.full(len(idx), np.nan)
        v[ok] = us[j[ok]]
        with np.errstate(invalid="ignore"):
            return int((np.abs(_fold(v - tgt[idx])) <= 0.5).sum())

    h0 = hits(0)
    best, bl = h0, 0
    for L in range(-MAXLAG, MAXLAG + 1):
        h = hits(L)
        if h > best or (h == best and abs(L) < abs(bl)):
            best, bl = h, L
    if (best - h0) / max(1, len(idx)) < 0.02:
        bl = 0
    j = np.arange(n) + bl
    ok = (j >= 0) & (j < n)
    ua = np.full(n, np.nan)
    ua[ok] = us[j[ok]]
    with np.errstate(invalid="ignore"):
        e = np.where(J & np.isfinite(ua), _fold(ua - tgt), np.nan)
    return dict(id=t.get("id"), e=e, ua=ua)


def _fps(abs_st):
    c = abs_st * 100
    return np.where(c <= 25, 1.0, np.where(c >= 100, 0.0, 1 - (c - 25) / 75))


def _label(S, T, s0, e0, med):
    """One kind from stored data only; first rule that fires."""
    seg = slice(s0, e0)
    if S["unsure"][seg].mean() >= 0.5:
        return "unsure"
    r = S["ref"][seg]
    rv = np.isfinite(r)
    if rv.sum() < 5:
        return "different"
    rr = r[rv]
    r0 = r
    ups = []
    for t in T:
        ua = t["ua"][seg]
        ok = np.isfinite(r0) & np.isfinite(ua)
        if ok.sum() >= 5:
            ups.append(r0[ok] + _fold(ua[ok] - r0[ok]))
    refspan = float(np.percentile(rr, 90) - np.percentile(rr, 10))
    if ups and refspan >= 2:
        holds = [np.percentile(u, 90) - np.percentile(u, 10) < 1.0 for u in ups]
        if sum(holds) * 2 > len(holds):
            return "slide"
        # parallel: inside the stretch itself the reference moves 2+ st and the takes follow its shape
        cors = []
        for t in T:
            ua = t["ua"][seg]
            ok = np.isfinite(r0) & np.isfinite(ua)
            if ok.sum() < 5:
                continue
            x, u = r0[ok], r0[ok] + _fold(ua[ok] - r0[ok])
            if np.percentile(x, 90) - np.percentile(x, 10) >= 2 and np.percentile(u, 90) - np.percentile(u, 10) >= 1.0 and np.std(x) > 1e-6 and np.std(u) > 1e-6:
                cors.append(float(np.corrcoef(x, u)[0, 1]))
        if cors and np.median(cors) > 0.7:
            return "parallel"
    ni = S["nidx"][seg]
    ni = ni[ni >= 0]
    if len(ni):
        k = int(np.bincount(ni).argmax())
        notes, tune = S["notes"], S["tune"]
        here = notes[k]["n"] + tune
        for nb, kind in ((k + 1, "early"), (k - 1, "late")):
            if 0 <= nb < len(notes) and abs(notes[nb]["n"] - notes[k]["n"]) >= 1:
                gap = notes[nb]["s"] - notes[k]["e"] if nb > k else notes[k]["s"] - notes[nb]["e"]
                if gap <= 0.35 and abs(_fold(here + med - (notes[nb]["n"] + tune))) < 0.7:
                    return kind
    return "different"


def _text(kind, size, n, used):
    who = ("In both takes you" if n == 2 else f"In all {n} takes you") if n == used else f"In {n} of your {used} takes you"
    st = abs(size)
    amount = "about 1 semitone" if round(st) <= 1 else f"about {round(st)} semitones"
    side = "under" if size < 0 else "over"
    if kind == "unsure":
        return "Two voices overlap in the original here, so the line may be off; if you're following the other voice, ignore this."
    if kind == "slide":
        return "The original slides here and you hold one note."
    if kind == "parallel":
        return f"{who} sing a line that follows the original's shape but sits {amount} {side} it. A harmony learned from the record, or the interval is a little off."
    if kind == "early":
        return "You move to the next note early."
    if kind == "late":
        return "You stay on the previous note a little long before moving here."
    return f"{who} sing {amount} {side} the original here. The original's note is clear, so this is probably a note you learned differently."


def analyse(analysis: dict, takes: list[dict]) -> dict:
    """{habits: [{t0, t1, size_st, takes, kind, text, cost}], takes_used}, most costly first."""
    S = _song(analysis)
    n = S["n"]
    T = []
    for t in sorted(takes, key=lambda x: x.get("created") or 0):
        if abs(float((t.get("audio") or {}).get("speed") or t.get("speed") or 1.0) - 1.0) > 1e-6:
            continue  # sped-up takes would need time stretching; not worth a wrong answer
        a = _align(S, t)
        if a is None:
            continue
        v = np.isfinite(a["e"])
        a["base"] = float((np.abs(a["e"][v]) <= TH).mean()) if v.any() else 0.0
        if a["base"] >= MIN_BASE and v.sum() > MIN_FRAMES:
            T.append(a)
    out = {"habits": [], "takes_used": len(T)}
    if len(T) < 2:
        return out
    E = np.array([t["e"] for t in T])
    warnings.simplefilter("ignore", RuntimeWarning)
    with np.errstate(all="ignore"):
        fin = np.isfinite(E)
        bad = np.abs(E) > TH
        nc = fin.sum(0)
        allbad = np.where(fin, bad, True).all(0) & (nc >= 1)
        sg = np.where(fin, np.sign(E), np.nan)
        same = np.nanmax(sg, 0) == np.nanmin(sg, 0)
        spread = np.nanmax(np.where(fin, E, np.nan), 0) - np.nanmin(np.where(fin, E, np.nan), 0)
        cons = allbad & same & np.where(nc >= 2, spread < TH, True)
    cand = cons.copy()
    for s0, e0 in _runs(nc == 0):
        if e0 - s0 <= BRIDGE and s0 > 0 and e0 < n and cons[s0 - 1] and cons[e0]:
            cand[s0:e0] = True
    w = np.where(S["unsure"], UNSURE_W, 1.0)
    for s0, e0 in _runs(cand):
        if (e0 - s0) * HOP < MIN_S:
            continue
        seg = slice(s0, e0)
        if (nc[seg] > 0).mean() < MIN_COVER:
            continue
        per = []
        for t in T:
            e = t["e"][seg]
            v = np.isfinite(e)
            if v.mean() < 0.5:
                continue
            per.append((t, float(np.median(e[v])), float((np.abs(e[v]) > TH).mean())))
        if len(per) < 2 or any(b < MIN_BAD for _, _, b in per):
            continue
        med = float(np.median([m for _, m, _ in per]))
        tk = [t for t, _, _ in per]
        cost = 0.0
        for t in tk:
            e = t["e"][seg]
            v = np.isfinite(e)
            cost += float((np.where(v, w[seg] * (1 - _fps(np.abs(np.where(v, e, 0)))), 0)).sum()) * HOP
        kind = _label(S, tk, s0, e0, med)
        out["habits"].append({"t0": round(s0 * HOP, 2), "t1": round(e0 * HOP, 2), "size_st": round(med, 1), "takes": len(per),
                              "kind": kind, "text": _text(kind, med, len(per), len(T)), "cost": round(cost, 2)})
    out["habits"].sort(key=lambda h: -h["cost"])
    out["habits"] = out["habits"][:MAX_OUT]
    return out


def for_song(data_dir: Path, song_id: str, analysis_version=None) -> dict:
    """Habits for one song from <data>/takes/<id>/*.json; cached by the takes' ids and created times."""
    data_dir = Path(data_dir)
    a_path = data_dir / "songs" / song_id / "analysis.json"
    if not a_path.exists():
        return {"habits": [], "takes_used": 0}
    takes = []
    for p in sorted((data_dir / "takes" / song_id).glob("*.json")):
        try:
            t = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if (t.get("user_refined") or t.get("user") or {}).get("cents"):
            takes.append(t)
    key = (VERSION, analysis_version, a_path.stat().st_mtime_ns,
           tuple(sorted((t.get("id"), t.get("created"), bool(t.get("user_refined")), t.get("shift")) for t in takes)))
    with _lock:
        hit = _cache.get(song_id)
        if hit and hit[0] == key:
            return hit[1]
    res = analyse(json.loads(a_path.read_text()), takes)
    with _lock:
        _cache[song_id] = (key, res)
    return res
