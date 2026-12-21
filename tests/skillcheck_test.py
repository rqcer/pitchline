"""The skill check's results: POST/GET /api/skillcheck (stored under <data>/skillchecks/).

  <app python> tests/skillcheck_test.py
"""

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient  # noqa: E402

from pitchline.config import Paths  # noqa: E402
from pitchline.server import create_app  # noqa: E402

H = {"X-Pitchline": "1"}
C = {"version": 1, "started": 1797600000.5, "duration": 301, "complete": True,
     "voice": {"low": 46, "high": 71, "mid": 56},
     "metrics": {"matched": 74.2, "note_err": 25.5, "iv_slope": 0.85, "range_span": None},
     "trials": [{"task": "notes", "i": 0, "targets": [56], "errs": [12.0], "ok": True}]}

with tempfile.TemporaryDirectory() as d:
    c = TestClient(create_app(Paths(d), ROOT / "web", 8803), base_url="http://127.0.0.1")
    assert c.get("/api/skillcheck").json() == {"checks": []}
    # Changing routes need the header, like every other one.
    assert c.post("/api/skillcheck", json=C).status_code == 403
    r = c.post("/api/skillcheck", headers=H, json=C)
    assert r.status_code == 200, r.text
    first = r.json()
    assert len(first["id"]) == 12 and first["created"] > 0
    files = list((Path(d) / "skillchecks").glob("*.json"))
    assert [f.stem for f in files] == [first["id"]]
    assert json.loads(files[0].read_text())["trials"][0]["errs"] == [12.0]
    second = c.post("/api/skillcheck", headers=H, json={**C, "metrics": {**C["metrics"], "matched": 80}}).json()
    got = c.get("/api/skillcheck").json()["checks"]
    assert [x["id"] for x in got] == [second["id"], first["id"]], got  # newest first
    assert "trials" not in got[1] and got[1]["metrics"]["note_err"] == 25.5 and got[1]["metrics"]["range_span"] is None
    assert c.get("/api/skillcheck?trials=true").json()["checks"][1]["trials"][0]["task"] == "notes"
    assert len(c.get("/api/skillcheck?limit=1").json()["checks"]) == 1
    # One check in full, by id.
    one = c.get(f"/api/skillcheck/{first['id']}")
    assert one.status_code == 200 and one.json()["trials"][0]["targets"] == [56]
    assert c.get("/api/skillcheck/0123456789ab").status_code == 404
    assert c.get("/api/skillcheck/..%2Fsettings").status_code in (400, 404)
    assert c.get("/api/skillcheck/NOTANID").status_code == 400
    # Bad input is refused, and nothing is written for it.
    for bad in ({**C, "metrics": "x"}, {k: v for k, v in C.items() if k != "metrics"}, {**C, "metrics": {"matched": "74"}},
                {**C, "metrics": {"matched": True}}, {**C, "metrics": {"../x": 1}}, {**C, "version": "1"},
                {**C, "trials": "x"}, {**C, "trials": [{}] * 201}, [1, 2]):
        assert c.post("/api/skillcheck", headers=H, json=bad).status_code == 400, bad
    assert c.post("/api/skillcheck", headers={**H, "Content-Type": "application/json"}, content=b"{nope").status_code == 400
    big = {**C, "trials": [{"pad": "x" * 2000}] * 150}
    assert c.post("/api/skillcheck", headers=H, json=big).status_code == 413
    assert len(list((Path(d) / "skillchecks").glob("*.json"))) == 2
    # A damaged file doesn't break the list; the drill sessions are separate.
    (Path(d) / "skillchecks" / "broken.json").write_text("{")
    assert len(c.get("/api/skillcheck").json()["checks"]) == 2
    assert c.get("/api/drills").json() == {"sessions": []}

print("skillcheck_test: ok")
