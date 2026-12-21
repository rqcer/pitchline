"""The weak-spot deck: the hardest few places from your takes, revisited on a spaced schedule.

Practice research (research/singing.md rec. 8): start with yesterday's hardest spot, repeat a spot
until it is right 3 times in a row, and spread the repeats over days. Each saved take adds up to
three candidate spots (its worst jump, worst held note and worst short line); a Leitner ladder of
boxes (1, 2, 4, 8, 16 days) decides when each is due again. A spot retires when the line it sits in
scores well in a later full-song take. The deck lives in <data>/spots.json, written atomically.

Spots use the shape drill.js already drills (profile.jump_spot / note_spot): {kind, s, e, ps?, pe?,
midi?, semis?, label}. A line spot is {kind: 'line', s, e, label} and is scored as a whole.
Nothing here carries lyrics: spots are described by song, time and note.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from datetime import date, timedelta
from pathlib import Path

from .config import write_json_atomic
from .profile import (IN_TUNE_CENTS, NEAR_MISS, WRONG_NOTE, jump_spot, load_takes, note_name, note_spot)

BOX_DAYS = (1, 2, 4, 8, 16)
DAY = 86400.0
MAX_SPOTS = 60
LINE_MAX_S = 4.0          # a "short line" is 4 s or less
HELD_MIN_S = 0.6          # a held note is at least this long
RETIRE_SCORE = 80         # a line this good in a later full-song take retires its spots
MIN_OVERLAP = 0.1         # seconds of shared time that make two spots "the same place"
PRIORITY = {"jump": 3, "note": 2, "line": 1}   # when two overlap in one take, the more specific wins
VERSION = 1
_lock = threading.Lock()


def _span(spot: dict) -> tuple[float, float]:
    return (spot["ps"] if spot.get("ps") is not None else spot["s"]), spot["e"]


def _overlaps(a: dict, b: dict) -> bool:
    a0, a1 = _span(a)
    b0, b1 = _span(b)
    return min(a1, b1) - max(a0, b0) >= MIN_OVERLAP


def _spot_id(song_id: str, spot: dict) -> str:
    key = f"{song_id}|{spot['kind']}|{round(_span(spot)[0] * 100)}"
    return hashlib.sha1(key.encode()).hexdigest()[:12]


def due_after(ts: float, days: int) -> float:
    """When a spot is due again: the start of the local day `days` days after ts's day. A spot you
    practise at 21:00 must show up at breakfast next day ("comes back the next day"); a plain
    ts + days * 24 h would hide it until 21:00 again, and drifts by an hour over a DST change."""
    d = date.fromtimestamp(ts) + timedelta(days=days)
    return time.mktime((d.year, d.month, d.day, 0, 0, 0, 0, 0, -1))


def fmt_time(t: float) -> str:
    t = max(0, int(round(t)))
    return f"{t // 60}:{t % 60:02d}"


# ---- candidates from one measured take ------------------------------------------------------
def candidates(take: dict) -> list[dict]:
    """Up to 3 candidates: {spot, badness (0-100, bigger is worse), line}. take is a measured take
    (profile.measure_take plus id, song_id, created, mode, shift)."""
    out = []
    # worst jump: a leap of 3+ semitones that landed a quarter tone to 150 cents off (beyond that
    # you sang another note or stayed put, which is a different job), as profile.line_spot picks.
    jumps = [x for x in take.get("intervals") or [] if x["cls"] in ("skip", "leap", "wide")
             and not x["flip"] and not x["stayed"] and IN_TUNE_CENTS <= abs(x["land"]) <= NEAR_MISS]
    if jumps:
        x = max(jumps, key=lambda j: abs(j["land"]))
        out.append({"spot": jump_spot(x), "badness": min(100.0, abs(x["land"]) / NEAR_MISS * 100), "line": x.get("line")})
    # worst held note: the least in-tune note of 0.6 s or more that you sang in the usual octave
    notes = [nt for nt in take.get("notes") or [] if nt["e"] - nt["s"] >= HELD_MIN_S and nt["frames"] >= 15
             and nt["inTune"] < 0.6 and nt["own"] == nt["oct"] and abs(nt["bias"]) <= WRONG_NOTE]
    if notes:
        nt = max(notes, key=lambda n: n["frames"] * (1 - n["inTune"]))
        out.append({"spot": note_spot(nt), "badness": 100.0 * (1 - nt["inTune"]), "line": nt.get("line")})
    # worst-scoring short line
    lines = [ln for ln in take.get("lines") or [] if 0 < ln["end"] - ln["t"] <= LINE_MAX_S and ln["score"] < RETIRE_SCORE
             and ln.get("frames", 99) >= 20]   # a line with almost no measured pitch scores 0 for lack of data
    if lines:
        ln = min(lines, key=lambda r: r["score"])
        out.append({"spot": {"kind": "line", "s": round(ln["t"], 3), "e": round(ln["end"], 3), "label": f"line {ln['i'] + 1}"},
                    "badness": 100.0 - ln["score"], "line": ln["i"]})
    # one take can find the same place twice (the jump's landing note is also the worst held note)
    kept: list[dict] = []
    for c in sorted(out, key=lambda c: -PRIORITY[c["spot"]["kind"]]):
        if not any(_overlaps(c["spot"], k["spot"]) for k in kept):
            kept.append(c)
    return kept


# ---- the deck -------------------------------------------------------------------------------
def empty_deck() -> dict:
    return {"version": VERSION, "seen": [], "spots": []}


def load_deck(path: Path) -> dict:
    try:
        d = json.loads(Path(path).read_text())
        if isinstance(d, dict) and isinstance(d.get("spots"), list):
            d.setdefault("seen", [])
            return d
    except (OSError, ValueError):
        pass
    return empty_deck()


def _line_score_at(take: dict, spot: dict) -> int | None:
    mid = (spot["s"] + spot["e"]) / 2
    for ln in take.get("lines") or []:
        if ln["t"] <= mid < ln["end"]:
            return ln["score"]
    return None


def _retire(deck: dict, take: dict) -> int:
    """Retire this song's active spots that this full-song take sang well (the take is later than
    the one that found the spot)."""
    if take.get("mode") != "full":
        return 0
    # A take sung slowed down is an easier version of the song: it must not retire a spot (like the
    # >= 90% rule for drill passes). Old takes without a speed count as 100%.
    speed = take.get("speed") or (take.get("audio") or {}).get("speed") or 1.0
    try:
        if float(speed) < 0.99:
            return 0
    except (TypeError, ValueError):
        pass
    n = 0
    for sp in deck["spots"]:
        if sp["song_id"] != take["song_id"] or sp.get("retired") or sp["source_created"] >= take["created"]:
            continue
        score = _line_score_at(take, sp["spot"])
        if score is not None and score >= RETIRE_SCORE:
            sp["retired"] = True
            sp["retired_at"] = take["created"]
            sp["retired_score"] = score
            n += 1
    return n


def _merge(deck: dict, take: dict, cand: dict) -> str:
    """Add a candidate, or fold it into the spot it overlaps. Returns 'added' | 'updated' | 'skipped'."""
    sid, spot = take["song_id"], cand["spot"]
    for sp in deck["spots"]:
        if sp["song_id"] != sid or not _overlaps(sp["spot"], spot):
            continue
        if sp.get("retired"):
            if take["created"] <= sp.get("retired_at", 0):
                return "skipped"          # an older take than the one that retired it
            sp.update({"retired": False, "box": 1, "due": due_after(take["created"], 1)})   # it came back
            sp.pop("retired_at", None)
            sp.pop("retired_score", None)
        if take["created"] >= sp["source_created"]:
            # newer evidence for the same place: keep the schedule, refresh what we know about it
            sp.update({"spot": spot, "badness": round(cand["badness"], 1), "line": cand["line"],
                       "shift": take["shift"], "source_take": take["id"], "source_created": take["created"]})
        return "updated"
    deck["spots"].append({
        "id": _spot_id(sid, spot), "song_id": sid, "kind": spot["kind"], "spot": spot, "line": cand["line"],
        "shift": take["shift"], "badness": round(cand["badness"], 1), "box": 1, "due": due_after(take["created"], 1),
        "source_take": take["id"], "source_created": take["created"], "created": take["created"],
        "attempts": 0, "passes": 0, "last_practised": None, "retired": False,
    })
    return "added"


def _cap(deck: dict, limit: int = MAX_SPOTS) -> int:
    """Keep the deck to `limit`: retired spots go first (oldest first), then the best-known, mildest ones."""
    spots = deck["spots"]
    if len(spots) <= limit:
        return 0
    # drop order: retired (oldest first), then the highest box, then the mildest
    spots.sort(key=lambda s: (not s.get("retired"), s.get("retired_at", 0) if s.get("retired") else 0,
                              -s["box"], s["badness"]))
    drop = len(spots) - limit
    del spots[:drop]
    return drop


def sync(data_dir: Path, settings: dict, now: float | None = None, limit: int = MAX_SPOTS) -> dict:
    """Bring the deck up to date with the saved takes (the first call builds it from all of them).
    Returns {deck, new_takes, added, retired}. Locked, because the engine serves requests in threads."""
    data_dir = Path(data_dir)
    path = data_dir / "spots.json"
    with _lock:
        deck = load_deck(path)
        takes, _songs = load_takes(data_dir, settings)
        seen = set(deck["seen"])
        fresh = [t for t in takes if t["id"] not in seen]   # load_takes sorts by created
        added = retired = 0
        for t in fresh:
            retired += _retire(deck, t)
            for c in candidates(t):
                added += _merge(deck, t, c) == "added"
            deck["seen"].append(t["id"])
        dropped = _cap(deck, limit)
        if fresh or dropped:
            write_json_atomic(path, deck)
        return {"deck": deck, "new_takes": len(fresh), "added": added, "retired": retired, "dropped": dropped}


def record_result(data_dir: Path, spot_id: str, passed: bool, now: float | None = None) -> dict | None:
    """A drill ended: 3 landed in a row moves the spot up a box, anything else drops it to box 1."""
    now = time.time() if now is None else now
    path = Path(data_dir) / "spots.json"
    with _lock:
        deck = load_deck(path)
        for sp in deck["spots"]:
            if sp["id"] != spot_id:
                continue
            sp["box"] = min(len(BOX_DAYS), sp["box"] + 1) if passed else 1
            sp["due"] = due_after(now, BOX_DAYS[sp["box"] - 1])
            sp["attempts"] += 1
            sp["passes"] += 1 if passed else 0
            sp["last_practised"] = now
            sp["last_result"] = "pass" if passed else "miss"
            write_json_atomic(path, deck)
            return sp
    return None


def reset(data_dir: Path) -> None:
    """Forget the schedule (the next sync builds the deck again from every take). Under the same lock
    as sync/record_result: an unlocked unlink could be undone by a sync writing the old deck back."""
    with _lock:
        (Path(data_dir) / "spots.json").unlink(missing_ok=True)


def _local_day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def due_spots(deck: dict, now: float, n: int = 5) -> list[dict]:
    """Up to n due spots: the ones found yesterday first (hardest first), then the rest, hardest first."""
    due = [s for s in deck["spots"] if not s.get("retired") and s["due"] <= now]
    due.sort(key=lambda s: (not from_yesterday(s, now), -s["badness"], s["due"]))
    return due[:n]


def from_yesterday(sp: dict, now: float) -> bool:
    """Found (or last practised) yesterday, by the local calendar."""
    # calendar arithmetic, not now - 24 h: in the hour after midnight on a DST change that lands two days back
    return _local_day(max(sp["source_created"], sp.get("last_practised") or 0)) == (date.fromtimestamp(now) - timedelta(days=1)).isoformat()


def describe(sp: dict, songs: dict) -> dict:
    """A deck entry for the UI: song, time and what kind of spot. No lyrics, by design."""
    meta = songs.get(sp["song_id"]) or {}
    spot = sp["spot"]
    kind = spot["kind"]
    # a held note is named as you sang it (the label: your octave), not as the melody has it: you often sing
    # high melodies an octave down, and the practice screen's label says the same note
    sung = str(spot.get("label") or "")
    sung = sung[4:] if sung.startswith("the ") else ""
    what = (spot.get("label") or "a jump") if kind == "jump" else \
        f"a held {sung or note_name(spot['midi'])}" if kind == "note" and (sung or spot.get("midi") is not None) else \
        "a short line" if kind == "line" else "a note"
    when = fmt_time(spot["s"])
    title = meta.get("title") or "A song"
    return {"id": sp["id"], "song_id": sp["song_id"], "title": title, "time": when, "what": what,
            "text": f"{title} · {when} · {what}", "kind": kind, "spot": spot, "shift": sp.get("shift", 0),
            "box": sp["box"], "badness": sp["badness"], "attempts": sp["attempts"], "due": sp["due"]}


def _load_meta(path: Path) -> dict:
    try:
        d = json.loads(path.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def today(data_dir: Path, settings: dict, now: float | None = None, n: int = 5) -> dict:
    now = time.time() if now is None else now
    r = sync(data_dir, settings, now)
    deck = r["deck"]
    _takes, songs = load_takes(Path(data_dir), settings)
    # A deleted song's spots stay in the file but aren't offered (the Practise button would open nothing).
    gone = {sid for sid in {s["song_id"] for s in deck["spots"]} if not (Path(data_dir) / "songs" / sid / "analysis.json").exists()}
    deck = {**deck, "spots": [s for s in deck["spots"] if s["song_id"] not in gone]}
    for sid in {s["song_id"] for s in deck["spots"]} - set(songs):   # the takes are gone but the song is not: keep its title
        songs[sid] = _load_meta(Path(data_dir) / "songs" / sid / "song.json")
    active = [s for s in deck["spots"] if not s.get("retired")]
    picked = due_spots(deck, now, n)
    return {"spots": [{**describe(s, songs), "yesterday": from_yesterday(s, now)} for s in picked],
            "counts": {"total": len(deck["spots"]), "active": len(active), "retired": len(deck["spots"]) - len(active),
                       "due": sum(1 for s in active if s["due"] <= now)},
            "built": r["added"], "new_takes": r["new_takes"], "retired_now": r["retired"]}
