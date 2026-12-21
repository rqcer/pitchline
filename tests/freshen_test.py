"""freshen.py: which songs are brought up to date, and that a song edited meanwhile is left alone.
The heavy steps (melody re-trace, word alignment) are stubbed; this checks the bookkeeping."""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from pitchline import ANALYSIS_VERSION, align, freshen, pipeline, wordsync  # noqa: E402
from pitchline.pitch import MELODY_VERSION  # noqa: E402


def analysis(mel=MELODY_VERSION, wt=align.VERSION, version=ANALYSIS_VERSION, texts=("a b", "c d e")):
    return {"version": version, "melody": {"version": mel},
            "sync": {"word_timing": {"version": wt}},
            "lines": [{"t": 1.0 + 3 * i, "end": 3.0 + 3 * i, "text": t,
                       "words": [{"t": 1.0 + 3 * i + j * 0.5, "e": 1.4 + 3 * i + j * 0.5, "c": 0.9}
                                 for j in range(len(t.split()))]} for i, t in enumerate(texts)]}


class Store:
    def __init__(self, root: Path, songs: dict):
        self.root = root
        for sid, a in songs.items():
            d = root / sid
            d.mkdir(parents=True)
            (d / "song.json").write_text(json.dumps({"id": sid, "status": "ready"}))
            (d / "analysis.json").write_text(json.dumps(a))
        self.updates = []

    def list(self):
        return [json.loads((d / "song.json").read_text()) for d in sorted(self.root.iterdir())]

    def dir(self, sid):
        return self.root / sid

    def analysis(self, sid):
        return json.loads((self.root / sid / "analysis.json").read_text())

    def update(self, sid, **fields):
        self.updates.append(sid)


class Jobs:
    def __init__(self, busy_polls=0):
        self.busy = busy_polls

    def active(self):
        if self.busy:
            self.busy -= 1
            return [{"status": "running"}]
        return []


def test_stale():
    assert freshen.stale(analysis()) == (False, False)
    assert freshen.stale(analysis(wt=align.VERSION - 1)) == (False, True)
    assert freshen.stale(analysis(mel=MELODY_VERSION - 1)) == (True, False)
    assert freshen.stale(analysis(mel=MELODY_VERSION - 1, version=ANALYSIS_VERSION - 1)) == (False, False)
    assert freshen.stale(analysis(wt=align.VERSION - 1, texts=())) == (False, False)  # no lyrics
    assert freshen.stale(None) == (False, False)


def test_run_updates_only_stale_and_skips_edited():
    calls = {"mel": [], "words": []}

    def fake_refresh(song_dir, a, device="auto"):
        calls["mel"].append(Path(song_dir).name)
        a = json.loads(json.dumps(a))
        a["melody"]["version"] = MELODY_VERSION
        return a

    def fake_words(song_dir, a, device="auto", force=False, **kw):
        name = Path(song_dir).name
        calls["words"].append((name, force))
        a = json.loads(json.dumps(a))
        a["sync"]["word_timing"]["version"] = align.VERSION
        for ln in a["lines"]:
            for w in ln["words"]:
                w["t"] += 0.05
        if name == "edited":  # the user edits this song's lyrics while it is being updated
            b = json.loads((Path(song_dir) / "analysis.json").read_text())
            b["lines"][0]["text"] = "a b changed"
            (Path(song_dir) / "analysis.json").write_text(json.dumps(b))
        return a

    orig = (pipeline.refresh_melody, wordsync.update_word_times)
    pipeline.refresh_melody, wordsync.update_word_times = fake_refresh, fake_words
    try:
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp), {
                "current": analysis(),
                "words": analysis(wt=align.VERSION - 1),
                "melody": analysis(mel=MELODY_VERSION - 1),
                "old": analysis(mel=MELODY_VERSION - 1, version=ANALYSIS_VERSION - 1),
                "edited": analysis(wt=align.VERSION - 1),
            })
            n = freshen.run(store, Jobs(busy_polls=2), {}, delay=0, poll=0)
            assert n == 2, n
            assert sorted(store.updates) == ["melody", "words"]
            assert calls["mel"] == ["melody"]
            assert sorted(calls["words"]) == [("edited", False), ("melody", True), ("words", False)]
            assert freshen.stale(store.analysis("words")) == (False, False)
            assert store.analysis("words")["lines"][0]["words"][0]["t"] == 1.05
            assert freshen.stale(store.analysis("melody")) == (False, False)
            assert store.analysis("edited")["lines"][0]["text"] == "a b changed"  # the edit wins
            assert freshen.stale(store.analysis("edited")) == (False, True)  # retried next start
            assert store.analysis("old")["melody"]["version"] == MELODY_VERSION - 1  # left to "Update"
            assert freshen.run(store, Jobs(), {}, delay=0, poll=0) == 1  # the edited one, next start
            assert freshen.stale(store.analysis("edited")) == (False, False)
    finally:
        pipeline.refresh_melody, wordsync.update_word_times = orig


def test_hand_fixes_survive():
    from pitchline import lyricfix

    def fake_words(song_dir, a, device="auto", force=False, **kw):
        a = json.loads(json.dumps(a))
        a["sync"]["word_timing"]["version"] = align.VERSION
        return a

    orig = wordsync.update_word_times
    wordsync.update_word_times = fake_words
    try:
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp), {"s": analysis(wt=align.VERSION - 1)})
            a = store.analysis("s")
            lyricfix.edit(store.dir("s"), a, 1, word=1, t=4.7)
            (store.dir("s") / "analysis.json").write_text(json.dumps(a))
            assert freshen.run(store, Jobs(), {}, delay=0, poll=0) == 1
            w = store.analysis("s")["lines"][1]["words"][1]
            assert w["t"] == 4.7 and w.get("f") == 1, w
    finally:
        wordsync.update_word_times = orig


if __name__ == "__main__":
    test_stale()
    test_run_updates_only_stale_and_skips_edited()
    test_hand_fixes_survive()
    print("freshen tests passed")
