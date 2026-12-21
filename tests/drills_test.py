"""The Coach's drill sessions: POST/GET /api/drills (stored under <data>/drills/).

  <app python> tests/drills_test.py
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
S = {"drill": "jumps", "level_start": 2, "level_end": 3, "reps": 8, "landed": 7, "great": 3, "duration": 95,
     "started": 1797600000.5, "results": [{"ok": True, "cents": -12, "reach": 12, "level": 2, "k": 0}]}

with tempfile.TemporaryDirectory() as d:
    c = TestClient(create_app(Paths(d), ROOT / "web", 8797), base_url="http://127.0.0.1")
    assert c.get("/api/drills").json() == {"sessions": []}
    # Changing routes need the header, like every other one.
    assert c.post("/api/drills", json=S).status_code == 403
    r = c.post("/api/drills", headers=H, json=S)
    assert r.status_code == 200, r.text
    first = r.json()
    assert len(first["id"]) == 12 and first["created"] > 0
    files = list((Path(d) / "drills").glob("*.json"))
    assert [f.stem for f in files] == [first["id"]]
    assert json.loads(files[0].read_text())["results"][0]["cents"] == -12
    c.post("/api/drills", headers=H, json={**S, "drill": "held", "level_end": 1})
    got = c.get("/api/drills").json()["sessions"]
    assert [s["drill"] for s in got] == ["held", "jumps"], got  # newest first
    assert "results" not in got[1] and got[1]["level_end"] == 3 and got[1]["landed"] == 7
    assert c.get("/api/drills?results=true").json()["sessions"][1]["results"][0]["reach"] == 12
    assert len(c.get("/api/drills?limit=1").json()["sessions"]) == 1
    # Bad input is refused, and nothing is written for it.
    for bad in ({**S, "drill": "../x"}, {**S, "drill": ""}, {**S, "level_end": "3"}, {**S, "reps": True},
                {**S, "results": "x"}, {**S, "results": [{}] * 201}, [1, 2]):
        assert c.post("/api/drills", headers=H, json=bad).status_code == 400, bad
    assert c.post("/api/drills", headers={**H, "Content-Type": "application/json"}, content=b"{nope").status_code == 400
    big = {**S, "results": [{"pad": "x" * 2000}] * 150}
    assert c.post("/api/drills", headers=H, json=big).status_code == 413
    assert len(list((Path(d) / "drills").glob("*.json"))) == 2
    # A damaged file doesn't break the list.
    (Path(d) / "drills" / "broken.json").write_text("{")
    assert len(c.get("/api/drills").json()["sessions"]) == 2

print("drills_test: ok")
