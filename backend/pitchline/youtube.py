"""Search YouTube and fetch one audio stream for the existing song worker."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .audio_io import find_ffmpeg
from .errors import Cancelled

_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_HOSTS = {"youtube.com", "www.youtube.com", "music.youtube.com", "m.youtube.com",
          "www.youtube-nocookie.com", "youtube-nocookie.com"}
_SHORT = {"youtu.be", "www.youtu.be"}
_FIELDS = "%(.{id,title,channel,uploader,duration,live_status,track,artist,album})j"
_SEARCH_LIMIT = threading.BoundedSemaphore(2)
MAX_BYTES = 100 * 1024 * 1024


class YouTubeError(RuntimeError):
    """A short, actionable error safe to show in the library."""


def video_id(link: str) -> str:
    """Only the validated ID survives. Discard playlists, timestamps and tracking parameters."""
    invalid = ValueError("Paste a single YouTube video link, such as https://youtu.be/VIDEO_ID.")
    link = link.strip()
    if not link or len(link) > 2048 or any(c.isspace() for c in link):
        raise invalid
    try:
        u = urlsplit(link if "://" in link else "https://" + link)
    except ValueError:
        raise invalid from None
    if u.scheme not in ("https", "http"):
        raise invalid
    host, path = u.netloc.lower(), u.path.rstrip("/")
    if host in _SHORT:
        value = path.removeprefix("/")
    elif host in _HOSTS and path == "/watch":
        values = parse_qs(u.query).get("v", [])
        value = values[0] if len(values) == 1 else ""
    elif host in _HOSTS and re.fullmatch(r"/(shorts|embed|live)/[^/]+", path):
        value = path.rsplit("/", 1)[1]
    else:
        raise invalid
    if not _ID.fullmatch(value):
        raise invalid
    return value


def _executable() -> str | None:
    override = os.environ.get("PITCHLINE_YTDLP")
    if override:
        return shutil.which(override)
    bundled = Path(__file__).resolve().parents[1] / "bin" / "yt-dlp"
    return shutil.which(str(bundled)) or shutil.which("yt-dlp")


def unavailable() -> str | None:
    if not _executable():
        return "YouTube import needs yt-dlp. Install it with brew install yt-dlp and try again."
    if not find_ffmpeg():
        return "YouTube audio needs FFmpeg. Install it with brew install ffmpeg and try again."
    if not (shutil.which("deno") or shutil.which("node")):
        return "YouTube import needs Deno or Node.js. Install one with brew install deno."
    return None


def _failure(stderr: str) -> YouTubeError:
    # Raw yt-dlp diagnostics can contain signed media URLs and local paths.
    message = stderr.lower()
    if any(x in message for x in ("sign in", "private video", "age-restricted", "members-only", "login")):
        return YouTubeError("YouTube requires sign-in for this video. Choose a public recording or add a local file.")
    if any(x in message for x in ("network", "timed out", "resolve", "nodename", "connection", "dns")):
        return YouTubeError("Couldn’t reach YouTube. Check your connection and try again.")
    if "unavailable" in message or "copyright" in message:
        return YouTubeError("This video is unavailable. Choose a different recording.")
    if "disk" in message or "no space" in message:
        return YouTubeError("Check the free space on your Mac and try again.")
    if "403" in message or "429" in message:
        return YouTubeError("YouTube declined this request. Try again later or choose a local file.")
    return YouTubeError("yt-dlp couldn’t fetch this from YouTube. Try another recording or update yt-dlp.")


def _run(args, *, cwd=None, timeout=30, cancelled=lambda: False, progress=None) -> list[dict]:
    problem = unavailable()
    if problem:
        raise YouTubeError(problem)
    cmd = [_executable(), "--ignore-config", "--no-plugin-dirs", "--no-cache-dir", "--no-warnings",
           "--socket-timeout", "12", "--retries", "2", "--extractor-retries", "1",
           "--ffmpeg-location", find_ffmpeg(), "--encoding", "utf-8"]
    if node := shutil.which("node"):
        cmd += ["--js-runtimes", f"node:{node}"]
    if cancelled():
        raise Cancelled()
    # Keep yt-dlp and any subprocesses together, so cancel also stops its helpers.
    try:
        proc = subprocess.Popen(cmd + args, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True)
    except OSError as exc:
        raise YouTubeError("Couldn’t start yt-dlp. Check its installation and try again.") from exc
    deadline = time.monotonic() + timeout
    try:
        while True:
            if cancelled():
                raise Cancelled()
            if time.monotonic() >= deadline:
                raise YouTubeError("YouTube took too long to respond. Try again.")
            try:
                stdout, stderr = proc.communicate(timeout=0.25)
                break
            except subprocess.TimeoutExpired as exc:
                if progress and exc.output:
                    matches = re.findall(rb"^PL:\s*([\d.]+)%", exc.output[-512:], re.M)
                    if matches:
                        progress(min(1.0, float(matches[-1]) / 100))
    finally:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
    if cancelled():
        raise Cancelled()
    if proc.returncode:
        raise _failure(stderr.decode("utf-8", "replace"))
    try:
        return [json.loads(line) for line in stdout.splitlines() if line.startswith(b"{")]
    except ValueError as exc:
        raise YouTubeError("Couldn’t read the video information. Update yt-dlp and try again.") from exc


def _playable(info: dict) -> bool:
    duration = info.get("duration")
    return (info.get("live_status") not in ("is_live", "is_upcoming", "post_live")
            and isinstance(duration, (float, int)) and 5 <= duration <= 1200)


def search(query: str) -> list[dict]:
    query = " ".join(query.split())
    if not query or len(query) > 200 or "\0" in query or "://" in query:
        raise ValueError("Enter a song title or artist up to 200 characters long.")
    if not _SEARCH_LIMIT.acquire(blocking=False):
        raise YouTubeError("Another search is running. Try again in a moment.")
    try:
        rows = _run(["--flat-playlist", "--skip-download", "--print", _FIELDS, "--", f"ytsearch8:{query}"])
    finally:
        _SEARCH_LIMIT.release()
    return [{"id": r["id"], "title": (r.get("title") or "Untitled")[:300],
             "channel": (r.get("channel") or r.get("uploader") or "")[:200], "duration": r["duration"]}
            for r in rows if _ID.fullmatch(r.get("id") or "") and _playable(r)][:6]


def _metadata(info: dict) -> dict:
    title = info.get("track") or info.get("title") or "YouTube recording"
    artist = info.get("artist") or ""
    if not info.get("track"):
        title = re.sub(r"\s*[(\[]\s*(?:official\s+)?(?:music video|video|audio|lyrics?|lyric video)\s*[\])]\s*$",
                       "", title, flags=re.I).strip() or title
        parts = re.split(r"\s+[-–—]\s+", title, maxsplit=1)
        if len(parts) == 2 and (not artist or artist.casefold() == parts[0].casefold()):
            artist, title = parts
    if not artist:
        artist = (info.get("channel") or info.get("uploader") or "").removesuffix(" - Topic")
    return {"title": title[:300], "artists": [artist[:200]] if artist else [],
            "album": (info.get("album") or "")[:300], "duration": info["duration"]}


def download(vid: str, folder: Path, cancelled, progress) -> tuple[Path, dict]:
    if not _ID.fullmatch(vid):
        raise YouTubeError("Invalid YouTube video ID.")
    # A quit or a crash can interrupt an import before the temporary folder is removed.
    for stale in folder.glob(".yt-part-*"):
        shutil.rmtree(stale, ignore_errors=True)
    with tempfile.TemporaryDirectory(dir=folder, prefix=".yt-part-") as tmp:
        rows = _run(["--no-playlist", "--no-simulate", "--print", "after_move:" + _FIELDS,
                     "--progress", "--newline", "--progress-template", "download:PL:%(progress._percent_str)s",
                     "--match-filters", "!is_live & !is_upcoming & duration >= 5 & duration <= 1200",
                     "--max-filesize", str(MAX_BYTES), "--format", "bestaudio[ext=webm]/bestaudio[ext=m4a]",
                     "--output", "source.%(ext)s", "--", f"https://www.youtube.com/watch?v={vid}"],
                    cwd=tmp, timeout=240, cancelled=cancelled, progress=progress)
        if len(rows) != 1 or rows[0].get("id") != vid or not _playable(rows[0]):
            raise YouTubeError("Choose a public, recorded song between 5 seconds and 20 minutes (up to 100 MB).")
        files = [Path(tmp) / f"source.{ext}" for ext in ("m4a", "webm")]
        audio = next((p for p in files if p.is_file() and not p.is_symlink()), None)
        if not audio or not 0 < audio.stat().st_size <= MAX_BYTES:
            raise YouTubeError("No usable audio under 100 MB was downloaded. Try a different recording.")
        if cancelled():
            raise Cancelled()
        return audio.replace(folder / ("youtube" + audio.suffix)), _metadata(rows[0])
