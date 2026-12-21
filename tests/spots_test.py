"""The weak-spot deck (spots.py) and voice load (voiceload.py): candidates from a take, dedupe, the
Leitner ladder, retirement, the cap, and the routes. Run: python tests/spots_test.py"""
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from pitchline import spots, voiceload  # noqa: E402
from pitchline.config import Paths, write_json_atomic  # noqa: E402

DAY = 86400.0
T0 = time.mktime((2026, 12, 10, 12, 0, 0, 0, 0, -1))


def note(k, s, e, midi, in_tune=0.9, bias=0.0, line=0):
    return {"k": k, "s": s, "e": e, "n": midi, "midi": midi, "oct": 0, "own": 0, "frames": int((e - s) * 100),
            "inTune": in_tune, "bias": bias, "line": line, "landFrames": 10, "land": bias}


def interval(ps, pe, s, e, semis, land, line=0):
    cls = "step" if abs(semis) <= 2 else "skip" if abs(semis) <= 4 else "leap"
    return {"k": 1, "t": s, "e": e, "ps": ps, "pe": pe, "n": 60, "semis": semis, "cls": cls, "land": land, "inTune": 0.3,
            "frames": 10, "from": 55, "to": 60, "flip": False, "stayed": False, "line": line}


def line(i, t, end, score):
    return {"i": i, "t": t, "end": end, "score": score, "text": "", "label": ""}


def take(tid, created, notes=(), intervals=(), lines=(), mode="full", song="s1", shift=0):
    return {"id": tid, "song_id": song, "created": created, "mode": mode, "shift": shift, "speed": 1.0,
            "notes": list(notes), "intervals": list(intervals), "lines": list(lines), "duration_sung": 100}


def with_takes(tk, songs=None):
    """Point spots.load_takes at fake measured takes."""
    spots.load_takes = lambda d, s: (sorted(tk, key=lambda t: t["created"]), songs or {"s1": {"title": "Song One"}, "s2": {"title": "Two"}})


BAD_TAKE = lambda: take("a", T0,   # noqa: E731
    notes=[note(1, 30.0, 31.0, 60, in_tune=0.2, bias=-60, line=5), note(2, 33, 34, 62, in_tune=0.5, bias=10, line=5)],
    intervals=[interval(9.0, 9.5, 12.0, 12.6, 5, 120, line=3), interval(20, 20.4, 20.5, 21, 4, 70, line=4)],
    lines=[line(2, 8.0, 11.5, 55), line(3, 12.0, 15.0, 40), line(7, 40, 46, 20)])  # line 7 is 6 s: not "short"


def test_candidates():
    c = spots.candidates(BAD_TAKE())
    kinds = {x["spot"]["kind"]: x for x in c}
    assert kinds["jump"]["spot"]["s"] == 12.0 and kinds["jump"]["spot"]["ps"] == 9.0, "worst jump (120c beats 70c)"
    assert kinds["note"]["spot"]["s"] == 30.0, "worst held note"
    # the worst short line (line 3, score 40) overlaps the jump at 12.0 s, so the jump (more specific) keeps the place
    assert "line" not in kinds
    assert len(c) <= 3
    for x in c:
        assert 0 <= x["badness"] <= 100
        assert "text" not in json.dumps(x), "no lyrics"
    # a take with nothing wrong adds nothing; a long line is never a "short line"
    assert spots.candidates(take("b", T0, lines=[line(0, 0, 9, 10)])) == []
    # a line with too little measured pitch is no evidence of a weak spot
    assert spots.candidates(take("e", T0, lines=[{**line(0, 0, 3, 0), "frames": 4}])) == []
    # a wrong note (beyond 150c) isn't a jump to drill
    assert spots.candidates(take("c", T0, intervals=[interval(0, 1, 1.2, 2, 5, 400)])) == []
    # a short line alone gives a line spot
    c = spots.candidates(take("d", T0, lines=[line(4, 20, 23, 50), line(5, 30, 33, 70)]))
    assert [x["spot"]["kind"] for x in c] == ["line"] and c[0]["spot"]["label"] == "line 5" and c[0]["badness"] == 50
    print("  ok  candidates: worst jump, held note, short line; dedupe within a take")


def test_dedupe_across_takes_and_leitner():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        with_takes([BAD_TAKE()])
        r = spots.sync(tmp, {}, now=T0 + DAY)
        assert r["added"] == 2 and r["new_takes"] == 1
        # the same trouble in a later take folds into the same two spots, keeping the schedule
        later = take("b", T0 + 2 * DAY, notes=[note(1, 30.1, 31.0, 60, in_tune=0.1, bias=-70, line=5)],
                     intervals=[interval(9.0, 9.5, 12.0, 12.6, 5, 90, line=3)])
        with_takes([BAD_TAKE(), later])
        r = spots.sync(tmp, {}, now=T0 + 3 * DAY)
        assert r["added"] == 0 and len(r["deck"]["spots"]) == 2, r
        assert spots.sync(tmp, {}, now=T0 + 3 * DAY)["new_takes"] == 0, "a take is only read once"
        deck = json.loads((tmp / "spots.json").read_text())
        jump = next(s for s in deck["spots"] if s["kind"] == "jump")
        assert jump["source_take"] == "b" and jump["badness"] == 60.0 and jump["box"] == 1
        # Leitner: pass climbs 1,2,4,8,16 days and stops at box 5; a miss drops to box 1
        now = T0 + 10 * DAY
        want = [(2, 2), (3, 4), (4, 8), (5, 16), (5, 16)]
        for box, days in want:
            sp = spots.record_result(tmp, jump["id"], True, now)
            assert sp["box"] == box and sp["due"] == spots.due_after(now, days)
        sp = spots.record_result(tmp, jump["id"], False, now)
        assert sp["box"] == 1 and sp["due"] == spots.due_after(now, 1) and sp["attempts"] == 6 and sp["passes"] == 5
        assert spots.record_result(tmp, "0" * 12, True) is None
        print("  ok  dedupe across takes keeps the schedule; Leitner 1-2-4-8-16, a miss returns to box 1")


def test_retire_and_return():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        t1 = take("a", T0, intervals=[interval(9.0, 9.5, 12.0, 12.6, 5, 120, line=3)])
        good = take("g", T0 + 3 * DAY, lines=[line(3, 11.5, 15.0, 88)])
        loop = take("l", T0 + 4 * DAY, mode="loop", lines=[line(3, 11.5, 15.0, 95)])
        with_takes([t1, loop])
        spots.sync(tmp, {}, now=T0 + 5 * DAY)
        assert not spots.load_deck(tmp / "spots.json")["spots"][0]["retired"], "a loop take doesn't retire a spot"
        # a good line in an EARLIER full take doesn't either (the spot came later); a later one does
        with_takes([t1, loop, good])
        spots.sync(tmp, {}, now=T0 + 5 * DAY)
        sp = spots.load_deck(tmp / "spots.json")["spots"][0]
        assert sp["retired"] and sp["retired_score"] == 88
        assert spots.due_spots(spots.load_deck(tmp / "spots.json"), T0 + 30 * DAY) == []
        # trouble again after retiring brings it back at box 1
        again = take("r", T0 + 6 * DAY, intervals=[interval(9.0, 9.5, 12.0, 12.6, 5, 100, line=3)])
        with_takes([t1, loop, good, again])
        spots.sync(tmp, {}, now=T0 + 7 * DAY)
        sp = spots.load_deck(tmp / "spots.json")["spots"][0]
        assert not sp["retired"] and sp["box"] == 1
        print("  ok  retirement needs a later full-song take with the line scoring well; it can come back")


def test_slow_take_does_not_retire():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        t1 = take("a", T0, intervals=[interval(9.0, 9.5, 12.0, 12.6, 5, 120, line=3)])
        slow = take("g", T0 + 3 * DAY, lines=[line(3, 11.5, 15.0, 88)])
        slow["speed"] = 0.7
        with_takes([t1, slow])
        spots.sync(tmp, {}, now=T0 + 5 * DAY)
        assert not spots.load_deck(tmp / "spots.json")["spots"][0]["retired"], "a 70% take must not retire a spot"
        slow["speed"] = 1.0
        spots.sync(tmp, {}, now=T0 + 6 * DAY)
        print("  ok  a take sung under 100% speed does not retire a spot")


def test_cap_and_order():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        tk = []
        for i in range(30):   # 30 takes x 2 spots, at distinct times
            tk.append(take(f"t{i}", T0 + i * 60, notes=[note(1, i * 20.0, i * 20.0 + 1, 60, in_tune=0.4)],
                           intervals=[interval(i * 20 + 5, i * 20 + 5.4, i * 20 + 6, i * 20 + 6.6, 5, 60 + i)]))
        with_takes(tk)
        r = spots.sync(tmp, {}, now=T0 + 40 * DAY)
        assert len(r["deck"]["spots"]) == 60 and r["dropped"] == 0
        tk.append(take("extra", T0 + 5000, notes=[note(1, 700.0, 701.0, 60, in_tune=0.4)]))
        with_takes(tk)
        r = spots.sync(tmp, {}, now=T0 + 40 * DAY, limit=60)
        assert len(r["deck"]["spots"]) == 60 and r["dropped"] == 1
        # order: spots found yesterday come first (hardest first), then the rest by hardness
        deck = {"spots": [
            {"id": "a" * 12, "song_id": "s1", "spot": {}, "badness": 90, "due": 0, "box": 1, "source_created": T0 - 5 * DAY, "attempts": 0},
            {"id": "b" * 12, "song_id": "s1", "spot": {}, "badness": 30, "due": 0, "box": 1, "source_created": T0, "attempts": 0},
            {"id": "c" * 12, "song_id": "s1", "spot": {}, "badness": 50, "due": 0, "box": 1, "source_created": T0 + 60, "attempts": 0},
            {"id": "d" * 12, "song_id": "s1", "spot": {}, "badness": 99, "due": T0 + 9 * DAY, "box": 3, "source_created": T0, "attempts": 0},
        ]}
        got = [s["id"][0] for s in spots.due_spots(deck, T0 + DAY, 5)]
        assert got == ["c", "b", "a"], got        # yesterday's: c (50) then b (30); then a; d isn't due
        print("  ok  cap of 60 drops the mildest; due order puts yesterday's hardest first")


def test_describe_has_no_lyrics_and_time():
    sp = {"id": "x" * 12, "song_id": "s1", "spot": {"kind": "jump", "s": 83.2, "e": 84, "midi": 52, "label": "jump down to E3"},
          "box": 2, "badness": 40, "attempts": 0, "due": 0, "shift": 0}
    d = spots.describe(sp, {"s1": {"title": "Song One", "lyrics": "never shown"}})
    assert d["text"] == "Song One · 1:23 · jump down to E3" and "never" not in json.dumps(d)
    n = spots.describe({**sp, "spot": {"kind": "note", "s": 5, "e": 6, "midi": 52, "label": "the E3"}}, {})
    assert n["what"] == "a held E3" and n["title"] == "A song"
    # the melody note is E3 but you sang it an octave down: say what you sang (the practice screen's label does)
    o = spots.describe({**sp, "spot": {"kind": "note", "s": 5, "e": 6, "midi": 52, "label": "the E2"}}, {})
    assert o["what"] == "a held E2"
    print("  ok  described by song and time only")


def test_voiceload():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        now = time.mktime((2026, 12, 17, 15, 0, 0, 0, 0, -1))        # a Thursday
        takes = [take("a", now - 3600, mode="full") | {"duration_sung": 300}, take("b", now - 7200, mode="loop") | {"duration_sung": 60},
                 take("c", now - 3 * DAY, mode="full") | {"duration_sung": 600}]
        s = voiceload.summary(tmp, takes, [], now)
        assert s["today_min"] == 6.0 and s["week_min"] == 16.0 and s["week_start"] == "2026-12-14", s   # Mon-Sun week
        voiceload.log_seconds(tmp, "drill", 120, now)           # a logged loop session replaces loop takes that day
        voiceload.log_seconds(tmp, "coach", 90, now)
        s = voiceload.summary(tmp, takes, [{"created": now - 100, "reps": 10}], now)
        assert s["today_min"] == 5 + 2 + 1.5, s                # take 300s + drill 120 + coach 90; no estimate on top
        s2 = voiceload.summary(tmp, takes, [{"created": now - 2 * DAY, "reps": 15}], now)
        assert s2["week_min"] == 8.5 + 10 + 1, s2              # an old coach session is estimated at 4 s a rep
        for bad in (0, -5, 99999):
            try:
                voiceload.log_seconds(tmp, "drill", bad)
                raise AssertionError("accepted")
            except ValueError:
                pass
        try:
            voiceload.log_seconds(tmp, "nope", 5)
            raise AssertionError("accepted")
        except ValueError:
            pass
        print("  ok  voice load per day and Monday-start week; sources do not double count")


def test_goal_streak():
    now = time.mktime((2026, 12, 17, 15, 0, 0, 0, 0, -1))        # Thursday the 17th
    day = lambda n: voiceload.local_day(now - n * DAY)           # noqa: E731
    # Thu 17 sang, Wed 16 rest, Tue 15 sang, Mon 14 rest, Sun 13 sang; this week 40 min, last week 30 min
    total = {day(0): 600.0, day(2): 1800.0, day(4): 1800.0}
    assert voiceload.day_streak(total, now, None) == 1, "no goal: yesterday's rest day breaks it"
    assert voiceload.day_streak(total, now, 30) == 3, "goal met both weeks: rest days are bridged"
    assert voiceload.day_streak(total, now, 100) == 1, "goal not met: rest days still break it"
    print("  ok  a rest day does not break the streak once the weekly goal is met")


def test_day_boundaries_and_gone_songs():
    # Due at the start of a local day, so a spot practised in the evening is back at breakfast.
    evening = time.mktime((2026, 12, 10, 21, 0, 0, 0, 0, -1))
    assert spots.due_after(evening, 1) == time.mktime((2026, 12, 11, 0, 0, 0, 0, 0, -1))
    assert spots.due_after(evening, 16) == time.mktime((2026, 12, 26, 0, 0, 0, 0, 0, -1))
    deck = {"spots": [{"id": "a" * 12, "song_id": "s1", "spot": {}, "badness": 50, "box": 1, "retired": False,
                       "source_created": T0 - 5 * DAY, "due": spots.due_after(evening, 1), "attempts": 0}]}
    morning = time.mktime((2026, 12, 11, 7, 30, 0, 0, 0, -1))
    assert spots.due_spots(deck, morning) and not spots.due_spots(deck, evening + 3600)
    # "yesterday" is the previous calendar day, also in the hour after midnight on a DST change (US 2027-03-14)
    import os
    old = os.environ.get("TZ")
    os.environ["TZ"] = "America/New_York"
    time.tzset()
    try:
        found = time.mktime((2027, 3, 14, 12, 0, 0, 0, 0, -1))              # found on the short day
        sp = {"source_created": found, "last_practised": None}
        just_after_midnight = time.mktime((2027, 3, 15, 0, 30, 0, 0, 0, -1))  # now - 24 h is still the 13th
        assert spots.from_yesterday(sp, just_after_midnight)
        total = {"2027-03-13": 120, "2027-03-14": 120}
        assert voiceload.day_streak(total, just_after_midnight, None) == 2, "the short day must not be skipped"
        days = [d["date"] for d in voiceload.summary(Path("/nonexistent"), [], [], just_after_midnight)["days"]]
        assert days == [f"2027-03-{n:02d}" for n in range(9, 16)], days
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()
    print("  ok  due at the start of a local day; yesterday and the streak by calendar day")


def test_routes():
    from review_backend_test import asgi
    from pitchline.server import create_app
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        write_json_atomic(tmp / "settings.json", {"monitor_mode": "jack"})
        with_takes([BAD_TAKE()])
        (tmp / "songs" / "s1").mkdir(parents=True)
        (tmp / "songs" / "s1" / "analysis.json").write_text("{}")   # the song exists (spots of deleted songs are hidden)
        app = create_app(Paths(tmp), Path(tmp), 0)
        st, out = asgi(app, "GET", "/api/spots")
        assert st == 200 and out["built"] == 2 and out["counts"]["total"] == 2 and len(out["spots"]) <= 5, (st, out)
        sid = out["spots"][0]["id"]
        st, _ = asgi(app, "POST", f"/api/spots/{sid}/result", {"passed": "yes"})
        assert st == 400
        st, r = asgi(app, "POST", f"/api/spots/{sid}/result", {"passed": True})
        assert st == 200 and r["box"] == 2
        assert asgi(app, "POST", f"/api/spots/{'0' * 12}/result", {"passed": True})[0] == 404
        assert asgi(app, "POST", "/api/spots/zzz/result", {"passed": True})[0] == 400
        st, out = asgi(app, "GET", "/api/spots")
        assert all(s["id"] != sid for s in out["spots"]), "a passed spot isn't due again today"
        # a deleted song's spots are no longer offered
        import shutil
        shutil.rmtree(tmp / "songs" / "s1")
        st, out = asgi(app, "GET", "/api/spots")
        assert st == 200 and out["spots"] == [] and out["counts"]["total"] == 0, out
        st, v = asgi(app, "POST", "/api/voiceload", {"source": "drill", "seconds": 90})
        assert st == 200 and v["today_min"] >= 1.5
        assert asgi(app, "POST", "/api/voiceload", {"source": "drill", "seconds": -1})[0] == 400
        assert asgi(app, "POST", "/api/voiceload", {"source": "x", "seconds": 5})[0] == 400
        st, v = asgi(app, "POST", "/api/voiceload", {"goal_min": 120})
        assert st == 200 and v["goal_min"] == 120
        assert asgi(app, "GET", "/api/voiceload")[1]["goal_min"] == 120
        print("  ok  routes: today's spots, result, voice load, goal")


if __name__ == "__main__":
    test_candidates()
    test_dedupe_across_takes_and_leitner()
    test_retire_and_return()
    test_slow_take_does_not_retire()
    test_cap_and_order()
    test_describe_has_no_lyrics_and_time()
    test_day_boundaries_and_gone_songs()
    test_voiceload()
    test_goal_streak()
    test_routes()
    print("spots tests passed")
