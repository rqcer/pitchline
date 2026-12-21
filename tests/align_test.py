"""Word-by-word lyric timing (align.py): text normalisation, the line contract, interpolation and
the aligner itself on a made-up emission table. Fast; no model needed.

    PYTHONPATH=backend python tests/align_test.py          # add --slow to run the real model on a
                                                           # spoken test phrase (needs the weights)
"""

import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from pitchline import align, wordsync  # noqa: E402

FAILED = []


def check(label, fn):
    try:
        fn()
        print(f"  ok  {label}")
    except AssertionError as e:
        FAILED.append(label)
        print(f"  FAIL {label}: {e}")


def test_speakable():
    sp = align.speakable
    assert sp("Don’t") == "don't", sp("Don’t")
    assert sp("'cause") == "cause" and sp("dreamin'") == "dreamin"
    assert sp("Corazón,") == "corazon" and sp("Straße") == "strasse"
    assert sp("(Yeah!)") == "yeah"
    assert sp("rock-and-roll") == "rockandroll"
    assert sp("21") == "twentyone" and sp("1999") == "nineteenninetynine"
    assert sp("2nd") == "second" and sp("90s") == "nineties" and sp("&") == "and"
    assert sp("—") == "" and sp("…") == "" and sp("愛") == ""


def test_numbers():
    assert align.say_number(7) == "seven"
    assert align.say_number(40) == "forty"
    assert align.say_number(105) == "one hundred five"
    assert align.say_number(2005) == "two thousand five"
    assert align.say_number(1905) == "nineteen oh five"


def test_tokens_and_brackets():
    toks = align.line_tokens("  I want you (want you)  — oh ")
    assert toks == ["I", "want", "you", "(want", "you)", "—", "oh"]
    assert align.bracketed(toks) == [False, False, False, True, True, False, False]
    assert align.bracketed(["(oh)", "yeah"]) == [True, False]


def heard(lines_words, starts, gap=0.4):
    out = []
    for words, t in zip(lines_words, starts):
        for k, w in enumerate(words):
            out.append({"w": w, "s": round(t + k * gap, 3), "e": round(t + k * gap + 0.3, 3), "c": 0.9})
    return out


TEXT = ["Walking under silver lanterns", "Counting every window (window)", "21 roads — and home"]
STARTS = [2.0, 6.0, 10.0]


def lines_for(starts):
    return [{"t": t, "end": t + 2.5, "text": x} for x, t in zip(TEXT, starts)]


def test_contract_without_model():
    words = heard([x.split() for x in ["walking under silver lanterns", "counting every window"]], STARTS)
    out, st = align.time_words(lines_for(STARTS), words, duration=20.0, use_model=False)
    assert st["engine"] == "anchors" and st["tokens"] == sum(len(x.split()) for x in TEXT)
    flat = []
    for ln, text in zip(out, TEXT):
        assert len(ln["words"]) == len(text.split()), "one entry per whitespace token"
        for w in ln["words"]:
            assert set(w) == {"t", "e", "c"} and w["e"] >= w["t"] and 0 <= w["c"] <= 1, w
        flat += ln["words"]
        assert ln["t"] <= ln["words"][0]["t"] + 1e-6
    assert all(a["t"] <= b["t"] for a, b in zip(flat, flat[1:])), "words in order"
    # heard words keep the recogniser's times
    assert abs(out[0]["words"][2]["t"] - 2.8) < 1e-6 and out[0]["words"][2]["c"] >= 0.6
    # the unheard last line is spread over its own time, by syllables
    third = out[2]["words"]
    assert 10.0 - 1e-6 <= third[0]["t"] < third[1]["t"] < third[3]["t"] <= 12.5, third
    assert all(w["c"] < 0.6 for w in third)


def test_interpolation_snaps_to_notes():
    lines = [{"t": 1.0, "end": 4.0, "text": "one two three four"}]
    words = heard([["one"]], [1.0]) + [{"w": "four", "s": 3.5, "e": 3.8, "c": 0.9}]
    # "two" and "three" share 1.3..3.5 (by syllables: 1.3 and 2.4), then move onto the notes nearby
    notes = [{"s": 1.0, "e": 1.3}, {"s": 1.45, "e": 2.4}, {"s": 2.6, "e": 3.3}, {"s": 3.5, "e": 3.9}]
    out, _ = align.time_words(lines, words, notes=notes, duration=10.0, use_model=False)
    w = out[0]["words"]
    assert abs(w[1]["t"] - 1.45) < 1e-6 and abs(w[2]["t"] - 2.6) < 1e-6, w
    assert w[1]["c"] == 0.3 and abs(w[1]["e"] - 2.6) < 1e-6


def fake_emissions(text_words, onsets, T=600):
    """An emission table where each word's letters spike one frame apart from its onset."""
    lp = np.full((T, len(align.LABELS)), -12.0)
    lp[:, 0] = -0.05
    for word, t in zip(text_words, onsets):
        f = int(round(t / align.FRAME))
        for k, ch in enumerate(align.speakable(word)):
            lp[f + 2 * k, align._INDEX[ch]] = -0.05
            lp[f + 2 * k, 0] = -6.0
    return lp


def test_force_align_finds_words():
    text = "silver lanterns over the harbour"
    onsets = [1.0, 2.0, 3.1, 3.6, 4.4]
    lines = [{"t": 1.5, "end": 5.5, "text": text}]   # line timing a bit late: the aligner fixes it
    lp = fake_emissions(text.split(), onsets)
    out, st = align.time_words(lines, [], logp=lp, duration=12.0)
    assert st["engine"] == "mms_fa" and st["aligned"] == 5, st
    got = [w["t"] for w in out[0]["words"]]
    assert np.max(np.abs(np.array(got) - (np.array(onsets) + align.LATENCY))) < 0.03, got
    assert abs(out[0]["t"] - got[0]) < 1e-6


def test_force_align_skips_unsung_word():
    text = "silver lanterns glowing over the harbour"
    sung = ["silver", "lanterns", "over", "the", "harbour"]          # "glowing" isn't sung
    onsets = [1.0, 2.0, 3.1, 3.6, 4.4]
    lines = [{"t": 1.0, "end": 5.0, "text": text}]
    out, st = align.time_words(lines, [], logp=fake_emissions(sung, onsets), duration=12.0)
    w = out[0]["words"]
    assert w[2]["c"] < 0.6, (st, w[2])                 # placed in its gap, but marked unsure
    assert w[1]["t"] < w[2]["t"] <= w[3]["t"], w
    assert abs(w[3]["t"] - (3.1 + align.LATENCY)) < 0.03


def test_lrc_time_as_second_window():
    # wordsync moved the line 4 s late (a wrong recogniser match); LRCLIB's own time is right
    text = "silver lanterns over the harbour"
    onsets = [1.0, 2.0, 3.1, 3.6, 4.4]
    lp = fake_emissions(text.split(), onsets, T=900)
    lp[lp == -0.05] = -2.5                               # faint letters: the window matters
    lp[:, 0] = np.maximum(lp[:, 0], -0.05)
    lines = [{"t": 5.0, "end": 9.0, "text": text}, {"t": 15.0, "end": 16.0, "text": "end"}]
    without, _ = align.time_words(lines, [], logp=lp, duration=18.0, params={"slack_unheard": 1.0, "realign": False})
    found, _ = align.time_words(lines, [], logp=lp, duration=18.0, params={"slack_unheard": 1.0, "realign": False}, alt_t=[1.1, 15.0])
    err = lambda out: max(abs(w["t"] - (t + align.LATENCY)) for w, t in zip(out[0]["words"], onsets))
    assert err(found) < 0.03 and err(found) < err(without), (err(found), err(without))


def test_skipped_words_realigned_in_their_gap():
    # "under" has letters too weak to beat skipping it, but its gap is known: it lands there
    text = "walking under silver"
    lp = fake_emissions(["walking", "silver"], [1.0, 3.0])
    for k, ch in enumerate("under"):
        lp[100 + 2 * k, align._INDEX[ch]] = -7.0     # a faint "under" at 2.0 s
    lines = [{"t": 1.0, "end": 4.0, "text": text}]
    out, st = align.time_words(lines, [], logp=lp, duration=10.0)
    assert abs(out[0]["words"][1]["t"] - (2.0 + align.LATENCY)) < 0.03, out[0]["words"]
    off, _ = align.time_words(lines, [], logp=lp, duration=10.0, params={"realign": False})
    assert off[0]["words"][1]["c"] < 0.3, "without the second pass it's interpolated"


def test_short_word_lasts_min_word():
    # "a" spikes one frame before "lantern" starts: the old aligner lit "a" for 20 ms
    text = "a lantern glows"
    lp = fake_emissions(text.split(), [1.0, 1.02, 2.0])
    lines = [{"t": 1.0, "end": 3.0, "text": text}]
    out, _ = align.time_words(lines, [], logp=lp, duration=10.0)
    w = out[0]["words"]
    assert w[1]["t"] - w[0]["t"] >= align.PARAMS["min_word"] - 1e-6, w
    assert abs(w[2]["t"] - (2.0 + align.LATENCY)) < 0.03, w
    old, _ = align.time_words(lines, [], logp=lp, duration=10.0, params={"min_word": 0.0})
    assert old[0]["words"][1]["t"] - old[0]["words"][0]["t"] < 0.06, "without it the first word flashes"


def test_long_words_keep_their_letters():
    # min_word only adds filler after words with fewer letters than it has frames
    lp = fake_emissions(["walking", "silver"], [1.0, 1.4])
    out, _ = align.time_words([{"t": 1.0, "end": 3.0, "text": "walking silver"}], [], logp=lp, duration=10.0)
    assert [round(w["t"] - align.LATENCY, 2) for w in out[0]["words"]] == [1.0, 1.4], out[0]["words"]


def test_squeezed_run_borrows_from_neighbours():
    # "walking" ends on a strong final letter at 2.8 s (a held note), so the faint "under silver"
    # (at 1.6 and 2.2 s) are left out and have 0.2 s before "lanterns": aligned again together
    # with their neighbours they get their own places instead of being crammed into the sliver.
    text = "walking under silver lanterns"
    lp = fake_emissions(["walkin", "lanterns"], [1.0, 3.0])
    lp[140, align._INDEX["g"]], lp[140, 0] = -0.05, -6.0
    for word, f in (("under", 80), ("silver", 110)):
        for k, ch in enumerate(word):
            lp[f + 2 * k, align._INDEX[ch]] = -7.0
    lines = [{"t": 1.0, "end": 4.0, "text": text}]
    out, _ = align.time_words(lines, [], logp=lp, duration=10.0)
    w = out[0]["words"]
    assert abs(w[1]["t"] - (1.6 + align.LATENCY)) < 0.06 and abs(w[2]["t"] - (2.2 + align.LATENCY)) < 0.06, w
    assert abs(w[3]["t"] - (3.0 + align.LATENCY)) < 0.03, w
    old, _ = align.time_words(lines, [], logp=lp, duration=10.0, params={"realign_borrow": False})
    assert old[0]["words"][2]["t"] > 2.75, "without borrowing they're crammed after the held word"


def test_refit_finds_unheard_line_near_lrc_time():
    # LRCLIB is 0.5 s early throughout; wordsync put the one unheard line (4) 3 s late, onto a
    # backing-vocal echo of its words. The heard lines show LRCLIB's offset, so line 4 is looked
    # for again at its LRCLIB time + 0.5 s; a recognised word matched onto the echo is ignored.
    texts = ["amber skies fall", "brittle winter glass", "copper river runs",
             "distant engines hum", "every lantern burns", "frozen harbour lights"]
    starts = [1.0, 6.0, 11.0, 16.0, 21.0, 28.0]
    lp = np.full((1700, len(align.LABELS)), -12.0)
    lp[:, 0] = -0.05

    def sing(word, t, strength):
        f = int(round(t / align.FRAME))
        for k, ch in enumerate(align.speakable(word)):
            lp[f + 2 * k, align._INDEX[ch]] = strength
            lp[f + 2 * k, 0] = -6.0

    for text, t in zip(texts, starts):
        for q, w in enumerate(text.split()):
            sing(w, t + 0.7 * q, -2.5 if text == texts[4] else -0.05)
    for q, w in enumerate(texts[4].split()):
        sing(w, 24.0 + 0.7 * q, -2.0)                     # the echo, a little clearer
    words = heard([x.split() for k, x in enumerate(texts) if k != 4], [t for k, t in enumerate(starts) if k != 4], gap=0.7)
    words.append({"w": "every", "s": 24.0, "e": 24.3, "c": 0.9})   # matched onto the echo
    words.sort(key=lambda w: w["s"])
    lines = [{"t": t, "end": t + 2.0, "text": x} for x, t in zip(texts, starts)]
    lines[4] = {"t": 24.0, "end": 26.0, "text": texts[4]}
    alt = [t - 0.5 for t in starts]
    err = lambda out: max(abs(w["t"] - (starts[4] + 0.7 * q + align.LATENCY)) for q, w in enumerate(out[4]["words"]))
    found, st = align.time_words(lines, words, logp=lp, duration=34.0, alt_t=alt)
    assert abs(st["refit"]["offset"] - (0.5 + align.LATENCY)) < 0.011 and st["refit"]["relined"] == 1, st
    assert err(found) < 0.03, (err(found), found[4]["words"])
    without, _ = align.time_words(lines, words, logp=lp, duration=34.0, alt_t=alt, params={"refit": False})
    assert err(without) > 1.0, err(without)
    # without LRCLIB's times the lines' own (re-timed) times are no reference unless asked
    _, st = align.time_words(lines, words, logp=lp, duration=34.0)
    assert "refit" not in st, st


def test_stray_recognised_word_keeps_aligned_words():
    # The aligner can't find "alpha"; the recogniser's "alpha" was matched after the other words.
    # Used where the aligner found nothing, it must not push the aligned words out of place.
    text = "alpha bravo charlie delta"
    lp = fake_emissions(["bravo", "charlie", "delta"], [2.0, 3.0, 4.0])
    lines = [{"t": 1.0, "end": 5.0, "text": text}]
    out, _ = align.time_words(lines, [{"w": "alpha", "s": 4.6, "e": 4.9, "c": 0.9}], logp=lp, duration=10.0,
                              params={"realign": False})   # (the gap pass would find it a place)
    w = out[0]["words"]
    for q, t in ((1, 2.0), (2, 3.0), (3, 4.0)):
        assert abs(w[q]["t"] - (t + align.LATENCY)) < 0.03, w
    assert w[0]["t"] < w[1]["t"] and w[0]["c"] < 0.6, w


def test_download_checks_fingerprint():
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "weights.bin"
        src.write_bytes(b"not really weights")
        dest = Path(tmp) / "out" / "model.pt"
        spec = {"url": src.as_uri(), "sha256": "0" * 64, "size": src.stat().st_size, "dest": str(dest)}
        try:
            align.download(spec=spec)
            raise AssertionError("a damaged download was accepted")
        except RuntimeError:
            pass
        assert not dest.exists() and not dest.with_name("model.pt.part").exists()
        import hashlib
        spec["sha256"] = hashlib.sha256(src.read_bytes()).hexdigest()
        assert align.download(spec=spec) == dest and dest.read_bytes() == src.read_bytes()


def test_update_word_times():
    with tempfile.TemporaryDirectory() as tmp:
        words = heard([x.split() for x in ["walking under silver lanterns", "counting every window"]], STARTS)
        wordsync.save_words(tmp, words, "en-US")
        analysis = {"hop": 0.01, "duration": 20.0, "lines": lines_for(STARTS), "notes": [],
                    "ref": {"cents": [0] * 2000}, "sync": {"version": wordsync.SYNC_VERSION}}
        out = wordsync.update_word_times(tmp, analysis, use_model=False)
        assert out is not None and all(len(ln["words"]) == len(ln["text"].split()) for ln in out["lines"])
        assert out["sync"]["word_timing"]["version"] == align.VERSION
        assert wordsync.update_word_times(tmp, out, use_model=False) is None, "done once"
        out["sync"]["word_timing"]["version"] = align.VERSION - 1     # timed by an older aligner
        assert wordsync.update_word_times(tmp, out, use_model=False) is not None, "re-run for a new version"


def slow_real_model():
    """Speak a phrase with `say`, align it with the real model, check the words come out in order
    at plausible times."""
    import shutil
    import subprocess

    from pitchline.audio_io import read_audio

    if not align.is_downloaded() or not shutil.which("say"):
        print("  skip slow test (no model or no `say`)")
        return
    with tempfile.TemporaryDirectory() as tmp:
        aiff = Path(tmp) / "x.aiff"
        subprocess.run(["say", "-o", str(aiff), "the silver lanterns are glowing over the harbour"], check=True)
        audio, sr = read_audio(aiff)
        dur = audio.shape[1] / sr
        lines = [{"t": 0.0, "end": dur, "text": "The silver lanterns are glowing over the harbour"}]
        out, st = align.time_words(lines, [], audio, sr, duration=dur)
        ts = [w["t"] for w in out[0]["words"]]
        assert st["engine"] == "mms_fa" and st["aligned"] == 8, st
        assert ts == sorted(ts) and ts[0] < 0.4 and ts[-1] > 0.5 * dur, ts


def _earlier_run(starts, text=TEXT):
    """Lines as an earlier run left them: line times and a word every 0.5 s."""
    out = []
    for x, t in zip(text, starts):
        toks = x.split()
        out.append({"t": t, "end": t + 0.5 * len(toks), "text": x,
                    "words": [{"t": t + 0.5 * i, "e": t + 0.5 * i + 0.4, "c": 0.7} for i in range(len(toks))]})
    return out


RECOVER_TEXT = ["Walking under silver lanterns", "Counting every window tonight", "Harbour bells ring softly now"]


def test_recover_moves_a_misplaced_line():
    # The recognisers hear the middle line 4 s before where the earlier run left it.
    said = [x.lower().split() for x in RECOVER_TEXT]
    true = [2.0, 6.0, 12.0]
    words = heard(said, true)
    lines = _earlier_run([2.0, 10.0, 12.0], RECOVER_TEXT)
    moved, rows = align.recover_lines(lines, words, words, alt_t=[2.0, 6.0, 12.0])
    assert [k for k, _ in moved] == [1] and abs(moved[0][1] + 4.0) < 0.3, moved
    assert abs(lines[1]["t"] - 6.0) < 0.3 and abs(lines[1]["words"][0]["t"] - 6.0) < 0.3, lines[1]
    assert lines[0]["end"] <= lines[1]["t"] + 1e-6 and 0 in rows and 1 in rows, rows.keys()   # the one before is cut back
    assert lines[0]["t"] == 2.0 and lines[2]["t"] == 12.0   # the lines that were right stay


def test_recover_leaves_right_lines_and_fixed_lines():
    said = [x.lower().split() for x in RECOVER_TEXT]
    words = heard(said, [2.0, 6.0, 12.0])
    right = _earlier_run([2.0, 6.0, 12.0], RECOVER_TEXT)
    assert align.recover_lines(right, words, words)[0] == []
    late = _earlier_run([2.0, 10.0, 12.0], RECOVER_TEXT)
    assert align.recover_lines(late, words, words, fixed={1})[0] == [] and late[1]["t"] == 10.0
    assert align.recover_lines(late, words, words, params={"recover": False})[0] == []
    first = [{k: v for k, v in ln.items() if k != "words"} for ln in late]   # no earlier word times
    assert align.recover_lines(first, words, words)[0] == []
    one = [{"t": 2.0, "end": 4.0, "text": RECOVER_TEXT[0], "words": late[0]["words"]}]   # one vote is not enough
    assert align.recover_lines(one, [{"w": "walking", "s": 9.0, "e": 9.3}], None)[0] == []


def test_time_words_recovers_and_keeps_fixed():
    said = [x.lower().split() for x in RECOVER_TEXT]
    words = heard(said, [2.0, 6.0, 12.0])
    late = _earlier_run([2.0, 10.0, 12.0], RECOVER_TEXT)
    out, st = align.time_words(late, words, duration=20.0, use_model=False, heard2=words)
    assert st["recovered"] == [[1, -4.0]] or [k for k, _ in st["recovered"]] == [1], st
    assert abs(out[1]["words"][0]["t"] - 6.0) < 0.5, out[1]["words"][0]
    out, st = align.time_words(late, words, duration=20.0, use_model=False, heard2=words, fixed={1})
    assert "recovered" not in st and out[1]["words"][0]["t"] >= 9.0, st


def test_fixed_lines_from_lyric_fixes():
    from pitchline import lyricfix

    lines = _earlier_run([2.0, 10.0, 12.0], RECOVER_TEXT)
    with tempfile.TemporaryDirectory() as tmp:
        assert wordsync._fixed_lines(Path(tmp), lines) == set()
        lyricfix.save(tmp, {"v": 1, "lines": {"1": {"h": lyricfix.text_hash(lines[1]["text"]), "shift": 0.2},
                                              "2": {"h": "00000000", "shift": 0.2}}})   # line 2 was reworded
        assert wordsync._fixed_lines(Path(tmp), lines) == {1}
    lines[0]["fx"] = 1
    with tempfile.TemporaryDirectory() as tmp:
        assert wordsync._fixed_lines(Path(tmp), lines) == {0}


for name, fn in list(globals().items()):
    if name.startswith("test_"):
        check(name[5:].replace("_", " "), fn)
if "--slow" in sys.argv:
    align.configure(Path.home() / "Library" / "Application Support" / "Pitchline" / "data" / "models")
    check("real model on a spoken phrase", slow_real_model)
print("ALL PASS" if not FAILED else f"FAILED: {', '.join(FAILED)}")
sys.exit(1 if FAILED else 0)
