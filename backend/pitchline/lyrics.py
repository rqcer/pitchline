"""Synced lyrics: sidecar .lrc files, LRCLIB lookup, LRC parsing and auto-alignment."""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np

from . import __version__
from .library import norm

log = logging.getLogger(__name__)

LRCLIB = "https://lrclib.net/api"
USER_AGENT = f"Pitchline/{__version__} (local singing practice app)"
_TAG = re.compile(r"\[(\d{1,3}):(\d{1,2}(?:[.:]\d{1,3})?)\]")


def parse_lrc(text: str) -> list[dict]:
    """Parse LRC text into [{"t": seconds, "text": line}] sorted by time."""
    lines = []
    offset = 0.0
    for raw in text.splitlines():
        m_off = re.match(r"\[offset:\s*([+-]?\d+)\]", raw.strip(), re.I)
        if m_off:
            offset = int(m_off.group(1)) / 1000.0
            continue
        tags = list(_TAG.finditer(raw))
        if not tags:
            continue
        content = _TAG.sub("", raw).strip()
        content = re.sub(r"<\d{1,2}:\d{2}(?:\.\d{1,3})?>", "", content).strip()  # enhanced word tags
        for m in tags:
            sec = int(m.group(1)) * 60 + float(m.group(2).replace(":", "."))
            lines.append({"t": round(max(0.0, sec - offset), 3), "text": content})
    lines.sort(key=lambda x: x["t"])
    return lines


class LyricsUnavailable(Exception):
    """LRCLIB couldn't be reached (as opposed to: it has no lyrics for this song)."""


def _title_similar(a: str, b: str) -> float:
    """How alike two titles are, ignoring case, accents, "(Remastered)" and "feat." parts."""
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    return 1.0 if a == b else SequenceMatcher(None, a, b).ratio()


def _artist_similar(a: str, b: str) -> float:
    """Like _title_similar, but one artist inside a list of artists ("A, B & C") counts as a match."""
    a, b = norm(a, strip_paren=False), norm(b, strip_paren=False)
    if not a or not b:
        return 0.0
    ta, tb = set(a.split()), set(b.split())
    return 1.0 if ta <= tb or tb <= ta else SequenceMatcher(None, a, b).ratio()


def _get(url: str, timeout: float = 8.0):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_lrclib(title: str, artist: str, album: str = "", duration: float | None = None,
                 raise_errors: bool = False) -> dict | None:
    """Look up lyrics on LRCLIB. Returns {"synced": [...], "plain": str, "source": ...} or None.

    With raise_errors, a network failure raises LyricsUnavailable instead of returning None.
    """
    if not title:
        return None
    params = {"track_name": title, "artist_name": artist or ""}
    if album:
        params["album_name"] = album
    if duration:
        params["duration"] = str(int(round(duration)))
    candidates = []
    try:
        candidates.append(_get(f"{LRCLIB}/get?{urllib.parse.urlencode(params)}"))
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            log.info("lrclib get failed: %s", exc)
            if raise_errors and exc.code >= 500:
                raise LyricsUnavailable(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - network is optional
        log.info("lrclib unavailable: %s", exc)
        if raise_errors:
            raise LyricsUnavailable(str(exc)) from exc
        return None
    if not candidates or not candidates[0].get("syncedLyrics"):
        try:
            q = {"track_name": title, "artist_name": artist or ""}
            found = _get(f"{LRCLIB}/search?{urllib.parse.urlencode(q)}")
            if isinstance(found, list):
                candidates.extend(found[:10])
        except Exception as exc:  # noqa: BLE001
            log.info("lrclib search failed: %s", exc)
            if raise_errors and not candidates:
                raise LyricsUnavailable(str(exc)) from exc
    best, best_score = None, -1e9
    for c in candidates:
        if not isinstance(c, dict) or c.get("instrumental"):
            continue
        # Search results can be other songs with similar names: keep only the same title and artist.
        if _title_similar(c.get("trackName", ""), title) < 0.75:
            continue
        if artist and c.get("artistName") and _artist_similar(c["artistName"], artist) < 0.5:
            continue
        score = 0.0
        if c.get("syncedLyrics"):
            score += 10
        if duration and c.get("duration"):
            score -= abs(float(c["duration"]) - duration)
        if score > best_score:
            best, best_score = c, score
    if not best:
        return None
    synced = parse_lrc(best.get("syncedLyrics") or "")
    return {"synced": synced, "plain": best.get("plainLyrics") or "", "source": "lrclib",
            "source_id": best.get("id")}


def sidecar_lrc(audio_path: str | Path) -> dict | None:
    p = Path(audio_path)
    for cand in (p.with_suffix(".lrc"), p.with_suffix(p.suffix + ".lrc")):
        if cand.exists():
            try:
                synced = parse_lrc(cand.read_text(errors="replace"))
            except OSError:
                continue
            if synced:
                return {"synced": synced, "plain": "\n".join(l["text"] for l in synced),
                        "source": "file"}
    return None


def with_line_ends(lines: list[dict], voiced: np.ndarray | None, hop: float, duration: float) -> list[dict]:
    """Give each lyric line an end time: when singing stops before the next line (or the next line starts)."""
    out = []
    texts = [l for l in lines]
    for i, ln in enumerate(texts):
        if not ln["text"]:
            continue
        nxt = next((texts[j]["t"] for j in range(i + 1, len(texts))), duration)
        end = min(nxt, ln["t"] + 12.0)
        if voiced is not None and len(voiced):
            a, b = int(ln["t"] / hop), min(len(voiced), int(end / hop))
            idx = np.flatnonzero(voiced[a:b])
            if idx.size:
                end = min(end, (a + idx[-1] + 1) * hop + 0.25)
        out.append({"t": ln["t"], "end": round(max(end, ln["t"] + 0.5), 3), "text": ln["text"]})
    return out


def auto_offset(lines: list[dict], voiced: np.ndarray, hop: float, max_shift: float = 4.0) -> float:
    """Find the shift (seconds) that best lines up lyric line starts with vocal phrase onsets.

    Helps when your file is a slightly different edit/master than the one the lyrics were timed to.
    """
    starts = np.array([l["t"] for l in lines if l["text"]])
    if starts.size < 3 or not voiced.any():
        return 0.0
    v = voiced.astype(bool)
    onsets = []
    silent = 0
    for i, flag in enumerate(v):
        if flag:
            if silent >= int(0.25 / hop):
                onsets.append(i * hop)
            silent = 0
        else:
            silent += 1
    onsets = np.array(onsets)
    if onsets.size < 3:
        return 0.0

    def score(off: float) -> float:
        d = np.abs(onsets[None, :] - (starts[:, None] + off)).min(axis=1)
        return float(np.exp(-(d / 0.25) ** 2).sum())

    shifts = np.arange(-max_shift, max_shift + 1e-9, 0.05)
    vals = np.array([score(s) for s in shifts])
    best = float(shifts[int(np.argmax(vals))])
    base = score(0.0)
    # Only shift when it is clearly better than the original timing.
    if vals.max() > base * 1.25 + 0.5 and abs(best) >= 0.15:
        return round(best, 2)
    return 0.0
