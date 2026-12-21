"""Offline test of the lyrics lookup (LRCLIB is replaced by a fake; no network).

Run with the dev venv:  .venv/bin/python tests/lyrics_lookup.py
"""

import shutil
import sys
import tempfile
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from spotify_flow import ROOT, check  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

import pitchline.server as server_mod  # noqa: E402
from pitchline import lyrics as lyr  # noqa: E402
from pitchline.config import Paths  # noqa: E402
from pitchline.lyrics import LyricsUnavailable, fetch_lrclib  # noqa: E402
from pitchline.server import create_app  # noqa: E402

LRC = "[00:01.00]line one\n[00:03.00]line two\n[00:05.00]\n[00:06.00]\n[00:07.00]line three\n[00:09.00]"


def fake_get(responses):
    def _get(url, timeout=8.0):
        kind = "get" if "/api/get?" in url else "search"
        r = responses[kind]
        if isinstance(r, Exception):
            raise r
        if r == 404:
            raise urllib.error.HTTPError(url, 404, "not found", None, None)
        return r
    return _get


def main():
    # --- LRCLIB lookup rules ---
    other = {"trackName": "Bags", "artistName": "Somebody Else", "duration": 200, "syncedLyrics": LRC}
    right = {"trackName": "Bags", "artistName": "Clairo", "duration": 260, "syncedLyrics": LRC, "plainLyrics": "x"}
    lyr._get = fake_get({"get": 404, "search": [other, right]})
    r = fetch_lrclib("Bags", "Clairo", "Immunity", 260.5)
    check("search picks the right artist", r is not None and r["synced"] and len(r["synced"]) == 6)
    lyr._get = fake_get({"get": 404, "search": [other]})
    check("a same-name song by someone else is not used", fetch_lrclib("Bags", "Clairo", "", 260) is None)
    lyr._get = fake_get({"get": 404, "search": [{"trackName": "Bags of Gold", "artistName": "Clairo", "syncedLyrics": LRC}]})
    check("a different title by the same artist is not used", fetch_lrclib("Bags", "Clairo", "", 260) is None)
    lyr._get = fake_get({"get": 404, "search": [{**right, "artistName": "Clairo & Friends"}]})
    check("a duet listing still counts as the artist", fetch_lrclib("Bags", "Clairo", "", 260) is not None)
    lyr._get = fake_get({"get": 404, "search": [{**right, "trackName": "Bags - Remastered 2021"}]})
    check("a remastered title still matches", fetch_lrclib("Bags", "Clairo", "", 260) is not None)
    lyr._get = fake_get({"get": 404, "search": [{**right, "instrumental": True}]})
    check("instrumental entries are skipped", fetch_lrclib("Bags", "Clairo", "", 260) is None)
    lyr._get = fake_get({"get": urllib.error.URLError("offline"), "search": []})
    check("offline returns nothing by default", fetch_lrclib("Bags", "Clairo") is None)
    try:
        fetch_lrclib("Bags", "Clairo", raise_errors=True)
        check("offline raises when asked", False)
    except LyricsUnavailable:
        check("offline raises when asked", True)

    # --- /api/lyrics endpoint: tidy lines, caching, errors ---
    tmp = Path(tempfile.mkdtemp(prefix="pl-lyrics-test-"))
    calls = []

    def fake_fetch(title, artist, album="", duration=None, raise_errors=False):
        calls.append(title)
        if title == "Offline":
            raise LyricsUnavailable("down")
        if title == "Unknown":
            return None
        return {"synced": lyr.parse_lrc(LRC), "plain": "", "source": "lrclib"}

    server_mod.fetch_lrclib = fake_fetch
    app = create_app(Paths(tmp), ROOT / "web", 8765)
    c = TestClient(app, base_url="http://127.0.0.1:8765")
    r = c.get("/api/lyrics", params={"title": "Bags", "artist": "Clairo", "duration": 260}).json()
    check("lyrics found and timed", r["found"] and r["synced"])
    check("blank lines tidied (one between verses, none at the end)", r["lines"] == ["line one", "line two", "", "line three"], r["lines"])
    c.get("/api/lyrics", params={"title": "Bags", "artist": "Clairo", "duration": 260})
    check("second look-up comes from the cache", calls.count("Bags") == 1, calls)
    r = c.get("/api/lyrics", params={"title": "Unknown", "artist": "X"}).json()
    c.get("/api/lyrics", params={"title": "Unknown", "artist": "X"})
    check("a miss is remembered for a while", not r["found"] and calls.count("Unknown") == 1, calls)
    r = c.get("/api/lyrics", params={"title": "Offline"})
    c.get("/api/lyrics", params={"title": "Offline"})
    check("offline gives a clear error and isn't cached", r.status_code == 503 and "LRCLIB" in r.json()["detail"]
          and calls.count("Offline") == 2, (r.status_code, calls))
    check("title is required", c.get("/api/lyrics", params={"title": " "}).status_code == 400)

    shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{'ALL PASS' if not check.failed else str(check.failed) + ' FAILED'}")
    return 1 if check.failed else 0


if __name__ == "__main__":
    sys.exit(main())
