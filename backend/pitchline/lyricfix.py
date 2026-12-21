"""Hand fixes for word-by-word lyric timing, kept per song in lyric_fixes.json.

The aligner's times are never touched by hand: they stay what the aligner wrote, and the fixes are
laid on top by apply(), which runs after every path that writes word times (analysis, re-analysis,
the background word-timing update, the lyrics route). So a fix survives all of them.

File shape: {"v": 1, "lines": {"<index>": {"h": <hash of the line's text>, "shift": s,
             "words": {"<word index>": absolute start, ...}, "auto": [[t, e, c], ...]}}}
A line's fixes are keyed by its index AND a hash of its text, so edited lyrics drop them rather than
misapply them. "auto" is a snapshot of the aligner's times for that line, which is what makes reset
work without re-running anything: a line whose words were already fixed is marked "fx" in
analysis.json (its times are then fix output, so the snapshot is the truth); a line without the mark
has fresh aligner times, and they replace the snapshot."""
from __future__ import annotations

import hashlib
import json
import math
import threading
from pathlib import Path

from .config import write_json_atomic

FILE = "lyric_fixes.json"
GAP = 0.02  # smallest start-to-start step between words, seconds
_lock = threading.Lock()


def text_hash(text: str) -> str:
    return hashlib.sha1(" ".join(str(text or "").split()).encode()).hexdigest()[:8]


def load(song_dir) -> dict:
    try:
        data = json.loads((Path(song_dir) / FILE).read_text())
        if isinstance(data, dict) and isinstance(data.get("lines"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"v": 1, "lines": {}}


def save(song_dir, data: dict) -> None:
    path = Path(song_dir) / FILE
    if data["lines"]:
        write_json_atomic(path, data)
    elif path.exists():
        path.unlink()


def _place(auto: list, shift: float, over: dict) -> list[tuple[float, float]]:
    """Start/end for each word: auto times moved by the line shift, fixed starts pinned, then kept in
    order. Unfixed neighbours give way (pulled earlier before a fixed word, pushed later after one)."""
    n = len(auto)
    s = [over[i] if i in over else max(0.0, auto[i][0] + shift) for i in range(n)]
    for i in range(n - 2, -1, -1):  # make room before a fixed word, moving only unfixed ones
        if i not in over and s[i] > s[i + 1] - GAP:
            s[i] = s[i + 1] - GAP
    s = [max(0.0, x) for x in s]
    for i in range(1, n):  # then a final in-order pass, which always wins
        if s[i] < s[i - 1] + GAP:
            s[i] = s[i - 1] + GAP
    out = []
    for i in range(n):
        dur = max(GAP, auto[i][1] - auto[i][0])
        e = s[i] + dur
        if i + 1 < n:
            e = min(e, s[i + 1])
        out.append((round(s[i], 3), round(max(e, s[i] + 0.01), 3)))
    return out


def apply(song_dir, analysis: dict) -> bool:
    """Lay the saved fixes on analysis["lines"] in place. True if anything changed."""
    with _lock:
        data = load(song_dir)
        fixes = data["lines"]
        lines = analysis.get("lines") or []
        changed = False   # analysis.json differs
        dirty = False     # the fixes file differs
        for key in list(fixes):
            fx = fixes[key]
            i = int(key) if key.isdigit() else -1
            ln = lines[i] if 0 <= i < len(lines) else None
            if ln is None or fx.get("h") != text_hash(ln.get("text")):
                del fixes[key]  # the line is gone or reworded: its fixes no longer mean anything
                dirty = True
                continue
            words = ln.get("words")
            if not words or not (fx.get("shift") or fx.get("words")):
                continue
            if ln.get("fx") and len(fx.get("auto") or []) == len(words):
                auto = fx["auto"]
            else:  # fresh aligner times: they are the new automatic times
                auto = [[w["t"], w["e"], w.get("c", 1)] for w in words]
                if fx.get("auto") and len(fx["auto"]) == len(words):
                    for j, w in enumerate(words):  # a nudge-moved fixed word keeps its own snapshot
                        if w.get("f"):
                            auto[j] = fx["auto"][j]
                if fx.get("auto") != auto:
                    fx["auto"] = auto
                    dirty = True
            over = {int(j): float(t) for j, t in (fx.get("words") or {}).items() if int(j) < len(words)}
            placed = _place(auto, float(fx.get("shift") or 0.0), over)
            new_words = []
            for j, (t, e) in enumerate(placed):
                w = {"t": t, "e": e, "c": auto[j][2]}
                if j in over:
                    w["c"], w["f"] = 1, 1
                new_words.append(w)
            end = max(float(ln.get("end") or 0.0), new_words[-1]["e"])
            if ln.get("words") != new_words or not ln.get("fx") or ln.get("t") != new_words[0]["t"]:
                changed = True
            ln["words"], ln["fx"] = new_words, 1
            if fx.get("shift"):  # the UI shows and nudges the whole-line shift
                ln["sh"] = float(fx["shift"])
            else:
                ln.pop("sh", None)
            ln["t"], ln["end"] = new_words[0]["t"], round(end, 3)
        for i, ln in enumerate(lines):  # a stale mark with no fixes behind it
            if ln.get("fx") and str(i) not in fixes:
                ln.pop("fx")
                changed = True
        if dirty:
            save(song_dir, data)
        return changed


def automatic(song_dir, lines: list) -> list:
    """The same lines with the aligner's own word times back (hand fixes lifted off), for code that moves
    or reuses word times (the lyric offset nudge) before apply() puts the fixes back."""
    fixes = load(song_dir)["lines"]
    out = []
    for i, ln in enumerate(lines):
        auto = (fixes.get(str(i)) or {}).get("auto")
        if ln.get("fx") and auto and len(auto) == len(ln.get("words") or []):
            ln = {**ln, "words": [{"t": t, "e": e, "c": c} for t, e, c in auto], "t": auto[0][0]}
            ln.pop("fx", None)
            ln.pop("sh", None)
        out.append(ln)
    return out


def edit(song_dir, analysis: dict, line: int, word: int | None = None, t: float | None = None,
         shift: float | None = None, reset: bool = False) -> dict:
    """Change one line's fixes (see the module docstring), save them and re-apply. Raises ValueError
    for a bad request. Returns the analysis (mutated)."""
    lines = analysis.get("lines") or []
    if not (isinstance(line, int) and 0 <= line < len(lines)) or not lines[line].get("words"):
        raise ValueError("no such line")
    ln = lines[line]
    n = len(ln["words"])
    if word is not None and not (isinstance(word, int) and 0 <= word < n):
        raise ValueError("no such word")
    with _lock:
        data = load(song_dir)
        key = str(line)
        restore = None
        fx = data["lines"].get(key)
        if fx and fx.get("h") != text_hash(ln.get("text")):
            fx = None
        if fx is None:
            fx = {"h": text_hash(ln.get("text")), "shift": 0.0, "words": {}, "auto": None}
        if ln.get("fx") and fx.get("auto") is None:
            raise ValueError("line was fixed without a saved original")
        if reset:
            if word is None:
                restore = fx.get("auto")
                data["lines"].pop(key, None)
                fx = None
            else:
                fx["words"].pop(str(word), None)
        elif word is not None:
            if t is None or not math.isfinite(t) or t < 0:
                raise ValueError("bad time")
            fx["words"][str(word)] = round(float(t), 3)
        elif shift is not None:
            if not math.isfinite(shift) or abs(shift) > 30:
                raise ValueError("bad shift")
            fx["shift"] = round(float(shift), 3)
        else:
            raise ValueError("nothing to do")
        if fx is not None:
            if not fx["words"] and not fx["shift"]:
                restore = fx.get("auto")
                data["lines"].pop(key, None)
            else:
                if fx.get("auto") is None:
                    fx["auto"] = [[w["t"], w["e"], w.get("c", 1)] for w in ln["words"]]
                data["lines"][key] = fx
        if restore and len(restore) == n:  # back to the aligner's own times
            ln["words"] = [{"t": a, "e": b, "c": c} for a, b, c in restore]
            ln["t"] = restore[0][0]
            ln.pop("fx", None)
            ln.pop("sh", None)
        save(song_dir, data)
    apply(song_dir, analysis)
    return analysis
