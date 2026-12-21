"""lyricfix: hand fixes to word timing apply on top, stay ordered, drop when text changes, survive re-timing,
and the PUT /wordfix route works (header required). Synthetic data only."""
import copy
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from pitchline import lyricfix as lf  # noqa: E402

FAILED = []


def check(label, ok):
    if not ok:
        FAILED.append(label)
    print(("  ok  " if ok else "  FAIL ") + label)


def make():
    lines = []
    for i in range(3):
        t0 = 10.0 * (i + 1)
        words = [{"t": round(t0 + k * 0.5, 3), "e": round(t0 + k * 0.5 + 0.4, 3), "c": 0.5} for k in range(5)]
        lines.append({"t": t0, "end": t0 + 3, "text": " ".join(f"w{i}{k}" for k in range(5)), "words": words})
    return {"lines": lines, "hop": 0.01, "duration": 60}


def ordered(ln):
    w = ln["words"]
    return all(w[k]["t"] < w[k + 1]["t"] and w[k]["e"] <= w[k + 1]["t"] + 1e-9 and w[k]["e"] > w[k]["t"]
               for k in range(len(w) - 1)) and w[-1]["e"] > w[-1]["t"]


def main():
    d = Path(tempfile.mkdtemp())
    a = make()
    auto = copy.deepcopy(a)
    lf.edit(d, a, 1, word=2, t=21.8)
    w = a["lines"][1]["words"]
    check("fixed word starts where set, confident, marked", w[2]["t"] == 21.8 and w[2]["c"] == 1 and w[2].get("f") == 1)
    check("neighbours squeezed into order", ordered(a["lines"][1]) and w[1]["t"] < 21.8 and w[3]["t"] > 21.8)
    check("other lines untouched", a["lines"][0] == auto["lines"][0] and a["lines"][2] == auto["lines"][2])
    check("line t follows first word", a["lines"][1]["t"] == w[0]["t"])

    lf.edit(d, a, 1, word=0, t=25.0)  # past later words: they get pushed along
    check("fixing past later words keeps order", ordered(a["lines"][1]) and a["lines"][1]["words"][0]["t"] == 25.0)
    lf.edit(d, a, 1, word=0, reset=True)
    lf.edit(d, a, 1, word=2, reset=True)
    check("reset all words restores the automatic line exactly", a["lines"][1]["words"] == auto["lines"][1]["words"]
          and a["lines"][1]["t"] == auto["lines"][1]["t"] and "fx" not in a["lines"][1] and not (d / lf.FILE).exists())

    lf.edit(d, a, 0, shift=0.25)
    check("line shift moves every word", all(abs(x["t"] - y["t"] - 0.25) < 1e-6
          for x, y in zip(a["lines"][0]["words"], auto["lines"][0]["words"])) and a["lines"][0]["t"] == 10.25)
    lf.edit(d, a, 0, shift=0.0)
    check("shift back to 0 clears the line", a["lines"][0]["words"] == auto["lines"][0]["words"])

    # Survive re-timing: the aligner writes new automatic times, apply lays the fixes back.
    lf.edit(d, a, 2, word=1, t=31.3)
    lf.edit(d, a, 2, shift=0.1)
    fresh = make()
    for ln in fresh["lines"]:
        for x in ln["words"]:
            x["t"] += 0.2
            x["e"] += 0.2
    check("apply reports a change", lf.apply(d, fresh))
    w = fresh["lines"][2]["words"]
    check("fix survives a re-timing", w[1]["t"] == 31.3 and w[1].get("f") == 1 and ordered(fresh["lines"][2]))
    check("shift rides on the NEW automatic times", abs(w[4]["t"] - (30.0 + 2.0 + 0.2 + 0.1)) < 1e-6)
    check("apply is idempotent", (lambda c: lf.apply(d, fresh) is False and fresh == c)(copy.deepcopy(fresh)))
    lf.edit(d, fresh, 2, word=1, reset=True)
    lf.edit(d, fresh, 2, shift=0.0)
    check("reset after re-timing gives the NEW automatic times", [(x["t"], round(x["e"], 3)) for x in fresh["lines"][2]["words"]] == [
        (round(30.0 + k * 0.5 + 0.2, 3), round(30.4 + k * 0.5 + 0.2, 3)) for k in range(5)])

    # Text change drops fixes
    lf.edit(d, a, 1, word=3, t=22.5)
    lf.edit(d, a, 2, word=1, t=31.3)
    changed = make()
    changed["lines"][1]["text"] += " extra"
    changed["lines"][1]["words"].append({"t": 25, "e": 25.4, "c": 0.5})
    lf.apply(d, changed)
    saved = json.loads((d / lf.FILE).read_text())["lines"]
    check("reworded line loses its fixes, others keep theirs", "1" not in saved and "2" in saved
          and not any(x.get("f") for x in changed["lines"][1]["words"]))
    lf.edit(d, a, 2, reset=True)

    # The offset nudge reuses old word times: automatic() lifts the fixes off first
    lf.edit(d, a, 2, word=1, t=31.3)
    lf.edit(d, a, 2, shift=0.1)
    lifted = lf.automatic(d, a["lines"])
    check("automatic() gives back the aligner's times", lifted[2]["words"] == [{"t": x["t"], "e": x["e"], "c": x["c"]}
          for x in (lf.load(d)["lines"]["2"]["auto"] and [dict(zip("tec", r)) for r in lf.load(d)["lines"]["2"]["auto"]])]
          and "fx" not in lifted[2] and a["lines"][2].get("fx") == 1)
    lf.edit(d, a, 2, reset=True)

    # Errors
    for kw in ({"line": 9, "shift": 1}, {"line": 0, "word": 9, "t": 1}, {"line": 0, "word": 1}, {"line": 0}):
        try:
            lf.edit(d, a, **kw)
            check(f"rejects {kw}", False)
        except ValueError:
            check(f"rejects {kw}", True)

    # Route
    from fastapi.testclient import TestClient
    from pitchline.config import Paths
    from pitchline.server import create_app
    root = Path(tempfile.mkdtemp())
    sd = root / "songs" / "yt_abcdefghijk"
    sd.mkdir(parents=True)
    (sd / "song.json").write_text(json.dumps({"id": "yt_abcdefghijk", "status": "ready", "title": "t", "artists": []}))
    base = make()
    (sd / "analysis.json").write_text(json.dumps(base))
    app = create_app(Paths(root), Path(__file__).resolve().parent.parent / "web", 8798)
    with TestClient(app, base_url="http://127.0.0.1") as c:
        url = "/api/songs/yt_abcdefghijk/wordfix"
        check("route needs the header", c.put(url, json={"line": 0, "shift": 1}).status_code == 403)
        h = {"X-Pitchline": "1"}
        r = c.put(url, json={"line": 1, "word": 2, "t": 21.8}, headers=h)
        check("route sets a word and returns lines", r.status_code == 200 and r.json()["lines"][1]["words"][2]["t"] == 21.8)
        check("analysis.json updated on disk", json.loads((sd / "analysis.json").read_text())["lines"][1]["words"][2].get("f") == 1)
        check("fixes file written", (sd / lf.FILE).exists())
        check("bad request is a 400", c.put(url, json={"line": 1, "word": 99, "t": 1}, headers=h).status_code == 400)
        check("bad song is a 404", c.put("/api/songs/nope/wordfix", json={"line": 1, "shift": 1}, headers=h).status_code == 404)
        r = c.put(url, json={"line": 1, "reset": True}, headers=h)
        check("route reset restores", r.json()["lines"][1]["words"] == base["lines"][1]["words"] and not (sd / lf.FILE).exists())
    print("FAILED:" if FAILED else "all ok", FAILED or "")
    sys.exit(1 if FAILED else 0)


main()
