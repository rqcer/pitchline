"""Lyrics timed to recognised words, and leaked instruments dropped from the melody (wordsync.py).

    PYTHONPATH=backend python tests/wordsync_test.py
"""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from pitchline import wordsync as ws  # noqa: E402

HOP = 0.01
FAILED = []


def check(label, fn):
    try:
        fn()
        print(f"  ok  {label}")
    except AssertionError as e:
        FAILED.append(label)
        print(f"  FAIL {label}: {e}")


def sing(lines_words, starts, gap=0.32):
    """Recognised words for lines sung at `starts` (one word every `gap` seconds)."""
    out = []
    for words, t in zip(lines_words, starts):
        for k, w in enumerate(words):
            out.append({"w": w, "s": round(t + k * gap, 3), "e": round(t + k * gap + 0.25, 3), "c": 0.9})
    return out


VERSE = [["walking", "under", "silver", "lanterns", "tonight"],
         ["counting", "every", "window", "painted", "gold"],
         ["somebody", "whistles", "down", "the", "harbour", "road"],
         ["and", "nobody", "answers", "anymore"]]
CHORUS = [["carry", "me", "over", "the", "river"],
          ["carry", "me", "over", "the", "river"],
          ["hold", "the", "lantern", "higher", "now"]]
SUNG = [4.0, 8.1, 12.3, 16.6, 22.0, 26.0, 30.2, 40.0, 44.1, 48.3]  # verse, chorus, chorus again (part)
LINES_WORDS = VERSE + CHORUS + CHORUS
SUNG = SUNG + [52.2, 56.4, 60.3][:len(LINES_WORDS) - len(SUNG)]


def lrc(times):
    return [{"t": t, "text": " ".join(w)} for w, t in zip(LINES_WORDS, times)]


def starts_of(res):
    return [ln["t"] for ln in res[0]]


def test_exact():
    words = sing(LINES_WORDS, SUNG)
    res = ws.align(lrc([t + 1.5 for t in SUNG]), words, 70)  # LRC 1.5 s late
    assert res, "no result"
    err = np.abs(np.array(starts_of(res)) - SUNG)
    assert err.max() < 0.05, f"max error {err.max():.2f}s"


def test_different_edit():
    words = sing(LINES_WORDS, SUNG)
    res = ws.align(lrc([t - 12.0 for t in SUNG]), words, 70)  # a version with a 12 s shorter intro
    assert res and abs(res[1]["shift"] - 12.0) < 0.6, f"shift {res and res[1]['shift']}"
    err = np.abs(np.array(starts_of(res)) - SUNG)
    assert err.max() < 0.05, f"max error {err.max():.2f}s"


def test_repeated_chorus():
    words = sing(LINES_WORDS, SUNG)
    times = [t + (0.8 if k % 2 else -0.9) for k, t in enumerate(SUNG)]  # LRC a bit off either way
    res = ws.align(lrc(times), words, 70)
    err = np.abs(np.array(starts_of(res)) - SUNG)
    assert err.max() < 0.05, f"chorus lines matched to the wrong repeat (max error {err.max():.2f}s)"


def test_misheard_missing_extra():
    heard = [list(w) for w in LINES_WORDS]
    heard[0][3] = "lantern"          # misheard (close)
    heard[1][2] = "widow"            # misheard
    del heard[2][1]                  # missed a word
    heard[4].insert(2, "yeah")       # ad-lib
    heard[6][1:3] = ["de", "rest"]   # garbled
    words = sing(heard, SUNG)
    res = ws.align(lrc([t + 0.7 for t in SUNG]), words, 70)
    err = np.abs(np.array(starts_of(res)) - SUNG)
    assert err.max() < 0.05, f"max error {err.max():.2f}s"


def test_plain_lyrics():
    words = sing(LINES_WORDS, SUNG)
    plain = ws.plain_lines("\n".join(" ".join(w) for w in LINES_WORDS))
    res = ws.align(plain, words, 70, timed=False)
    err = np.abs(np.array(starts_of(res)) - SUNG)
    assert err.max() < 0.05, f"max error {err.max():.2f}s"


def test_unheard_lines_stay_in_place():
    heard = [w if k not in (2, 3) else [] for k, w in enumerate(LINES_WORDS)]  # two lines not heard
    words = sing(heard, SUNG)
    res = ws.align(lrc([t + 0.6 for t in SUNG]), words, 70)
    s = starts_of(res)
    assert abs(s[2] - SUNG[2]) < 0.2 and abs(s[3] - SUNG[3]) < 0.2, f"unheard lines at {s[2]:.2f}, {s[3]:.2f}"
    assert s == sorted(s), "lines out of order"


def test_gibberish_is_rejected():
    words = sing([["zorp", "blee", "quax"]] * 10, SUNG)
    assert ws.align(lrc(SUNG), words, 70) is None


def test_stray_first_word():
    # The first word of line 1 is also heard 2 s earlier, then a real pause, then the rest of the line.
    words = sing(LINES_WORDS, SUNG)
    words = [w for w in words if not (w["w"] == "counting" and abs(w["s"] - SUNG[1]) < 0.01)]
    words.append({"w": "counting", "s": SUNG[1] - 2.0, "e": SUNG[1] - 1.75, "c": 0.8})
    words.sort(key=lambda w: w["s"])
    voiced = np.zeros(7000, bool)
    for w in words:
        voiced[int(w["s"] / HOP):int(w["e"] / HOP)] = True
    res = ws.align(lrc(SUNG), words, 70, True, voiced, HOP)
    assert abs(starts_of(res)[1] - (SUNG[1] + 0.32 - 0.32)) < 0.4, f"line 1 starts at {starts_of(res)[1]:.2f}"


def test_leaks():
    n = 3000
    midi = np.full(n, np.nan)
    midi[100:400] = 60.0        # sung, near words
    midi[1000:1100] = 72.0      # outside any word or line, quiet: a leaked instrument
    midi[2000:2100] = 64.0      # outside any word or line, loud: a sung "ooh"
    sr = 8000
    t = np.arange(int(n * HOP * sr)) / sr
    audio = np.zeros_like(t)
    loud = lambda a, b, amp: np.put(audio, np.arange(int(a * sr), int(b * sr)), amp * np.sin(2 * np.pi * 220 * t[int(a * sr):int(b * sr)]))
    loud(1.0, 4.0, 0.3)
    loud(10.0, 11.0, 0.01)      # 30 dB quieter
    loud(20.0, 21.0, 0.25)
    words = [{"w": "la", "s": 1.0 + 0.3 * k, "e": 1.25 + 0.3 * k, "c": 0.9} for k in range(10)]
    out, removed = ws.remove_leaks(midi, audio, sr, HOP, words, [])
    assert np.isnan(out[1000:1100]).all(), "quiet leak kept"
    assert not np.isnan(out[2000:2100]).any(), "loud singing removed"
    assert not np.isnan(out[100:400]).any(), "sung notes removed"
    assert abs(removed - 1.0) < 0.05, f"removed {removed}s"


def test_locale_guess():
    es = "que no me digas que te vas " * 5 + "mi amor por la noche en el mar con tu voz"
    en = "you and me in the night all the way to the sea " * 4
    assert ws.guess_locale(es) == "es-ES", ws.guess_locale(es)
    assert ws.guess_locale(en) == "en-US"
    assert ws.guess_locale("") == "en-US"


def test_words_normalised():
    assert ws.norm_word("Dreamin'") == "dreaming"
    assert ws.norm_word("Can’t") == "cant"
    assert ws.norm_word("Corazón,") == "corazon"
    assert ws.tokens("Hey - you / me") == ["hey", "you", "me"]


for name, fn in list(globals().items()):
    if name.startswith("test_"):
        check(name[5:].replace("_", " "), fn)
print("ALL PASS" if not FAILED else f"FAILED: {', '.join(FAILED)}")
sys.exit(1 if FAILED else 0)
