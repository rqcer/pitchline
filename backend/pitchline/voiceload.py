"""Voice load: how many minutes you actually sang today and this week.

Sources (all voiced time, not time on screen):
- full-song takes: `duration_sung` (loop takes only hold their last pass, so they count only on days
  with no practice-screen log);
- the practice screen's loop and spot drills: logged by web/js/spots.js into <data>/voiceload.json;
- Coach sessions: logged the same way; older sessions without a log are estimated at 4 s a rep.
Research (singing.md rec. 9): short blocks, water, stop on hoarseness. These are a gentle guide
(daily limits are expert opinion), never a score.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import date, timedelta
from pathlib import Path

from .config import write_json_atomic

DAY = 86400.0
SOURCES = ("drill", "coach")
EST_REP_S = 4.0
KEEP_DAYS = 400
_lock = threading.Lock()


def local_day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def week_start(ts: float) -> str:
    """The Monday (local) of ts's week, as a date string."""
    lt = time.localtime(ts)
    return local_day(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday - lt.tm_wday, 12, 0, 0, 0, 0, -1)))


def _read(path: Path) -> dict:
    try:
        d = json.loads(path.read_text())
        if isinstance(d, dict) and isinstance(d.get("days"), dict):
            return d
    except (OSError, ValueError):
        pass
    return {"days": {}}


def log_seconds(data_dir: Path, source: str, seconds: float, now: float | None = None) -> float:
    """Add voiced seconds to today's log. Returns today's total for that source."""
    if source not in SOURCES:
        raise ValueError("unknown source")
    seconds = float(seconds)
    if not (0 < seconds <= 6 * 3600):     # nothing negative, and no more than six hours at once
        raise ValueError("seconds out of range")
    now = time.time() if now is None else now
    path = Path(data_dir) / "voiceload.json"
    with _lock:
        d = _read(path)
        day = d["days"].setdefault(local_day(now), {})
        day[source] = round(day.get(source, 0) + seconds, 1)
        for k in sorted(d["days"])[:-KEEP_DAYS]:
            del d["days"][k]
        write_json_atomic(path, d)
        return day[source]


def set_goal(data_dir: Path, minutes: float | None) -> float | None:
    """The weekly minutes goal (None clears it). Kept beside the log; a goal is optional."""
    if minutes is not None and not (10 <= float(minutes) <= 1200):
        raise ValueError("goal out of range")
    path = Path(data_dir) / "voiceload.json"
    with _lock:
        d = _read(path)
        if minutes is None:
            d.pop("goal_min", None)
        else:
            d["goal_min"] = float(minutes)
        write_json_atomic(path, d)
    return d.get("goal_min")


def get_goal(data_dir: Path) -> float | None:
    g = _read(Path(data_dir) / "voiceload.json").get("goal_min")
    return float(g) if isinstance(g, (int, float)) else None


def day_streak(total: dict[str, float], now: float, goal_min: float | None) -> int:
    """Days in a row you sang (at least a minute). With a weekly goal, a rest day doesn't break it
    once that week's goal is met; without one, any empty day does. Today is never counted against you.
    Walks the calendar (dates), not now - n * 24 h: in the hour after midnight on a DST change that
    skipped or repeated a day."""
    streak = 0
    today = date.fromtimestamp(now)
    for i in range(0, 400):
        d = today - timedelta(days=i)
        if total.get(d.isoformat(), 0) >= 60:
            streak += 1
            continue
        if i == 0:
            continue                          # today isn't over
        if goal_min:
            mon = d - timedelta(days=d.weekday())
            lo, hi = mon.isoformat(), (mon + timedelta(days=6)).isoformat()
            if sum(s for k, s in total.items() if lo <= k <= hi) >= goal_min * 60:
                continue
        break
    return streak


def daily_seconds(data_dir: Path, takes: list[dict], drills: list[dict]) -> dict[str, dict]:
    """{date: {take, drill, coach}} in seconds. takes: measured takes (profile.load_takes)."""
    out: dict[str, dict] = {}
    log = _read(Path(data_dir) / "voiceload.json")["days"]
    for day, srcs in log.items():
        out.setdefault(day, {})
        for k in SOURCES:
            if srcs.get(k):
                out[day][k] = float(srcs[k])
    for t in takes:
        day = local_day(t["created"])
        if t.get("mode") == "loop" and "drill" in out.get(day, {}):
            continue
        d = out.setdefault(day, {})
        d["take"] = d.get("take", 0) + float(t.get("duration_sung") or 0)
    for s in drills:
        day = local_day(float(s.get("created") or 0))
        if "coach" in out.get(day, {}):
            continue                       # the day has real numbers: don't add estimates on top
        est = s.get("voiced")
        est = float(est) if isinstance(est, (int, float)) else float(s.get("reps") or 0) * EST_REP_S
        d = out.setdefault(day, {})
        d["coach_est"] = d.get("coach_est", 0) + est
    return out


def summary(data_dir: Path, takes: list[dict], drills: list[dict], now: float | None = None) -> dict:
    now = time.time() if now is None else now
    goal_min = get_goal(data_dir)
    days = daily_seconds(data_dir, takes, drills)
    total = {d: sum(v.values()) for d, v in days.items()}
    today = local_day(now)
    wk = week_start(now)
    last_wk = (date.fromtimestamp(now) - timedelta(days=date.fromtimestamp(now).weekday() + 7)).isoformat()
    this_week = sum(s for d, s in total.items() if wk <= d <= today)
    prev_week = sum(s for d, s in total.items() if last_wk <= d < wk)
    dates = [(date.fromtimestamp(now) - timedelta(days=i)).isoformat() for i in range(6, -1, -1)]   # calendar days (DST-safe)
    series = [{"date": d, "minutes": round(total.get(d, 0) / 60, 1)} for d in dates]
    return {"today_min": round(total.get(today, 0) / 60, 1), "week_min": round(this_week / 60, 1),
            "last_week_min": round(prev_week / 60, 1), "week_start": wk, "days": series,
            "singing_days_this_week": sum(1 for d, s in total.items() if wk <= d <= today and s >= 60),
            "goal_min": goal_min, "goal_met": bool(goal_min and this_week >= goal_min * 60),
            "streak_days": day_streak(total, now, goal_min)}
