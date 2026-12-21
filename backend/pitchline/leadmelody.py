"""The melody you're scored against, taken from the lead singer.

A melody tracked on the full vocal track follows whoever is loudest, so harmonies, choirs and
ad-libs end up in it, and you get marked down for singing the real tune. Tracking the lead-vocal
track instead fixes that, but the lead model sometimes drops part of the lead (a featured singer, a
doubled or heavily processed line). So the two are merged, with the lyrics as referee:

- the lead track's notes wherever it has them;
- inside real lyric lines where the lead track went quiet, the full vocal's notes fill in, as long
  as they stay near the register the lead was singing in;
- ad-lib lines ("(Yeah)") and singing outside the lyrics come from the lead track only.
"""

from __future__ import annotations

import math
from typing import Callable

import numpy as np

from .pitch import runs


def _register(lead: np.ndarray, hop: float, ctx_s: float = 3.0) -> np.ndarray:
    """Per frame: the median lead pitch within about +-ctx_s seconds (NaN where the lead is silent)."""
    n = len(lead)
    b = max(1, int(round(1.0 / hop)))
    nb = (n + b - 1) // b
    blocks = np.full(nb, np.nan)
    for i in range(nb):
        seg = lead[i * b:(i + 1) * b]
        seg = seg[~np.isnan(seg)]
        if seg.size >= 10:
            blocks[i] = np.median(seg)
    k = int(round(ctx_s))
    reg = np.full(nb, np.nan)
    for i in range(nb):
        w = blocks[max(0, i - k):i + k + 1]
        w = w[~np.isnan(w)]
        if w.size:
            reg[i] = np.median(w)
    return np.repeat(reg, b)[:n]


def merge(all_ref: dict, lead_ref: dict, lines: list[dict], hop: float, is_adlib: Callable[[str], bool],
          max_jump: float = 7.0, min_fill_s: float = 0.15) -> tuple[dict, dict]:
    """Merge the full-vocal melody (all_ref) and the lead-vocal melody (lead_ref).

    Both are extract_reference() results. Returns (merged reference, stats in seconds).
    """
    a = np.asarray(all_ref["midi"], dtype=np.float64)
    lead = np.asarray(lead_ref["midi"], dtype=np.float64)
    n = min(len(a), len(lead))
    a, lead = a[:n], lead[:n]
    va, vl = ~np.isnan(a), ~np.isnan(lead)
    rms = np.asarray(all_ref["rms_db"])[:n]
    if vl.sum() < 0.05 * max(1, va.sum()):
        # The lead model heard (almost) nothing: keep the full-vocal melody as it was.
        return ({"midi": a, "conf": np.asarray(all_ref["conf"])[:n], "rms_db": rms, "gate_db": all_ref["gate_db"],
                 "sal": all_ref.get("sal")},
                {"source": "vocals", "lead_s": round(float(vl.sum() * hop), 1), "filled_s": 0.0, "dropped_s": 0.0})
    allowed = np.zeros(n, dtype=bool)
    if lines:
        for ln in lines:
            if is_adlib(ln.get("text", "")):
                continue
            s = max(0, int(ln["t"] / hop))
            e = min(n, int(math.ceil((ln.get("end") or ln["t"] + 4.0) / hop)))
            allowed[s:e] = True
    else:
        allowed[:] = True  # no lyrics to go by: fill wherever the register fits
    reg = _register(lead, hop)
    overall = float(np.median(lead[vl]))
    reg = np.where(np.isnan(reg), overall, reg)
    cand = allowed & ~vl & va & (np.abs(a - reg) <= max_jump)
    fill = np.zeros(n, dtype=bool)
    min_len = max(1, int(round(min_fill_s / hop)))
    for s, e in runs(cand):
        if e - s >= min_len:
            fill[s:e] = True
    midi = np.where(fill, a, lead)
    conf = np.where(fill, np.asarray(all_ref["conf"])[:n], np.asarray(lead_ref["conf"])[:n])
    stats = {"source": "lead", "lead_s": round(float(vl.sum() * hop), 1), "filled_s": round(float(fill.sum() * hop), 1),
             "dropped_s": round(float((va & ~vl & ~fill).sum() * hop), 1)}
    sal_a, sal_l = all_ref.get("sal"), lead_ref.get("sal")
    sal = None  # each frame's salience from the track its pitch came from (for the octave repairs)
    if sal_a is not None and sal_l is not None and min(len(sal_a), len(sal_l)) >= n:
        sal = np.where(fill[:, None], sal_a[:n], sal_l[:n])
    return {"midi": midi, "conf": conf, "rms_db": rms, "gate_db": all_ref["gate_db"], "sal": sal}, stats
