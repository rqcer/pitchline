"""One-time corrections to saved takes after a scoring bug is fixed. The original numbers stay in the
take (`fixes`), so history is corrected, not rewritten from scratch, and each fix runs once per take."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from . import profile
from .config import write_json_atomic

log = logging.getLogger(__name__)

WEIGHTS = {"pitch": 0.45, "timing": 0.15, "stability": 0.15, "coverage": 0.15, "expression": 0.10}  # = scoring.js


def _overall(scores: dict) -> int | None:
    have = {k: v for k, v in scores.items() if k in WEIGHTS and v is not None}
    w = sum(WEIGHTS[k] for k in have)
    return round(sum(WEIGHTS[k] * v for k, v in have.items()) / w) if w else None


def fix_entrance_timing(take: dict, analysis: dict, flexible: bool = True, voice: dict | None = None) -> bool:
    """Takes scored before entrance timing ignored singing through the original's rests read as up to
    300 ms early (scoring.js): re-measure timing from the saved pitch line, which is all it needs, and
    update the timing score, the overall, the early/late figure and each line's timing. Pitch,
    stability, coverage and expression stay as they were scored. Returns True if the take changed."""
    stats = take.get("stats") or {}
    if "onsetsTimed" in stats or "timing" in (take.get("fixes") or {}) or not take.get("scores"):
        return False
    try:
        song = profile.Song(analysis, int(take.get("shift") or 0))
        m = profile.measure_take(song, take, flexible=flexible, voice=voice)
    except Exception as exc:  # noqa: BLE001 - a take we can't re-measure keeps its numbers
        log.warning("take %s: timing not re-measured (%s)", take.get("id"), exc)
        m = None
    old = {"timing": take["scores"].get("timing"), "overall": take.get("overall"),
           "timingBias": stats.get("timingBias")}
    take.setdefault("fixes", {})["timing"] = old
    if not m:
        return True  # nothing to measure (too little singing): mark it so it isn't retried
    scores = {**take["scores"], "timing": None if m["timing"] is None else round(m["timing"])}
    take["scores"] = scores
    take["overall"] = _overall(scores) if _overall(scores) is not None else take.get("overall")
    take["stats"] = {**stats, "timingBias": m["timingBias"],
                     "onsetsTimed": sum(1 for o in m["onsets"] if o.get("clean"))}
    fresh = {round(float(ln["t"]), 2): ln for ln in m.get("lines") or []}
    for ln in take.get("lines") or []:
        f = fresh.get(round(float(ln.get("t", -1)), 2))
        if not f:
            continue
        ln["timing"], ln["timingBias"] = f["timing"], f["timingBias"]
        parts = [(0.65, ln.get("pitch")), (0.2, ln.get("coverage")), (0.15, f["timing"])]
        parts = [(w, v) for w, v in parts if v is not None]
        if parts:
            ln["score"] = round(sum(w * v for w, v in parts) / sum(w for w, _ in parts))
    return True


def run(data_dir: str | Path, settings) -> int:
    """Apply pending fixes to every saved take (cheap: a few ms per take). Returns how many changed."""
    data_dir = Path(data_dir)
    flexible = settings.get("octave_flexible") is not False
    voice = settings.get("vocal_range") or None
    analyses: dict = {}
    changed = 0
    for p in sorted((data_dir / "takes").glob("*/*.json")):
        try:
            take = json.loads(p.read_text())
            sid = take.get("song_id") or p.parent.name
            if sid not in analyses:
                a = data_dir / "songs" / sid / "analysis.json"
                analyses[sid] = json.loads(a.read_text()) if a.exists() else None
            if analyses[sid] and analyses[sid].get("notes") and fix_entrance_timing(take, analyses[sid], flexible, voice):
                write_json_atomic(p, take)
                changed += 1
        except (OSError, ValueError) as exc:
            log.warning("take fix skipped for %s (%s)", p.name, exc)
    if changed:
        log.info("corrected entrance timing on %d saved takes", changed)
    return changed
