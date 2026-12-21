"""Offline integration tests. Exercise the CLI boundary, job queue and HTTP API, without an account."""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient

from pitchline import pipeline, youtube
from pitchline.config import Paths
from pitchline.server import create_app

VID = "Abcdef12_-3"
URL = f"https://youtu.be/{VID}?si=abc&list=123"
CANONICAL = f"https://www.youtube.com/watch?v={VID}"
H = {"X-Pitchline": "1"}

CLI = r'''#!/usr/bin/env python3
import json, sys, time
from pathlib import Path

args = sys.argv[1:]
root = Path(__file__).parent
with (root / "calls").open("a") as output:
    print(json.dumps(args), file=output)
assert args[-2] == "--"
assert "--ignore-config" in args and "--no-plugin-dirs" in args
record = {"id": "Abcdef12_-3", "title": "Band - Song (Official Video)", "channel": "Band", "duration": 211}
if args[-1].startswith("ytsearch8:"):
    assert "--flat-playlist" in args and "--skip-download" in args
    print(json.dumps(record))
    for extra in ({"id": "oops"}, {"duration": 1800}, {"live_status": "is_live"}, {"duration": None}):
        print(json.dumps({**record, **extra}))
    sys.exit(0)
assert "--no-playlist" in args and "--no-simulate" in args
assert "bestaudio" in args[args.index("--format") + 1]
assert args[args.index("--output") + 1] == "source.%(ext)s"
mode = (root / "mode").read_text()
Path("source.webm.part").write_bytes(b"partial")
print("PL: 50.0%", flush=True)
if mode == "block":
    time.sleep(10)
if mode == "private":
    print("ERROR: Private video. Sign in. https://private.invalid/?token=secret", file=sys.stderr)
    sys.exit(1)
if mode == "filtered":
    sys.exit(0)
if mode == "long":
    record["duration"] = 1201
if mode != "missing":
    Path("source.webm.part").rename("source.webm")
print(json.dumps(record))
'''


def analysis(src, dest, meta, **kwargs):
    assert Path(src).read_bytes() == b"partial"
    return {"duration": 210.7, "key": {"name": "E major"}, "tempo": 110, "range": None,
            "lines": [], "separation": {"model": "htdemucs"}}


class ImportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        cli = self.root / "yt-dlp"
        cli.write_text(CLI)
        cli.chmod(0o755)
        self.mode = self.root / "mode"
        self.mode.write_text("normal")
        self.paths = Paths(self.root / "data")
        self.enterContext(patch.dict(os.environ, PITCHLINE_YTDLP=str(cli)))
        self.engine = self.enterContext(patch.object(pipeline, "analyze", side_effect=analysis))
        self.enterContext(patch.object(youtube, "find_ffmpeg", return_value="/test/ffmpeg"))
        self.client = self.start()

    def start(self):
        self.app = create_app(self.paths, ROOT / "web", 8765)
        return self.enterContext(TestClient(self.app, base_url="http://127.0.0.1:8765"))

    def add(self, url=URL, meta=None):
        return self.client.post("/api/songs/youtube", json={"url": url, "meta": meta}, headers=H)

    def wait(self, status="ready", song_id="yt_" + VID, *, progress=None):
        until = time.monotonic() + 6
        while time.monotonic() < until:
            data = self.client.get("/api/songs/" + song_id).json()
            if data.get("status") == status and (progress is None or data.get("job", {}).get("progress") == progress):
                return data
            time.sleep(0.04)
        self.fail(f"Expected {status}, got {data}")

    def calls(self):
        return [json.loads(s) for s in (self.root / "calls").read_text().splitlines()]

    def test_link_validation_and_request_guard(self):
        for link in [URL, CANONICAL + "&list=abc", f"music.youtube.com/watch?v={VID}",
                     f"https://m.youtube.com/shorts/{VID}", f"https://www.youtube-nocookie.com/embed/{VID}"]:
            self.assertEqual(youtube.video_id(link), VID)
        for link in ["", "--exec=foo", "ytsearch:foo", "file:///etc/passwd", "http://localhost",
                     "https://youtube.com/playlist?list=123", f"https://youtu.be.evil/{VID}",
                     f"https://secret@youtu.be/{VID}", f"https://youtu.be/{VID}/extra", CANONICAL + "&v=abc"]:
            self.assertEqual(self.add(link).status_code, 400)
        self.assertEqual(self.client.post("/api/songs/youtube", json={"url": URL}).status_code, 403)
        self.assertFalse((self.root / "calls").exists())

    def test_search_does_not_import(self):
        r = self.client.post("/api/youtube/search", json={"q": "a song; $(echo example)"}, headers=H)
        self.assertEqual([item["id"] for item in r.json()["results"]], [VID])
        self.assertEqual(self.calls()[0][-1], "ytsearch8:a song; $(echo example)")
        self.assertEqual(self.app.state.store.list(), [])
        for q in ["", "  ", "https://example.com", "a" * 201]:
            self.assertEqual(self.client.post("/api/youtube/search", json={"q": q}, headers=H).status_code, 400)

    def test_import_reuse_and_removal(self):
        self.assertEqual(self.add().status_code, 200)
        song = self.wait()
        self.assertNotIn("source", song)
        self.assertEqual((song["title"], song["artists"], song["duration"]), ("Song", ["Band"], 210.7))
        self.assertEqual(self.calls()[0][-1], CANONICAL)
        self.assertTrue(self.add(CANONICAL).json()["duplicate"])
        path = "/api/songs/" + song["id"]
        self.client.post(path + "/reanalyze", headers=H)
        self.wait()
        self.assertEqual(self.engine.call_count, 2)
        self.assertEqual(len(self.calls()), 1)
        folder = self.paths.song_dir(song["id"])
        self.assertTrue((folder / "youtube.webm").is_file())
        self.client.delete(path, headers=H)
        self.assertFalse(folder.exists())

    def test_spotify_tags_and_no_replacement(self):
        meta = {"spotify_id": "abcdef012345", "artists": ["Singer"], "title": "Studio recording",
                "image": "https://i.scdn.co/cover", "duration": 123}
        self.add(meta=meta)
        song = self.wait(song_id="sp_" + meta["spotify_id"])
        for k in ("title", "artists", "spotify_id", "image"):
            self.assertEqual(song[k], meta[k])
        self.assertEqual(song["duration"], 210.7)
        self.assertEqual(self.add(URL.replace(VID, "another_123"), meta).status_code, 409)
        self.assertEqual(len(self.calls()), 1)

    def test_cancel_then_retry(self):
        self.mode.write_text("block")
        self.add()
        job = self.wait("processing", progress=0.075)["job"]
        self.assertEqual(job["stage"], "download")
        self.client.delete("/api/jobs/" + job["id"], headers=H)
        self.wait("cancelled")
        self.assertFalse(list(self.paths.songs.rglob("*.part")))
        self.mode.write_text("normal")
        self.client.post("/api/songs/yt_" + VID + "/reanalyze", headers=H)
        self.wait()
        self.assertEqual(self.engine.call_count, 1)

    def test_shutdown_and_resume(self):
        self.mode.write_text("block")
        self.add()
        self.wait("processing", progress=0.075)
        self.app.state.jobs.stop()
        self.assertFalse(list(self.paths.songs.rglob("*.part")))
        self.mode.write_text("normal")
        self.client = self.start()
        self.wait()
        self.assertEqual(len(self.calls()), 2)

    def test_remove_mid_download(self):
        self.mode.write_text("block")
        self.add()
        job = self.wait("processing", progress=0.075)["job"]
        self.client.delete("/api/songs/" + job["song_id"], headers=H)
        self.app.state.jobs.stop()
        self.assertFalse(self.paths.song_dir(job["song_id"]).exists())
        self.assertFalse(self.app.state.jobs.active())
        self.engine.assert_not_called()

    def test_existing_local_song_is_protected(self):
        sid = "abcdef012345"
        source = {"kind": "local", "path": "/local/song.wav"}
        self.app.state.store.save({"id": "sp_" + sid, "status": "ready", "title": "Mine", "source": source})
        self.assertEqual(self.add(meta={"spotify_id": sid}).status_code, 409)
        self.assertEqual(self.app.state.store.get("sp_" + sid)["source"], source)
        self.assertFalse((self.root / "calls").exists())

    def test_failed_imports_leave_no_partial_files(self):
        with patch("pitchline.songs.log.error"):
            for mode in ("private", "filtered", "missing", "long"):
                self.mode.write_text(mode)
                self.assertEqual(self.add().status_code, 200)
                error = self.wait("error")["error"]
                if mode == "private":
                    self.assertIn("sign-in", error)
                    self.assertNotIn("secret", error)
                self.assertFalse(list(self.paths.songs.rglob("*.part")))
                self.assertFalse(list(self.paths.songs.rglob("*.webm")))
        self.engine.assert_not_called()

    def test_no_dependency(self):
        with patch.dict(os.environ, PITCHLINE_YTDLP="/missing/yt-dlp"):
            self.assertEqual(self.add().status_code, 503)
            self.assertEqual(self.app.state.store.list(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
