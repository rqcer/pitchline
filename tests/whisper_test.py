"""Whisper anchors (whisper_asr.py and align.merge_anchors): the vocabulary decode, BPE, word grouping,
DTW, singing chunks and how the two recognisers' anchors merge. Fast; no model needed.

    PYTHONPATH=backend python tests/whisper_test.py        # add --slow to transcribe a spoken test
                                                           # phrase with the real model (needs the weights)
"""

import base64
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from pitchline import align, whisper_asr, wordsync  # noqa: E402

FAILED = []


def check(label, fn):
    try:
        fn()
        print(f"  ok  {label}")
    except AssertionError as e:
        FAILED.append(label)
        print(f"  FAIL {label}: {e}")


def tiny_vocab():
    """Every single byte (as in the real file), then a few merges."""
    toks = [bytes([b]) for b in range(256)] + [b" s", b"in", b" sin", b"ing", b" sing", b"\xe2\x99", b" t", b"he",
                                               b" the", b"--"]
    return [(t, r) for r, t in enumerate(toks)]


def test_vocab_file_and_specials():
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "v.tiktoken"
        p.write_bytes(b"".join(base64.b64encode(t) + b" " + str(r).encode() + b"\n" for t, r in tiny_vocab()))
        tok = whisper_asr.Tokenizer(p, len(tiny_vocab()) + 1509 + 100)
    n = len(tiny_vocab())
    assert tok.eot == n and tok.sot == n + 1 and tok.language("en") == n + 2 and tok.language("de") == n + 4
    assert tok.transcribe == n + 103 and tok.no_timestamps == n + 107 and tok.timestamp_begin == n + 108
    # large-v3's real layout: 50,257 text tokens and 51,866 in all
    assert 51866 - 50257 - 1509 == 100


def test_decode_and_encode():
    tok = whisper_asr.Tokenizer(tiny_vocab(), len(tiny_vocab()) + 1609)
    ids = tok.encode(" sing")
    assert ids == [tok.ranks[b" sing"]], ids
    assert tok.encode(" the") == [tok.ranks[b" the"]]
    assert tok.decode(ids + tok.encode(" the") + [tok.eot, tok.timestamp_begin + 5]) == " sing the"
    # a character split over tokens decodes once whole; specials are dropped
    note = "♪".encode()
    assert tok.encode("♪") == [tok.ranks[b"\xe2\x99"], note[2]]
    assert tok.decode(tok.encode("♪")) == "♪"


def test_suppressed_symbols():
    tok = whisper_asr.Tokenizer(tiny_vocab(), len(tiny_vocab()) + 1609)
    sup = set(tok.suppressed())
    assert tok.ranks[b"\xe2\x99"] in sup              # the start of every music-note symbol
    assert tok.ranks[b"--"] in sup and tok.ranks[b"("] in sup
    assert tok.encode(" -")[0] in sup                 # a leading hyphen, but not a letter
    assert tok.ranks[b"a"] not in sup and tok.ranks[b" sing"] not in sup
    assert {tok.transcribe, tok.sot, tok.no_speech} <= sup


def test_word_grouping():
    tok = whisper_asr.Tokenizer(tiny_vocab(), len(tiny_vocab()) + 1609)
    ids = tok.encode(" sing") + [tok.ranks[b"i"], tok.ranks[b"n"], tok.ranks[b"g"]] + tok.encode(" the") + [tok.ranks[b","]]
    words = tok.words(ids)
    assert [w for w, _ in words] == ["singing", "the", ","], words
    assert sum(len(t) for _, t in words) == len(ids)


def test_dtw_follows_the_diagonal():
    # 3 tokens over 9 frames: token k looks at frames 3k..3k+2
    m = np.full((3, 9), 1.0)
    for k in range(3):
        m[k, 3 * k:3 * k + 3] = -1.0
    rows, cols = whisper_asr._dtw(m)
    starts = [int(cols[np.argmax(rows == k)]) for k in range(3)]
    assert starts == [0, 3, 6], starts
    assert rows[-1] == 2 and cols[-1] == 8


def test_chunks_skip_silence_and_cut_long_runs():
    sr = whisper_asr.SR
    rng = np.random.default_rng(0)
    x = np.zeros(80 * sr, np.float32)
    x[10 * sr:14 * sr] = 0.1 * rng.standard_normal(4 * sr)       # a phrase after a 10 s intro
    x[15 * sr:18 * sr] = 0.1 * rng.standard_normal(3 * sr)       # 1 s later: same piece
    x[30 * sr:75 * sr] = 0.1 * rng.standard_normal(45 * sr)      # one 45 s run: cut in two
    x[50 * sr:50 * sr + sr // 5] = 0.0
    spans = whisper_asr.chunks(x)
    assert len(spans) == 3, spans
    assert abs(spans[0][0] - 1000) <= 25 and abs(spans[0][1] - 1800) <= 25, spans
    assert all(e - s <= whisper_asr.WINDOW - 100 for s, e in spans)
    assert spans[1][0] >= 2970 and spans[2][1] >= 7490, spans


def test_merge_anchors():
    A = lambda s, sim=1.0, first=True: {"s": s, "e": s + 0.3, "sim": sim, "first": first}
    apple = [[A(1.0), None, A(3.0), A(5.0, sim=0.75)]]
    whisper = [[A(1.1), A(2.0), A(4.0), A(5.1)]]
    m = align.merge_anchors(apple, whisper)[0]
    assert m[0]["src"] == "both" and m[0]["s"] == 1.0                 # agree: Apple's time
    assert m[1]["src"] == "whisper" and m[1]["pad"] == align.PARAMS["whisper_pad"]
    assert m[2]["src"] == "disagree" and m[2]["s"] == 3.0 and m[2]["e"] == 4.3   # spans both
    assert m[3]["src"] == "whisper" and m[3]["s"] == 5.1              # Apple's was a weak match
    assert align.merge_anchors([[A(1.0)]], [[None]])[0][0] == A(1.0)


def test_whisper_anchors_place_an_unheard_line():
    # Apple heard nothing of line 2; Whisper heard its words. Without the model the anchors time it.
    lines = [{"t": 0.0, "end": 2.0, "text": "one two three"}, {"t": 6.0, "end": 8.0, "text": "four five six"}]
    apple = [{"w": w, "s": s, "e": s + 0.4} for w, s in (("one", 0.2), ("two", 0.8), ("three", 1.4))]
    heard2 = [{"w": w, "s": s, "e": s + 0.4, "c": 0.9} for w, s in (("four", 5.2), ("five", 5.8), ("six", 6.4))]
    alone, _ = align.time_words(lines, apple, duration=10.0, use_model=False)
    both, st = align.time_words(lines, apple, duration=10.0, use_model=False, heard2=heard2)
    assert [w["t"] for w in both[1]["words"]] == [5.2, 5.8, 6.4], both[1]["words"]
    assert alone[1]["words"][0]["t"] >= 5.9
    assert st["whisper"] == {"words": 3, "whisper": 3, "both": 0, "disagree": 0}, st
    assert [w["t"] for w in both[0]["words"]] == [w["t"] for w in alone[0]["words"]]


def test_whisper_words_file():
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        assert wordsync.load_whisper_words(d) is None
        from pitchline.config import write_json_atomic
        write_json_atomic(d / wordsync.WHISPER_FILE, {"version": whisper_asr.VERSION, "words": [{"w": "a", "s": 1, "e": 2}]})
        assert wordsync.whisper_words(d) == [{"w": "a", "s": 1, "e": 2}]       # saved: no model needed
        write_json_atomic(d / wordsync.WHISPER_FILE, {"version": -1, "words": []})
        assert wordsync.load_whisper_words(d) is None


def test_cancel_reaches_the_download():
    # an import cancelled while the 1.6 GB weights download must stop then (it ran to the end before)
    seen, saved = {}, (whisper_asr.is_downloaded, whisper_asr.download, whisper_asr._net)

    def fake_download(progress=None, cancelled=None):
        seen["cancelled"] = cancelled
        raise RuntimeError("offline")
    whisper_asr.is_downloaded, whisper_asr.download, whisper_asr._net = (lambda: False), fake_download, None
    flag = lambda: True  # noqa: E731
    try:
        whisper_asr.transcribe(np.zeros(16000, np.float32), 16000, device="cpu", cancelled=flag)
    except RuntimeError:
        pass
    finally:
        whisper_asr.is_downloaded, whisper_asr.download, whisper_asr._net = saved
    assert seen.get("cancelled") is flag, seen


def slow_real_model():
    import shutil
    import subprocess

    from pitchline.audio_io import read_audio

    if not whisper_asr.is_downloaded() or not shutil.which("say"):
        print("  skip slow test (no model or no `say`)")
        return
    with tempfile.TemporaryDirectory() as tmp:
        aiff = Path(tmp) / "x.aiff"
        subprocess.run(["say", "-o", str(aiff), "the silver lanterns are glowing over the harbour"], check=True)
        audio, sr = read_audio(aiff)
        words = whisper_asr.transcribe(audio, sr)
        got = [wordsync.norm_word(w["w"]) for w in words]
        assert got[:4] == ["the", "silver", "lanterns", "are"], got
        ts = [w["s"] for w in words]
        assert ts == sorted(ts) and ts[-1] > 0.5 * audio.shape[1] / sr, ts


for name, fn in list(globals().items()):
    if name.startswith("test_"):
        check(name[5:].replace("_", " "), fn)
if "--slow" in sys.argv:
    whisper_asr.configure(Path.home() / "Library" / "Application Support" / "Pitchline" / "data" / "models")
    check("real model on a spoken phrase", slow_real_model)
print("ALL PASS" if not FAILED else f"FAILED: {', '.join(FAILED)}")
sys.exit(1 if FAILED else 0)
