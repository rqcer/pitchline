"""Local music folder index, and matching Spotify tracks to audio files you own."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

from .audio_io import AUDIO_EXTENSIONS
from .config import Paths, Settings, write_json_atomic

log = logging.getLogger(__name__)

_PAREN = re.compile(r"[\(\[][^\)\]]*[\)\]]")
_SUFFIX = re.compile(r"\s+-\s+(.*(remaster|live|version|edit|mix|mono|stereo|demo|acoustic|session|single|radio).*)$", re.I)
_FEAT = re.compile(r"\s(feat\.?|ft\.?|featuring|with)\s.*$", re.I)
_TRACKNO = re.compile(r"^\d{1,3}[\s.\-_]+")
SKIP_DIRS = {".Trash", "Logic", "GarageBand", "Audio Music Apps", "node_modules", ".git"}


_ROMAN = {"ii", "iii", "iv", "vi", "vii", "viii", "ix"}
# Versions without the lead vocal can't give Pitchline the melody, so they never stand in for a song.
_NO_VOCALS = re.compile(r"\b(instrumental|karaoke|backing track|off vocal|minus one|no vocals?)\b", re.I)
_PAREN_VERSION = re.compile(r"[\(\[][^\)\]]*(remaster|live|version|edit|mix|mono|stereo|demo|acoustic|session|"
                            r"single|radio|feat|ft\b|featuring|with\b|from\b|bonus|deluxe)[^\)\]]*[\)\]]", re.I)


def _numbers(title: str) -> list[str]:
    """Numbers in a title ("Part 2", "Pt. II", but not "Remastered 2011" or "feat. 50 Cent").

    Titles that differ only by these are different songs.
    """
    s = unicodedata.normalize("NFKD", title or "").lower()
    s = _FEAT.sub("", _SUFFIX.sub("", _PAREN_VERSION.sub(" ", s)))
    toks = re.sub(r"[^a-z0-9]+", " ", s).split()
    return sorted(t for t in toks
                  if (t.isdigit() and not (len(t) == 4 and 1900 <= int(t) <= 2099)) or t in _ROMAN)


def norm(s: str, strip_paren: bool = True) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    if strip_paren:
        s = _PAREN.sub(" ", s)
        s = _SUFFIX.sub("", s)
        s = _FEAT.sub("", s)
    s = s.replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def read_tags(path: Path) -> dict:
    title = artist = album = ""
    duration = None
    try:
        import mutagen

        f = mutagen.File(str(path), easy=True)
        if f is not None:
            if f.info is not None and getattr(f.info, "length", None):
                duration = float(f.info.length)
            tags = f.tags or {}

            def first(key):
                v = tags.get(key)
                if isinstance(v, list):
                    return str(v[0]) if v else ""
                return str(v) if v else ""

            title, artist, album = first("title"), first("artist") or first("albumartist"), first("album")
    except Exception:  # noqa: BLE001 - unreadable tags are fine; fall back to the filename
        pass
    if not title:
        stem = _TRACKNO.sub("", path.stem)
        if " - " in stem:
            a, t = stem.split(" - ", 1)
            artist = artist or a
            title = t
        else:
            title = stem
    return {"title": title.strip(), "artist": artist.strip(), "album": album.strip(), "duration": duration}


class Library:
    def __init__(self, paths: Paths, settings: Settings):
        self.paths = paths
        self.settings = settings
        self.index_path = paths.cache / "library_index.json"
        self.entries: list[dict] = []
        self.scanned_at = 0.0
        self.scanning = False
        self.scan_progress = 0
        self.error: str | None = None
        self._lock = threading.Lock()
        self._token_index: dict[str, list[int]] = {}
        if self.index_path.exists():
            try:
                import json

                data = json.loads(self.index_path.read_text())
                self.entries = data.get("entries", [])
                self.scanned_at = data.get("scanned_at", 0.0)
                self._build_index()
            except (OSError, ValueError):
                pass

    def folders(self) -> list[Path]:
        out = []
        for f in self.settings.get("music_folders") or []:
            p = Path(os.path.expanduser(str(f)))
            if p.is_dir():
                out.append(p)
        return out

    def status(self) -> dict:
        return {"count": len(self.entries), "scanned_at": self.scanned_at, "scanning": self.scanning,
                "progress": self.scan_progress, "folders": [str(p) for p in self.folders()],
                "error": self.error}

    def scan(self, max_files: int = 60000) -> dict:
        with self._lock:
            if self.scanning:
                return self.status()
            self.scanning = True
        try:
            old = {e["path"]: e for e in self.entries}
            entries = []
            self.scan_progress = 0
            denied: list[str] = []

            def on_error(exc: OSError):  # macOS privacy settings can block a folder
                if isinstance(exc, PermissionError) and exc.filename and len(denied) < 3:
                    denied.append(str(exc.filename))

            for root in self.folders():
                for dirpath, dirnames, filenames in os.walk(root, onerror=on_error):
                    dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS
                                   and not d.endswith((".app", ".logicx", ".band", ".photoslibrary",
                                                       ".musiclibrary", ".tvlibrary", ".imovielibrary",
                                                       ".fcpbundle"))]
                    for fn in filenames:
                        p = Path(dirpath) / fn
                        if p.suffix.lower() not in AUDIO_EXTENSIONS or fn.startswith("."):
                            continue
                        try:
                            st = p.stat()
                        except OSError:
                            continue
                        if st.st_size < 200_000 or st.st_size > 400_000_000:
                            continue
                        key = str(p)
                        prev = old.get(key)
                        if prev and prev.get("mtime") == st.st_mtime:
                            entries.append(prev)
                        else:
                            e = read_tags(p)
                            e.update(path=key, mtime=st.st_mtime)
                            entries.append(e)
                        self.scan_progress = len(entries)
                        if len(entries) >= max_files:
                            break
                    if len(entries) >= max_files:
                        break
            self.entries = entries
            self.scanned_at = time.time()
            self.error = None
            if denied:
                where = ", ".join(Path(d).name or d for d in denied)
                self.error = (f"macOS didn't let Pitchline read some of your music ({where}). To allow it, open "
                              "System Settings → Privacy & Security → Files & Folders (or Media & Apple Music), "
                              "turn Pitchline on, then click Rescan music folder.")
                log.warning("music scan: no permission for %s", denied)
            self._build_index()
            write_json_atomic(self.index_path, {"entries": entries, "scanned_at": self.scanned_at})
        finally:
            self.scanning = False
        return self.status()

    def _build_index(self):
        idx: dict[str, list[int]] = {}
        for i, e in enumerate(self.entries):
            e["_t"] = norm(e.get("title", ""))
            e["_tf"] = norm(e.get("title", ""), strip_paren=False)  # keeps "(Part 2)" etc.
            e["_n"] = _numbers(e.get("title", ""))
            e["_nv"] = bool(_NO_VOCALS.search(f"{e.get('title', '')} {Path(e.get('path', '')).stem}"))
            e["_a"] = norm(e.get("artist", ""), strip_paren=False)
            for tok in set(e["_t"].split()):
                if len(tok) >= 2:
                    idx.setdefault(tok, []).append(i)
        self._token_index = idx

    def match_one(self, track: dict) -> dict | None:
        nt = norm(track.get("title", ""))
        if not nt:
            return None
        ntf = norm(track.get("title", ""), strip_paren=False)
        artists = [norm(a, strip_paren=False) for a in track.get("artists") or []]
        dur = track.get("duration")
        toks = sorted({t for t in nt.split() if len(t) >= 2},
                      key=lambda t: len(self._token_index.get(t, [])))
        cand: set[int] = set()
        for t in toks[:3]:
            cand.update(self._token_index.get(t, [])[:400])
        best, best_score = None, 0.0
        nums = _numbers(track.get("title", ""))
        wants_no_vocals = bool(_NO_VOCALS.search(track.get("title", "")))
        for i in cand:
            e = self.entries[i]
            if e.get("_n", []) != nums or (e.get("_nv") and not wants_no_vocals):
                continue
            ts = max(SequenceMatcher(None, nt, e["_t"]).ratio(),
                     SequenceMatcher(None, ntf, e.get("_tf", e["_t"])).ratio())
            if ts < 0.82:
                continue
            ea = e["_a"]
            if artists and ea:
                a_s = max(max(SequenceMatcher(None, a, ea).ratio(), 1.0 if a and (a in ea or ea in a) else 0.0)
                          for a in artists)
            else:
                a_s = 0.5
            if a_s < 0.55:
                continue
            d_s = 1.0
            if dur and e.get("duration"):
                dd = abs(float(e["duration"]) - float(dur))
                if dd > 10:
                    continue
                d_s = 1.0 if dd <= 2 else max(0.0, 1 - (dd - 2) / 8)
            score = 0.55 * ts + 0.3 * a_s + 0.15 * d_s
            if score > best_score:
                best, best_score = e, score
        if best is None or best_score < 0.8:
            return None
        return {"path": best["path"], "title": best.get("title"), "artist": best.get("artist"),
                "duration": best.get("duration"), "score": round(best_score, 3)}

    def match(self, tracks: list[dict]) -> dict[str, dict]:
        out, titles = {}, {}
        for t in tracks:
            m = self.match_one(t)
            if m:
                out[t["id"]] = m
                titles[t["id"]] = (norm(t.get("title", "")), tuple(_numbers(t.get("title", ""))))
        # One file can serve several liked tracks only when they are the same song (say, the single
        # and the album version); otherwise the closest match keeps it.
        by_path: dict[str, list[str]] = {}
        for tid, m in out.items():
            by_path.setdefault(m["path"], []).append(tid)
        for ids in by_path.values():
            if len(ids) > 1:
                best = max(ids, key=lambda i: out[i]["score"])
                for i in ids:
                    if titles[i] != titles[best]:
                        del out[i]
        return out

    def contains(self, path: str) -> bool:
        """True if `path` is inside one of the configured music folders (or indexed)."""
        try:
            rp = Path(path).resolve()
        except OSError:
            return False
        return any(rp == f.resolve() or f.resolve() in rp.parents for f in self.folders())
