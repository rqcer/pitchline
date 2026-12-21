"""Time lyrics to the singing using word timings from macOS's on-device speech recognition.

The separated vocal track is transcribed on this Mac (Speech framework; see native/pitchline-asr.swift).
The lyric words are then lined up with the recognised words (dynamic programming that tolerates
misheard, missing and extra words), and each lyric line starts where its first word is sung.
The same word timings show where someone is really singing, which removes instrument sounds that
leaked into the vocal track from the melody.

Nothing is downloaded: if the Mac has no speech model for the song's language, or recognition
isn't available, Pitchline keeps the old timing.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

SYNC_VERSION = 1
HELPER = "pitchline-asr"
WORDS_FILE = "words.json"
WHISPER_FILE = "words_whisper.json"   # Whisper's words (whisper_asr.py), next to Apple's
_BACKEND = Path(__file__).resolve().parent.parent
_SOURCE = _BACKEND / "native" / "pitchline-asr.swift"
_data_dir: Path | None = None


def configure(data_dir: str | Path) -> None:
    """Where to build the helper if the app didn't ship with one (the app's data folder)."""
    global _data_dir
    _data_dir = Path(data_dir)


# ---- the on-device speech helper -------------------------------------------------------------

def helper_path() -> Path | None:
    """The compiled helper: shipped with the app (backend/bin), or built once into the data folder."""
    if sys.platform != "darwin":  # Apple's Speech framework: macOS only (elsewhere Whisper times the words)
        return None
    bundled = _BACKEND / "bin" / HELPER
    if bundled.is_file() and os.access(bundled, os.X_OK):
        return bundled
    if _data_dir is None:
        return None
    built = _data_dir / "bin" / HELPER
    fresh = built.is_file() and (not _SOURCE.exists() or built.stat().st_mtime >= _SOURCE.stat().st_mtime)
    if fresh and os.access(built, os.X_OK):
        return built
    swiftc = shutil.which("swiftc") or ("/usr/bin/swiftc" if Path("/usr/bin/swiftc").exists() else None)
    if not swiftc or not _SOURCE.exists():
        return None
    built.parent.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run([swiftc, "-O", "-parse-as-library", "-target", f"{platform.machine()}-apple-macos26.0",
                        "-o", str(built), str(_SOURCE)], check=True, capture_output=True, timeout=600)
        return built
    except (subprocess.SubprocessError, OSError) as e:
        log.warning("could not build the speech helper: %s", e)
        return None


_STOPWORDS = {
    "en-US": "the and you i to a my me it in that is your on we all be for so this",
    "es-ES": "que de la el y en no me lo los se por un una mi tu con para es te",
    "fr-FR": "je de la le et les un une tu que pas des est en mon moi ne qui",
    "de-DE": "ich und die der das nicht du ein mich mir ist zu es wir sie dich",
    "pt-BR": "que eu de não você e o a me meu com um uma do da se é pra",
    "it-IT": "che di non e il la mi ti un una per sono io tu ma con è",
}


def guess_locale(text: str) -> str:
    """The song's language from its lyrics (by common words); English when unsure or no lyrics."""
    toks = [norm_word(w) for w in re.split(r"\s+", (text or "").lower()) if w]
    if len(toks) < 20:
        return "en-US"
    counts = {loc: sum(t in set(words.split()) for t in toks) for loc, words in _STOPWORDS.items()}
    best = max(counts, key=counts.get)
    return best if counts[best] >= 1.3 * counts["en-US"] and counts[best] >= 8 else "en-US"


def transcribe(vocals_path: str | Path, locale: str = "en-US", timeout: float = 300.0) -> list[dict] | None:
    """Word timings [{w, s, e, c}] for a vocal track, or None when on-device recognition can't run."""
    exe = helper_path()
    if exe is None:
        return None
    try:
        res = subprocess.run([str(exe), "--locale", locale, str(vocals_path)], capture_output=True,
                             text=True, timeout=timeout)
    except (subprocess.SubprocessError, OSError) as e:
        log.warning("speech helper failed: %s", e)
        return None
    if res.returncode != 0:
        log.info("speech helper: %s", (res.stderr or "").strip()[:200])
        return None
    try:
        raw = json.loads(res.stdout).get("words", [])
    except ValueError:
        return None
    out = []
    for w in raw:
        # One run can hold more than one word: share its time evenly.
        parts = [p for p in re.split(r"\s+", str(w.get("w", ""))) if p]
        s, e = float(w["s"]), float(w["e"])
        for k, p in enumerate(parts):
            out.append({"w": p, "s": round(s + (e - s) * k / len(parts), 3),
                        "e": round(s + (e - s) * (k + 1) / len(parts), 3), "c": w.get("c")})
    return out


def load_words(song_dir: str | Path, locale: str | None = None) -> list[dict] | None:
    p = Path(song_dir) / WORDS_FILE
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    if d.get("version") != SYNC_VERSION or (locale and d.get("locale") != locale):
        return None
    return d.get("words")


def save_words(song_dir: str | Path, words: list[dict], locale: str) -> None:
    from .config import write_json_atomic
    write_json_atomic(Path(song_dir) / WORDS_FILE, {"version": SYNC_VERSION, "locale": locale, "words": words})


def load_whisper_words(song_dir: str | Path) -> list[dict] | None:
    from . import whisper_asr
    try:
        d = json.loads((Path(song_dir) / WHISPER_FILE).read_text())
    except (OSError, ValueError):
        return None
    return d.get("words") if d.get("version") == whisper_asr.VERSION else None


def whisper_words(song_dir: str | Path, audio: np.ndarray | None = None, sr: int | None = None,
                  locale: str = "en-US", device: str = "auto", cancelled=None, fresh: bool = False) -> list[dict] | None:
    """Whisper's words for a song's vocals [{w, s, e, c}]: words_whisper.json, made and saved when
    missing (a few seconds to half a minute; the weights are downloaded once first). None when Whisper
    can't run (offline before the download, out of memory): word timing then uses Apple's words alone.
    fresh: transcribe even if saved (the vocals were just separated again)."""
    from . import whisper_asr
    from .config import write_json_atomic

    d = Path(song_dir)
    words = None if fresh else load_whisper_words(d)
    if words is not None:
        return words
    try:
        if audio is None:
            from .audio_io import read_audio
            audio, sr = read_audio(d / "vocals.flac")
        words = whisper_asr.transcribe(audio, sr, locale, device, cancelled=cancelled)
    except Exception as exc:  # noqa: BLE001 - Apple's words still time the lyrics
        from .errors import Cancelled
        if isinstance(exc, Cancelled):
            raise
        log.warning("Whisper unavailable, timing words from Apple's recogniser alone: %s", exc)
        return None
    write_json_atomic(d / WHISPER_FILE, {"version": whisper_asr.VERSION, "model": whisper_asr.MODEL["file"],
                                         "locale": locale, "words": words})
    return words


# ---- lining lyrics up with the recognised words ----------------------------------------------

# Ad-libs and backing lines: a lyric line that is all in brackets ("(Yeah)") or only an interjection
# or two ("Yeah", "Uh, hey"). Same rule as isAdlib in web/js/analysis.js.
_INTERJECTIONS = {"yeah", "yea", "yeh", "yah", "ya", "yuh", "uh", "huh", "hey", "ay", "ayy", "ayo", "yo",
                  "woo", "whoo", "ha", "haha", "mhm", "uh-huh", "mm-hmm", "skrrt", "brr"}


def is_adlib(text: str) -> bool:
    t = str(text or "").strip()
    if not t:
        return False
    outside = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", t).lower().replace("\u2019", "").replace("'", "")
    words = re.findall(r"[^\W_]+(?:-[^\W_]+)*", outside)
    if not words:
        return True
    return len(words) <= 2 and all(w in _INTERJECTIONS for w in words)


def norm_word(w: str) -> str:
    w = w.replace("’", "'").replace("‘", "'").lower()
    w = re.sub(r"in'$", "ing", w)            # dreamin' -> dreaming
    w = unicodedata.normalize("NFKD", w)
    w = "".join(ch for ch in w if not unicodedata.combining(ch))
    return re.sub(r"[^\w]", "", w)


def tokens(text: str) -> list[str]:
    return [t for t in (norm_word(p) for p in re.split(r"[\s\-–—/]+", text)) if t]


@lru_cache(maxsize=200_000)
def similarity(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if min(len(a), len(b)) >= 3 and (a.startswith(b) or b.startswith(a)):
        return 0.85
    r = SequenceMatcher(None, a, b).ratio()
    return r if r >= 0.72 else 0.0


def _dp(lyr: list[str], expect: list[float] | None, words: list[dict], shift: float) -> list[tuple[int, int, float]]:
    """Best in-order alignment of lyric tokens to recognised words: [(lyric i, word j, similarity)].

    Extra recognised words (ad-libs, mishearings) and unrecognised lyric words cost a little. With
    expected times (synced lyrics), a match far from where the line was timed costs more, so a
    repeated chorus is matched to the right repeat.
    """
    m, n = len(lyr), len(words)
    gap_l, gap_w, mismatch = 0.3, 0.2, -0.6
    wt = np.array([w["s"] for w in words])
    wn = [norm_word(w["w"]) for w in words]
    S = np.full((m + 1, n + 1), -1e9)
    P = np.zeros((m + 1, n + 1), dtype=np.int8)  # 1 diagonal, 2 skip a lyric word, 3 skip a heard word
    S[0, :] = 0.0                                # heard words before the first lyric are free
    for i in range(1, m + 1):
        S[i, 0] = S[i - 1, 0] - gap_l
        P[i, 0] = 2
        a = lyr[i - 1]
        bonus = 0.25 if len(a) >= 4 else 0.0     # short words ("i", "the") are weak evidence
        if expect is not None:
            prior = -0.12 * np.maximum(0.0, np.abs(wt - (expect[i - 1] + shift)) - 4.0)
        else:
            prior = np.zeros(n)
        prev, cur = S[i - 1], S[i]
        for j in range(1, n + 1):
            sim = similarity(a, wn[j - 1])
            diag = prev[j - 1] + ((1.0 + bonus) * sim + prior[j - 1] if sim > 0 else mismatch)
            up = prev[j] - gap_l
            left = cur[j - 1] - gap_w
            if diag >= up and diag >= left:
                cur[j], P[i, j] = diag, 1
            elif up >= left:
                cur[j], P[i, j] = up, 2
            else:
                cur[j], P[i, j] = left, 3
    j, i = int(np.argmax(S[m])), m               # heard words after the last lyric are free
    pairs = []
    while i > 0 and j > 0:
        p = P[i, j]
        if p == 1:
            sim = similarity(lyr[i - 1], wn[j - 1])
            if sim > 0:
                pairs.append((i - 1, j - 1, sim))
            i, j = i - 1, j - 1
        elif p == 2:
            i -= 1
        else:
            j -= 1
    return pairs[::-1]


def _silence_run(voiced: np.ndarray, t0: float, t1: float, hop: float) -> float:
    """Longest stretch without singing between t0 and t1 (seconds)."""
    seg = voiced[max(0, int(t0 / hop)):max(0, int(t1 / hop))]
    best = cur = 0
    for v in seg:
        cur = 0 if v else cur + 1
        best = max(best, cur)
    return best * hop


def _onset_near(voiced: np.ndarray, t: float, hop: float, window: float = 0.8) -> float | None:
    """The nearest start of singing (after a 0.25 s pause) within ±window of t."""
    a, b = max(1, int((t - window) / hop)), min(len(voiced), int((t + window) / hop))
    quiet = int(0.25 / hop)
    best = None
    for i in range(a, b):
        if voiced[i] and not voiced[max(0, i - quiet):i].any():
            if best is None or abs(i * hop - t) < abs(best - t):
                best = i * hop
    return best


def align(lines: list[dict], words: list[dict], duration: float, timed: bool = True,
          voiced: np.ndarray | None = None, hop: float = 0.01) -> tuple[list[dict], dict] | None:
    """Re-time lyric lines [{t?, text}] to recognised words.

    Returns (lines with t/end/text, stats), or None when too few words match to trust it (then the
    caller keeps the old timing). `timed` says whether the lines' t values mean anything (synced
    lyrics) or not (plain lyrics); `voiced` (singing per frame) helps place lines nobody heard.
    """
    text_lines = [ln for ln in lines if ln.get("text")]
    if not text_lines or not words:
        return None
    lyr, owner, expect = [], [], []
    for k, ln in enumerate(text_lines):
        toks = tokens(ln["text"])
        t0 = float(ln.get("t", 0.0))
        t1 = float(text_lines[k + 1]["t"]) if timed and k + 1 < len(text_lines) else t0 + 0.4 * max(1, len(toks))
        for q, tok in enumerate(toks):
            lyr.append(tok)
            owner.append(k)
            expect.append(t0 + (t1 - t0) * 0.85 * q / max(1, len(toks)))
    if len(lyr) < 4:
        return None
    # Pass 1 (no time prior) finds the overall shift, e.g. a different edit of the song; pass 2 uses it.
    shift = 0.0
    if timed:
        # Measured on line-opening words, whose expected time is exactly the line's time.
        opening = {i for i in range(len(owner)) if i == 0 or owner[i] != owner[i - 1]}
        loose = [(i, j, s) for i, j, s in _dp(lyr, None, words, 0.0) if s >= 0.85]
        strong = [words[j]["s"] - expect[i] for i, j, s in loose if i in opening]
        if len(strong) < 5:
            strong = [words[j]["s"] - expect[i] for i, j, s in loose if len(lyr[i]) >= 3]
        if len(strong) >= 5:
            shift = float(np.median(strong))
    pairs = [(i, j, s) for i, j, s in _dp(lyr, expect if timed else None, words, shift) if s >= 0.72]
    if len(pairs) < 8 or len(pairs) / len(lyr) < 0.25:
        return None
    keep = []
    for i, j, s in pairs:  # drop a match that runs backwards in time
        if keep and words[j]["s"] < words[keep[-1][1]]["s"] - 0.05:
            continue
        keep.append((i, j, s))
    dur = min(0.6, max(0.15, float(np.median([w["e"] - w["s"] for w in words]))))
    first_tok, count = {}, {}
    for i, k in enumerate(owner):
        first_tok.setdefault(k, i)
        count[k] = count.get(k, 0) + 1
    by_line: dict[int, list[tuple[int, int, float]]] = {}
    for i, j, s in keep:
        by_line.setdefault(owner[i], []).append((i, j, s))
    if voiced is not None:
        # A first word heard well before the rest of its line, with a real pause in between, is the
        # same word sung somewhere else: start the line at its second word instead.
        for k, ms in by_line.items():
            if len(ms) >= 2:
                w0, w1 = words[ms[0][1]], words[ms[1][1]]
                if w1["s"] - w0["e"] >= 1.0 and _silence_run(voiced, w0["e"], w1["s"], hop) >= 0.5:
                    by_line[k] = ms[1:]
    n_lines = len(text_lines)
    starts: list[float | None] = [None] * n_lines
    ends: list[float | None] = [None] * n_lines
    for k, ms in by_line.items():
        i0, j0, _ = ms[0]
        starts[k] = words[j0]["s"] - (i0 - first_tok[k]) * dur  # words of the line sung before the first heard one
        i1, j1, _ = ms[-1]
        ends[k] = words[j1]["e"] + (first_tok[k] + count[k] - 1 - i1) * dur
    heard = [k for k in range(n_lines) if starts[k] is not None]
    if len(heard) < max(2, 0.4 * n_lines):
        return None
    # Lines nobody heard sit between their neighbours, spaced as the original timing had them (or
    # by word count), then move onto a start of singing if one is close by.
    old = [float(ln.get("t", 0.0)) + shift for ln in text_lines]
    for k in range(n_lines):
        if starts[k] is not None:
            continue
        a = max((q for q in heard if q < k), default=None)
        b = min((q for q in heard if q > k), default=None)
        if a is not None and b is not None:
            if timed and old[b] > old[a]:
                f = (old[k] - old[a]) / (old[b] - old[a])
            else:
                f = sum(count.get(q, 1) for q in range(a, k)) / max(1, sum(count.get(q, 1) for q in range(a, b)))
            t = starts[a] + f * (starts[b] - starts[a])
        elif a is not None:
            t = starts[a] + (old[k] - old[a]) if timed else (ends[a] or starts[a]) + 0.5 + 2.0 * (k - a - 1)
        else:
            t = starts[b] - (old[b] - old[k]) if timed else starts[b] - 2.0 * (b - k)
        if voiced is not None:
            snap = _onset_near(voiced, t, hop)
            if snap is not None:
                t = snap
        starts[k] = t
    out = []
    prev = -1.0
    for k, ln in enumerate(text_lines):
        t = max(0.0, float(starts[k]), prev + 0.3)
        nxt = min([s for s in starts[k + 1:] if s is not None] + [duration])
        # A line nobody heard may last until the next one (we don't know when it ends).
        end = ends[k] + 0.25 if ends[k] is not None else min(nxt - 0.1, t + 12.0)
        end = min(max(end, t + 0.5), max(t + 0.5, nxt))
        out.append({"t": round(t, 3), "end": round(end, 3), "text": ln["text"]})
        prev = t
    stats = {"matched": len(keep), "of": len(lyr), "lines_heard": len(heard), "lines": n_lines,
             "shift": round(shift, 2)}
    return out, stats


def plain_lines(plain: str) -> list[dict]:
    """Untimed lyrics (one line per row) in the shape align() takes."""
    return [{"t": 0.0, "text": row.strip()} for row in (plain or "").splitlines() if row.strip()]


# ---- where someone is singing ------------------------------------------------------------------

def sung_mask(words: list[dict], lines: list[dict], n: int, hop: float) -> np.ndarray:
    """Frames where singing is plausible: around recognised words and inside lyric lines."""
    mask = np.zeros(n, dtype=bool)
    for w in words:
        a, b = int(max(0.0, w["s"] - 0.3) / hop), int((w["e"] + 0.4) / hop) + 1
        mask[a:min(n, b)] = True
    for ln in lines:
        a, b = int(max(0.0, ln["t"] - 0.25) / hop), int((ln.get("end", ln["t"] + 2.0) + 0.3) / hop) + 1
        mask[a:min(n, b)] = True
    return mask


def remove_leaks(midi: np.ndarray, vocals_mono: np.ndarray, sr: int, hop: float, words: list[dict],
                 lines: list[dict], drop_db: float = 18.0) -> tuple[np.ndarray, float]:
    """Unvoice melody stretches that are away from every heard word and lyric line AND much quieter
    than the singing: instruments (or reverb) leaking into the vocal track. Louder stretches stay;
    they are usually real singing the recogniser didn't catch (a held note, an "ooh").

    18 dB (was 12, tuned on Demucs stems): on RoFormer stems the 12-18 dB band outside the lyrics was
    mostly real quiet singing (6 songs: 10.4 s, sung in tune 80% of the time in the user's takes vs a
    57% baseline), while below 18 dB it looks like bleed (42% in tune; the instrumental louder at the
    melody's harmonics)."""
    from .audio_io import frame_rms_db

    n = len(midi)
    voiced = ~np.isnan(midi)
    mask = sung_mask(words, lines, n, hop)
    db = np.full(n, -120.0, dtype=np.float32)
    lev = frame_rms_db(vocals_mono, sr, hop_s=hop)
    db[:min(n, len(lev))] = lev[:n]
    inside = voiced & mask
    if inside.sum() < 50:
        return midi, 0.0
    sung = float(np.median(db[inside]))
    out = midi.copy()
    removed = 0
    i = 0
    while i < n:
        if voiced[i] and not mask[i]:
            j = i
            while j < n and voiced[j] and not mask[j]:
                j += 1
            if float(np.median(db[i:j])) < sung - drop_db:
                out[i:j] = np.nan
                removed += j - i
            i = j
        else:
            i += 1
    return out, removed * hop


# ---- songs analysed before word sync existed ---------------------------------------------------

def _raw_lines(analysis: dict) -> list[dict]:
    """The lyric lines with the timing they came with (LRCLIB's), before any shifting."""
    info = analysis.get("lyrics") or {}
    lines = [ln for ln in (analysis.get("lines") or []) if ln.get("text")]
    raw = info.get("raw")
    if isinstance(raw, list) and len(raw) == len(lines) and raw:
        if isinstance(raw[0], dict):
            return [{"t": float(r["t"]), "text": r.get("text", ln["text"])} for r, ln in zip(raw, lines)]
        return [{"t": float(r), "text": ln["text"]} for r, ln in zip(raw, lines)]
    off = float(info.get("offset") or 0.0)
    return [{"t": max(0.0, ln["t"] - off), "text": ln["text"]} for ln in lines]


def resync(song_dir: str | Path, analysis: dict) -> dict | None:
    """Bring an older song up to date: time its lyrics to the recognised words and remove leaked
    instruments from its melody. Returns the updated analysis, or None if nothing needed doing."""
    if (analysis.get("sync") or {}).get("version") == SYNC_VERSION:
        return None
    d = Path(song_dir)
    vocals_path = d / "vocals.flac"
    if not vocals_path.exists():
        return None
    info = dict(analysis.get("lyrics") or {})
    lines = [ln for ln in (analysis.get("lines") or []) if ln.get("text")]
    plain = info.get("plain") or "\n".join(ln["text"] for ln in lines)
    locale = guess_locale(plain)
    words = load_words(d, locale)
    if words is None:
        words = transcribe(vocals_path, locale, timeout=60.0)  # runs while the song opens: keep it short
        if words is None:
            analysis["sync"] = {"version": SYNC_VERSION, "engine": None}
            return analysis
        save_words(d, words, locale)
    hop = float(analysis.get("hop", 0.01))
    cents = np.asarray(analysis["ref"]["cents"], dtype=float)
    midi = np.where(cents > 0, cents / 100.0, np.nan)
    voiced = ~np.isnan(midi)
    duration = float(analysis.get("duration") or len(cents) * hop)
    res = None
    if info.get("source") != "manual" and not info.get("manual"):
        if lines:
            res = align(_raw_lines(analysis), words, duration, True, voiced, hop)
        elif plain:
            res = align(plain_lines(plain), words, duration, False, voiced, hop)
    if res:
        new_lines, stats = res
        info.setdefault("raw", [{"t": r["t"], "text": r["text"]} for r in _raw_lines(analysis)] if lines else [])
        info.update(offset=0.0, timing="words")
        analysis["lines"] = new_lines
        analysis["lyrics"] = info
        lines = new_lines
    else:
        stats = {}
    from .audio_io import read_audio
    audio, sr = read_audio(vocals_path)
    gated, removed = remove_leaks(midi, audio.mean(axis=0), sr, hop, words, lines)
    if removed > 0:
        from .notes import group_phrases, melody_range, segment_notes
        notes = segment_notes(gated, float(analysis.get("tuning_cents") or 0.0))
        analysis["notes"] = notes
        analysis["phrases"] = group_phrases(notes)
        analysis["range"] = melody_range(notes)
        analysis["ref"]["cents"] = np.where(np.isnan(gated), 0, np.round(gated * 100)).astype(np.int32).tolist()
    analysis["sync"] = {"version": SYNC_VERSION, "engine": "apple-speech", "locale": locale, "words": len(words),
                        **stats, "leaks_removed_s": round(removed, 2)}
    return analysis


# ---- word-by-word timing for songs analysed before it existed ------------------------------------

def lrc_times(analysis: dict, lines: list[dict]) -> list[float] | None:
    """Each line's own LRCLIB time, moved by the overall shift word sync found: a second opinion on
    where a line is, for lines the recogniser moved (None when the lines weren't re-timed by words)."""
    info = analysis.get("lyrics") or {}
    raw = info.get("raw")
    if info.get("timing") != "words" or not isinstance(raw, list):
        return None
    raw = [r for r in raw if not isinstance(r, dict) or r.get("text")]
    if len(raw) != len(lines):
        return None
    shift = float((analysis.get("sync") or {}).get("shift") or 0.0)
    return [float(r["t"] if isinstance(r, dict) else r) + shift for r in raw]


def _fixed_lines(song_dir: Path, lines: list[dict]) -> set[int]:
    """Indices of the lines with hand fixes (lyric_fixes.json, or already marked "fx"): the aligner's
    line recovery leaves them where they are."""
    from . import lyricfix

    fixes = lyricfix.load(song_dir)["lines"]
    return {i for i, ln in enumerate(lines)
            if ln.get("fx") or (str(i) in fixes and fixes[str(i)].get("h") == lyricfix.text_hash(ln.get("text")))}


def update_word_times(song_dir: str | Path, analysis: dict, use_model: bool = True, device: str = "auto",
                      force: bool = False, progress=None, cancelled=None) -> dict | None:
    """Give an analysed song's lyric lines word-by-word times (align.py) from what's already saved:
    vocals.flac, words.json, words_whisper.json (made first if missing), the lines and the notes. No
    re-separation; about 10-40 s with the models (downloaded first if missing), well under a second
    without them. Returns the updated analysis, or None if it already has them (or has no lyrics)."""
    from . import align

    done = (analysis.get("sync") or {}).get("word_timing") or {}
    if not force and done.get("version") == align.VERSION and (done.get("engine") == "mms_fa" or not use_model):
        return None
    lines = [ln for ln in (analysis.get("lines") or []) if ln.get("text")]
    if not lines:
        return None
    d = Path(song_dir)
    words = load_words(d) or []
    audio = sr = None
    if use_model and (d / "vocals.flac").exists():
        from .audio_io import read_audio
        audio, sr = read_audio(d / "vocals.flac")
    if audio is not None:
        locale = guess_locale((analysis.get("lyrics") or {}).get("plain") or "\n".join(ln["text"] for ln in lines))
        heard2 = whisper_words(d, audio, sr, locale, device, cancelled)
    else:
        heard2 = load_whisper_words(d)
    hop = float(analysis.get("hop", 0.01))
    voiced = np.asarray((analysis.get("ref") or {}).get("cents") or [], dtype=float) > 0
    alt = lrc_times(analysis, lines)
    # Lines never re-timed (not by the recognised words, not by an earlier run of this) are still at
    # LRCLIB's times: those are then the reference for the aligner's second look (align._refit).
    still_lrc = alt is None and not done and (analysis.get("lyrics") or {}).get("timing") == "lrc"
    params = {"refit_lines": True} if still_lrc else None
    new_lines, stats = align.time_words(lines, words, audio, sr, analysis.get("notes"), voiced, hop,
                                        analysis.get("duration"), device, use_model=use_model, params=params,
                                        progress=progress, cancelled=cancelled, alt_t=alt, heard2=heard2,
                                        fixed=_fixed_lines(d, lines))
    analysis["lines"] = new_lines
    analysis.setdefault("sync", {})["word_timing"] = stats
    return analysis
