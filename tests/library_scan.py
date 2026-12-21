"""Offline test: opening Liked Songs scans the music folder by itself and matches files you own.

Run with the dev venv:  .venv/bin/python tests/library_scan.py
"""

import shutil
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from spotify_flow import CLIENT_ID, H, ROOT, FakeSpotify, check  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from pitchline import spotify as sp_mod  # noqa: E402
from pitchline.config import Paths  # noqa: E402
from pitchline.server import create_app  # noqa: E402


def wait_scan(c, timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        s = c.get("/api/library/status").json()
        if not s["scanning"]:
            return s
        time.sleep(0.1)
    return s


def main():
    tmp = Path(tempfile.mkdtemp(prefix="pl-scan-test-"))
    music = tmp / "Music"
    (music / "Albums").mkdir(parents=True)
    # A song you own (200 s, like the fake Spotify's "Song 1"), named the usual "Artist - Title" way.
    sf.write(music / "Albums" / "Artist - Song 1.wav", np.zeros(200 * 8000, dtype=np.int16), 8000)
    locked = music / "Locked"
    locked.mkdir()
    locked.chmod(0)  # stands in for a folder macOS privacy settings won't let Pitchline read

    fake = FakeSpotify()
    sp_mod.urllib.request.urlopen = fake.urlopen
    app = create_app(Paths(tmp / "data"), ROOT / "web", 8765)
    c = TestClient(app, base_url="http://127.0.0.1:8765")
    c.put("/api/settings", json={"spotify_client_id": CLIENT_ID, "music_folders": [str(music)]}, headers=H)
    url = c.post("/api/spotify/login", json={"external": True}, headers=H).json()["url"]
    state = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))["state"]
    c.get("/callback", params={"state": state, "code": "C"})

    check("never scanned before", c.get("/api/library/status").json()["scanned_at"] == 0)
    first = c.get("/api/spotify/liked").json()
    check("opening Liked Songs starts the scan", "library" in first and (first["library"]["scanning"] or first["library"]["scanned_at"] > 0), first.get("library"))
    st = wait_scan(c)
    check("scan finds the song file", st["count"] == 1, st)
    check("blocked folder is explained", "Locked" in (st.get("error") or "") and "Privacy & Security" in st["error"], st)

    again = c.get("/api/spotify/liked").json()
    by_id = {t["id"]: t for t in again["tracks"]}
    check("liked song matched to your file", (by_id["t1"].get("local") or {}).get("path", "").endswith("Artist - Song 1.wav"), by_id["t1"])
    check("song without a file stays unmatched", not by_id["t2"].get("local"))
    check("no rescan right after a scan", again["library"]["scanned_at"] == st["scanned_at"] and not again["library"]["scanning"])

    # Same-artist titles that differ only by a number, and the same song liked twice.
    from pitchline.library import Library
    lib = app.state.library if hasattr(app.state, "library") else None
    lib = lib or Library(Paths(tmp / "data"), app.state.settings)
    lib.entries = [{"path": "/m/a.m4a", "title": "Time (Part 1)", "artist": "Band", "duration": 240},
                   {"path": "/m/b.m4a", "title": "Interlude II", "artist": "Band", "duration": 90},
                   {"path": "/m/c.m4a", "title": "Yellow", "artist": "Coldplay", "duration": 266}]
    lib._build_index()
    m = lib.match([{"id": "p1", "title": "Time - Part 1", "artists": ["Band"], "duration": 241},
                   {"id": "p2", "title": "Time - Part 2", "artists": ["Band"], "duration": 242},
                   {"id": "i1", "title": "Interlude I", "artists": ["Band"], "duration": 90},
                   {"id": "i2", "title": "Interlude II", "artists": ["Band"], "duration": 90},
                   {"id": "y1", "title": "Yellow", "artists": ["Coldplay"], "duration": 266},
                   {"id": "y2", "title": "Yellow - Remastered 2011", "artists": ["Coldplay"], "duration": 267}])
    check("Part 1 file is not used for Part 2", "p1" in m and "p2" not in m, m.keys())
    check("Interlude II file is not used for Interlude I", "i2" in m and "i1" not in m, m.keys())
    check("same song liked twice shares one file", "y1" in m and "y2" in m, m.keys())

    lib.entries = [{"path": "/m/halo.m4a", "title": "Halo", "artist": "Beyoncé", "duration": 261},
                   {"path": "/m/mb.mp3", "title": "Mr. Brightside", "artist": "The Killers", "duration": 222}]
    lib._build_index()
    m = lib.match([{"id": "h1", "title": "Halo", "artists": ["Beyonce"], "duration": 262},
                   {"id": "h2", "title": "Halo", "artists": ["Ellie Goulding"], "duration": 261},
                   {"id": "h3", "title": "Halo", "artists": ["Beyoncé"], "duration": 300},
                   {"id": "k1", "title": "Mr. Brightside - Remastered 2015", "artists": ["The Killers"], "duration": 223}])
    check("accents and remaster suffix still match", "h1" in m and "k1" in m, m.keys())
    check("wrong artist or length is rejected", "h2" not in m and "h3" not in m, m.keys())

    lib.entries = [{"path": "/m/Clairo - Bags (Instrumental).mp3", "title": "Bags (Instrumental)", "artist": "Clairo", "duration": 261}]
    lib._build_index()
    check("an instrumental file doesn't stand in for the song", not lib.match([{"id": "b", "title": "Bags", "artists": ["Clairo"], "duration": 260.5}]))
    lib.entries = [{"path": "/m/Clairo - Bags.mp3", "title": "Bags", "artist": "Clairo", "duration": 261}]
    lib._build_index()
    check("the vocal version still matches", "b" in lib.match([{"id": "b", "title": "Bags", "artists": ["Clairo"], "duration": 260.5}]))

    locked.chmod(0o755)
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{'ALL PASS' if not check.failed else str(check.failed) + ' FAILED'}")
    return 1 if check.failed else 0


if __name__ == "__main__":
    sys.exit(main())
