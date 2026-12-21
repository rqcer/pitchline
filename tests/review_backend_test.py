"""Regression tests for the morning review: hand word fixes survive a library "Update", the background
freshen never writes over a lyrics shift or a re-analysis made while it worked, and the profile's
"where it shows" example comes from a take that has it (it crashed the profile before)."""
import json
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from pitchline import ANALYSIS_VERSION, align, freshen, lyricfix, pipeline, profile, songs  # noqa: E402
from pitchline.config import Paths, Settings, write_json_atomic  # noqa: E402
from pitchline.pitch import MELODY_VERSION  # noqa: E402

DATA = Path("/private/tmp/claude-501/s/697996921715/scratchpad/testdata")
WORDS = Path("/private/tmp/claude-501/s/697996921715/scratchpad/review-data")  # songs with word times


def asgi(app, method, path, body=None):
    """One request to the app in-process (the app's Python has no httpx for TestClient)."""
    import asyncio

    async def go():
        raw = json.dumps(body).encode() if body is not None else b""
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
                 "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
                 "headers": [(b"host", b"127.0.0.1"), (b"x-pitchline", b"1"), (b"content-type", b"application/json")],
                 "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 80)}
        out, sent = {"body": b""}, []

        async def receive():
            if not sent:
                sent.append(1)
                return {"type": "http.request", "body": raw, "more_body": False}
            await asyncio.sleep(60)

        async def send(msg):
            if msg["type"] == "http.response.start":
                out["status"] = msg["status"]
            elif msg["type"] == "http.response.body":
                out["body"] += msg.get("body", b"")
        await app(scope, receive, send)
        return out["status"], json.loads(out["body"] or b"null")
    return asyncio.run(go())


def analysis(mel=MELODY_VERSION):
    return {"version": ANALYSIS_VERSION, "melody": {"version": mel}, "created": 100.0, "duration": 9.0,
            "key": {"name": "C major"}, "tempo": 100, "range": None, "separation": {"model": "test"},
            "sync": {"word_timing": {"version": align.VERSION}}, "lyrics": {"source": "lrclib"},
            "lines": [{"t": 1.0 + 3 * i, "end": 3.0 + 3 * i, "text": t,
                       "words": [{"t": 1.0 + 3 * i + j * 0.5, "e": 1.4 + 3 * i + j * 0.5, "c": 0.9}
                                 for j in range(len(t.split()))]} for i, t in enumerate(("a b", "c d e"))]}


def test_update_keeps_hand_fixes():
    orig = pipeline.analyze
    with tempfile.TemporaryDirectory() as tmp:
        paths = Paths(Path(tmp) / "data")
        sd = paths.songs / "song1"
        sd.mkdir(parents=True)
        (sd / "src.wav").write_bytes(b"x")
        write_json_atomic(sd / "song.json", {"id": "song1", "status": "ready", "source": {"kind": "upload", "path": str(sd / "src.wav")}})
        a = analysis()
        lyricfix.edit(sd, a, 1, word=1, t=4.9)  # a hand fix, as PUT /wordfix saves it
        write_json_atomic(sd / "analysis.json", a)

        def fake_analyze(source, out_dir, meta=None, **kw):  # the real one's tail: pipeline.py analyze()
            out = Path(out_dir)
            fresh = analysis()
            lyricfix.apply(out, fresh)
            write_json_atomic(out / "analysis.json", fresh)
            return fresh
        pipeline.analyze = fake_analyze
        store = songs.SongStore(paths)
        jobs = songs.JobQueue(store, Settings(paths.data / "settings.json"))
        try:
            job = jobs.submit("song1")
            assert job["update"]
            for _ in range(200):
                if jobs.get(job["id"])["status"] not in ("queued", "running"):
                    break
                time.sleep(0.02)
            assert jobs.get(job["id"])["status"] == "done", jobs.get(job["id"])
            w = store.analysis("song1")["lines"][1]["words"][1]
            assert w["t"] == 4.9 and w.get("f") == 1, w
        finally:
            jobs.stop()
            pipeline.analyze = orig
    print("  ok  a library Update keeps the song's hand word fixes")


def test_freshen_leaves_songs_changed_meanwhile():
    class Jobs:
        def active(self):
            return []

    def run_with_edit(edit):
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp) / "data")
            sd = paths.songs / "song2"
            sd.mkdir(parents=True)
            write_json_atomic(sd / "song.json", {"id": "song2", "status": "ready"})
            write_json_atomic(sd / "analysis.json", analysis(mel=MELODY_VERSION - 1))
            store = songs.SongStore(paths)
            started, edited = threading.Event(), threading.Event()

            def slow(song_dir, a, device="auto"):
                started.set()
                edited.wait(5)
                return {**a, "melody": {"version": MELODY_VERSION}}
            orig = freshen.freshen_song
            freshen.freshen_song = slow
            try:
                th = threading.Thread(target=freshen.run, args=(store, Jobs(), {}), kwargs={"delay": 0})
                th.start()
                started.wait(5)
                b = store.analysis("song2")
                edit(b)
                write_json_atomic(sd / "analysis.json", b)
                edited.set()
                th.join(5)
            finally:
                freshen.freshen_song = orig
            return store.analysis("song2"), b

    def shift(b):  # "Shift all lines by" in the lyrics editor: same texts, new times
        for ln in b["lines"]:
            ln["t"] += 1.5
            for w in ln["words"]:
                w["t"] += 1.5
                w["e"] += 1.5
    got, want = run_with_edit(shift)
    assert got == want, "freshen wrote over a lyrics shift made while it worked"

    def reanalysed(b):  # a re-analysis swapped in (songs.py _swap_in)
        b["created"] = 200.0
        b["notes"] = [{"s": 1.0, "e": 2.0, "p": 60.0, "n": "C4"}]
    got, want = run_with_edit(reanalysed)
    assert got == want, "freshen wrote over a re-analysis finished while it worked"
    print("  ok  freshen leaves a song whose lyrics were shifted or which was re-analysed meanwhile")


def test_no_model_word_times_are_stale():
    a = analysis()
    assert freshen.stale(a) == (False, False)
    a["sync"]["word_timing"]["engine"] = "mms_fa"
    assert freshen.stale(a) == (False, False)
    a["sync"]["word_timing"]["engine"] = "anchors"  # Save lyrics' instant times, model pass never landed
    assert freshen.stale(a) == (False, True)
    print("  ok  word times left on the no-model fallback are picked up by freshen")


def test_worst_line_example_take_has_it():
    old = {"song_id": "s", "created": 1.0, "id": "old", "notes": [{"line": 3}]}
    new = {"song_id": "s", "created": 2.0, "id": "new", "notes": [{"line": 5}]}
    fn = lambda t: profile._accum((nt["line"], 10.0 if nt["line"] == 3 else 1.0) for nt in t["notes"])  # noqa: E731
    t, line, _ = profile._worst_line([old, new], fn)
    assert line == 3 and t["id"] == "old", (t["id"], line)  # the latest take never sang line 3
    if not DATA.exists():
        print("  ok  the worst line's example take has it (skip real-take check: no scratch test data)")
        return
    sid = "yt_wuicF70MKYU"  # one song sung three times: its third take crashed the profile (IndexError)
    with tempfile.TemporaryDirectory() as tmp:
        td = Path(tmp)
        (td / "songs" / sid).mkdir(parents=True)
        shutil.copy(DATA / "songs" / sid / "analysis.json", td / "songs" / sid / "analysis.json")
        shutil.copy(DATA / "songs" / sid / "song.json", td / "songs" / sid / "song.json")
        shutil.copytree(DATA / "takes" / sid, td / "takes" / sid)
        takes = sorted((td / "takes" / sid).glob("*.json"), key=lambda p: json.loads(p.read_text())["created"])
        p = profile.build_profile(td, {"octave_flexible": True, "vocal_range": {"low": 46, "high": 71}}, focus=takes[-1].stem)
        assert p["counts"]["takes"] == len(takes) and p.get("progress"), p["counts"]
    print("  ok  the worst line's example take has it; one song sung 3 times builds a profile")


def test_save_lyrics_retimes_fixed_lines_with_the_model():
    """Save lyrics (unchanged) after a hand fix: the background model pass must reach the fixed line too.
    The model stands in as the no-model timing + 0.25 s, so this needs no GPU."""
    sid = "yt_iGN4AKW_X-0"
    if not (WORDS / "songs" / sid).exists():
        print("  skip save-lyrics check (no scratch review data)")
        return
    from pitchline import server, takefix, wordsync
    saved = (freshen.run, takefix.run, wordsync.update_word_times)
    real = wordsync.update_word_times

    def model(song_dir, a, use_model=True, device="auto", force=False, **kw):
        out = real(song_dir, a, use_model=False, device=device, force=force, **kw)
        if use_model and out:
            for ln in out["lines"]:
                for w in ln.get("words") or []:
                    w["t"], w["e"] = round(w["t"] + 0.25, 3), round(w["e"] + 0.25, 3)
        return out
    freshen.run = takefix.run = lambda *a, **k: 0
    wordsync.update_word_times = model
    try:
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            shutil.copytree(WORDS / "songs" / sid, td / "songs" / sid, ignore=shutil.ignore_patterns("*.flac"))
            app = server.create_app(Paths(td), Path(__file__).resolve().parents[1] / "web", 8790)
            lines = asgi(app, "GET", f"/api/songs/{sid}")[1]["analysis"]["lines"]
            li = next(i for i, ln in enumerate(lines) if len(ln.get("words") or []) >= 4)
            pin = round(lines[li]["words"][1]["t"] + 0.3, 3)
            st, r = asgi(app, "PUT", f"/api/songs/{sid}/wordfix", {"line": li, "word": 1, "t": pin})
            assert st == 200, st
            lrc = "\n".join(f"[{int(ln['t'] // 60):02d}:{ln['t'] % 60:05.2f}] {ln['text']}" for ln in r["lines"])
            st, r = asgi(app, "PUT", f"/api/songs/{sid}/lyrics", {"lrc": lrc, "offset": 0})
            assert st == 200, st
            fx0 = json.loads((td / "songs" / sid / "lyric_fixes.json").read_text())["lines"][str(li)]["auto"]
            for _ in range(100):  # align_words runs on a thread
                time.sleep(0.05)
                fx = json.loads((td / "songs" / sid / "lyric_fixes.json").read_text())["lines"][str(li)]["auto"]
                if fx != fx0:
                    break
            assert all(abs(b[0] - (a[0] + 0.25)) < 0.002 for a, b in zip(fx0, fx)), "fixed line kept the no-model times"
            w = json.loads((td / "songs" / sid / "analysis.json").read_text())["lines"][li]["words"]
            assert w[1]["t"] == pin and w[1].get("f") == 1, w[1]
    finally:
        freshen.run, takefix.run, wordsync.update_word_times = saved
    print("  ok  after Save lyrics the model's times reach hand-fixed lines too (the pin stays)")


def test_update_swaps_in_whisper_words():
    # A library "Update" made words_whisper.json from the new vocals in .update/; it must reach the song
    with tempfile.TemporaryDirectory() as tmp:
        song = Path(tmp)
        staging = song / ".update"
        staging.mkdir()
        (song / "words_whisper.json").write_text("old")
        (staging / "words_whisper.json").write_text("new")
        (staging / "analysis.json").write_text("{}")
        songs.JobQueue._swap_in(song, staging)
        assert (song / "words_whisper.json").read_text() == "new"
        assert not staging.exists()
    print("  ok  a re-analysis keeps the Whisper words made from its new vocals")


if __name__ == "__main__":
    test_update_keeps_hand_fixes()
    test_freshen_leaves_songs_changed_meanwhile()
    test_no_model_word_times_are_stale()
    test_worst_line_example_take_has_it()
    test_save_lyrics_retimes_fixed_lines_with_the_model()
    test_update_swaps_in_whisper_words()
    print("review backend tests passed")
