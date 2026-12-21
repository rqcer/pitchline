"""Settings for hearing yourself and the output device: defaults and validation.

  <app python> tests/monitor_settings_test.py
"""

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient  # noqa: E402

from pitchline.config import Paths  # noqa: E402
from pitchline.server import create_app  # noqa: E402

H = {"X-Pitchline": "1"}

with tempfile.TemporaryDirectory() as d:
    c = TestClient(create_app(Paths(d), ROOT / "web", 8794), base_url="http://127.0.0.1")
    s = c.get("/api/settings").json()
    # Out of the box: you hear yourself through the mic's own jack, and Pitchline adds a soft echo.
    assert (s["monitor_mode"], s["monitor_volume"], s["monitor_reverb"]) == ("jack", 0.0, 0.3), s
    assert c.put("/api/settings", headers=H, json={"monitor_mode": "speakers"}).status_code == 400
    assert c.put("/api/settings", headers=H, json={"monitor_mode": "app"}).json()["monitor_mode"] == "app"
    assert s["output_device_id"] is None and s["output_device_label"] is None
    s = c.put("/api/settings", headers=H, json={"monitor_volume": 1.7, "monitor_reverb": -1, "guide_volume": "0.4"}).json()
    assert (s["monitor_volume"], s["monitor_reverb"], s["guide_volume"]) == (1.0, 0.0, 0.4), s
    assert c.put("/api/settings", headers=H, json={"monitor_volume": "loud"}).status_code == 400
    assert c.put("/api/settings", headers=H, json={"monitor_reverb": None}).status_code == 400
    assert c.put("/api/settings", headers=H, json={"monitor_volume": None}).status_code == 400
    s = c.put("/api/settings", headers=H, json={"output_device_id": "abc", "output_device_label": "x" * 400}).json()
    assert s["output_device_id"] == "abc" and len(s["output_device_label"]) == 300
    s = c.put("/api/settings", headers=H, json={"output_device_id": "", "output_device_label": None}).json()
    assert s["output_device_id"] is None and s["output_device_label"] is None
    # Saved values survive a restart.
    c.put("/api/settings", headers=H, json={"monitor_volume": 0.35})
    c2 = TestClient(create_app(Paths(d), ROOT / "web", 8794), base_url="http://127.0.0.1")
    s = c2.get("/api/settings").json()
    assert (s["monitor_volume"], s["monitor_mode"]) == (0.35, "app"), s
print("monitor settings: ok")
