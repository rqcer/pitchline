"""Song store (one folder per song) and the background analysis queue."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import threading
import time
import traceback
import uuid
from pathlib import Path

from . import ANALYSIS_VERSION, lyricfix, youtube
from .config import Paths, Settings, write_json_atomic

log = logging.getLogger(__name__)

_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{3,80}$")


def valid_id(song_id: str) -> bool:
    return bool(_ID_RE.match(song_id or ""))


def file_digest(path: Path, limit: int = 32 * 1024 * 1024) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        remaining = limit
        while remaining > 0:
            chunk = fh.read(min(1 << 20, remaining))
            if not chunk:
                break
            h.update(chunk)
            remaining -= len(chunk)
    h.update(str(path.stat().st_size).encode())
    return h.hexdigest()[:16]


class SongStore:
    def __init__(self, paths: Paths):
        self.paths = paths
        self._lock = threading.RLock()

    def dir(self, song_id: str) -> Path:
        if not valid_id(song_id):
            raise ValueError("bad song id")
        return self.paths.songs / song_id

    def get(self, song_id: str) -> dict | None:
        try:
            p = self.dir(song_id) / "song.json"
        except ValueError:
            return None
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text())
        except (OSError, ValueError):
            return None

    def save(self, song: dict) -> dict:
        with self._lock:
            d = self.dir(song["id"])
            d.mkdir(parents=True, exist_ok=True)
            write_json_atomic(d / "song.json", song, indent=1)
            return song

    def update(self, song_id: str, **fields) -> dict | None:
        with self._lock:
            song = self.get(song_id)
            if song is None:
                return None
            song.update(fields)
            return self.save(song)

    def list(self) -> list[dict]:
        out = []
        for d in self.paths.songs.iterdir():
            if d.is_dir() and (d / "song.json").exists():
                s = self.get(d.name)
                if s:
                    out.append(s)
        out.sort(key=lambda s: s.get("added", 0), reverse=True)
        return out

    def analysis(self, song_id: str) -> dict | None:
        p = self.dir(song_id) / "analysis.json"
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text())
        except (OSError, ValueError):
            return None

    def delete(self, song_id: str):
        with self._lock:
            d = self.dir(song_id)
            song = self.get(song_id)
            if song and song.get("source", {}).get("kind") == "upload":
                src = Path(song["source"].get("path", ""))
                try:
                    if src.is_file() and self.paths.uploads in src.parents:
                        src.unlink()
                except OSError:
                    pass
            if d.exists():
                shutil.rmtree(d)
            takes = self.paths.data / "takes" / song_id
            if takes.exists():
                shutil.rmtree(takes)


class JobQueue:
    """Runs song analyses one at a time on a background thread."""

    def __init__(self, store: SongStore, settings: Settings):
        self.store = store
        self.settings = settings
        self.jobs: dict[str, dict] = {}
        self._queue: list[str] = []
        self._cond = threading.Condition()
        self._cancel: set[str] = set()
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._worker, name="analysis", daemon=True)
        self._thread.start()

    def submit(self, song_id: str) -> dict:
        with self._cond:
            for job in self.jobs.values():
                if (job["song_id"] == song_id and job["status"] in ("queued", "running")
                        and job["id"] not in self._cancel):
                    return job
            song = self.store.get(song_id)
            # A song you can already sing stays singable while it's re-analysed: the new analysis
            # is built on the side and swapped in when it's done (see _run).
            update = bool(song and song.get("status") == "ready" and (self.store.dir(song_id) / "analysis.json").exists())
            job = {"id": uuid.uuid4().hex[:12], "song_id": song_id, "status": "queued",
                   "stage": "queued", "progress": 0.0, "error": None, "created": time.time(),
                   "started": None, "finished": None, "update": update}
            self.jobs[job["id"]] = job
            self._queue.append(job["id"])
            if update:
                self.store.update(song_id, updating=job["id"], update_error=None)
            else:
                self.store.update(song_id, status="queued", job_id=job["id"], error=None)
            self._cond.notify()
            return job

    def cancel(self, job_id: str) -> bool:
        with self._cond:
            job = self.jobs.get(job_id)
            if not job or job["status"] not in ("queued", "running"):
                return False
            if job["status"] == "queued":
                self._queue.remove(job_id)
                job.update(status="cancelled", finished=time.time())
                if job.get("update"):
                    self.store.update(job["song_id"], updating=None)
                else:
                    self.store.update(job["song_id"], status="cancelled")
            else:
                self._cancel.add(job_id)
            return True

    def get(self, job_id: str) -> dict | None:
        job = self.jobs.get(job_id)
        return dict(job) if job else None

    def active(self) -> list[dict]:
        return [dict(j) for j in self.jobs.values() if j["status"] in ("queued", "running")]

    def recent(self) -> list[dict]:
        cutoff = time.time() - 3600
        return [dict(j) for j in self.jobs.values()
                if j["status"] in ("queued", "running") or (j["finished"] or 0) > cutoff]

    def position(self, job_id: str) -> int:
        with self._cond:
            return self._queue.index(job_id) + 1 if job_id in self._queue else 0

    def stop(self):
        # Leave interrupted jobs marked processing/queued for resume_interrupted.
        with self._cond:
            self._stopping.set()
            self._cond.notify()
        self._thread.join(timeout=1.5)

    def _worker(self):
        while True:
            with self._cond:
                while not self._queue and not self._stopping.is_set():
                    self._cond.wait()
                if self._stopping.is_set():
                    return
                job_id = self._queue.pop(0)
                job = self.jobs[job_id]
                job.update(status="running", started=time.time())
            self._run(job)

    def _run(self, job: dict):
        from .pipeline import Cancelled, analyze

        song_id = job["song_id"]
        song = self.store.get(song_id)
        if song is None:
            job.update(status="error", error="Song was deleted", finished=time.time())
            return
        update = bool(job.get("update")) and song.get("status") == "ready"
        song_dir = self.store.dir(song_id)
        out_dir = song_dir / ".update" if update else song_dir
        if update:
            shutil.rmtree(out_dir, ignore_errors=True)
            out_dir.mkdir(parents=True)
        else:
            self.store.update(song_id, status="processing")
        # Lyrics you pasted yourself are kept (re-timed to the new vocal track).
        old = self.store.analysis(song_id) or {}
        lyrics = None
        if (old.get("lyrics") or {}).get("source") == "manual" and old.get("lines"):
            lyrics = {"source": "manual", "plain": (old.get("lyrics") or {}).get("plain", ""),
                      "synced": [{"t": ln["t"], "text": ln["text"]} for ln in old["lines"]]}
        source = song.get("source") or {}
        src = source.get("path", "")
        from_youtube = source.get("kind") == "youtube"
        needs_download = from_youtube and not (src and Path(src).is_file())

        def cancelled():
            return self._stopping.is_set() or job["id"] in self._cancel

        def progress(stage: str, frac: float):
            job["stage"] = stage
            if needs_download and stage != "download":
                frac = 0.15 + 0.85 * frac
            job["progress"] = round(frac, 4)

        try:
            if needs_download:
                progress("download", 0)
                audio, info = youtube.download(source["video_id"], self.store.dir(song_id), cancelled,
                                               lambda f: progress("download", 0.15 * f))
                if cancelled():
                    raise Cancelled()
                src = str(audio)
                if song.get("spotify_id"):
                    # Keep the selected Spotify track's art and tags, but time this recording.
                    info = {"duration": info["duration"]}
                song = self.store.update(song_id, source={**source, "path": src}, **info)
                if not song:
                    raise Cancelled()
            if not src or not Path(src).exists():
                raise RuntimeError("The audio file for this song can no longer be found: " + str(src))
            meta = {"title": song.get("title"), "artists": song.get("artists") or [],
                    "album": song.get("album") or "", "duration": song.get("duration")}
            analysis = analyze(src, out_dir, meta,
                               model=self.settings.get("separation_model") or "htdemucs_ft",
                               device=self.settings.get("device") or "auto",
                               progress=progress, cancelled=cancelled,
                               lead=bool(self.settings.get("lead_vocals")), lyrics=lyrics)
            if cancelled():
                raise Cancelled()
            if update:
                # analyze() looked for hand word fixes in .update/, which has none: lay the song's own on top
                if lyricfix.apply(song_dir, analysis):
                    write_json_atomic(out_dir / "analysis.json", analysis)
                self._swap_in(song_dir, out_dir)
            duration = analysis["duration"] if from_youtube else song.get("duration") or analysis["duration"]
            self.store.update(song_id, status="ready", analyzed=time.time(), error=None,
                              analysis_version=ANALYSIS_VERSION,
                              duration=duration,
                              key=analysis["key"]["name"], tempo=analysis["tempo"],
                              range=analysis["range"], has_lyrics=bool(analysis["lines"]),
                              model=analysis["separation"]["model"],
                              **({"updating": None, "update_error": None} if update else {}))
            job.update(status="done", progress=1.0, stage="done", finished=time.time())
        except Exception as exc:  # noqa: BLE001 - report any failure to the UI
            if update:
                shutil.rmtree(out_dir, ignore_errors=True)  # the song keeps its current analysis
            if isinstance(exc, Cancelled) or cancelled():
                job.update(status="cancelled", finished=time.time())
                current = self.store.get(song_id)
                if current is None:
                    # Deleted while analysing: remove anything the pipeline already wrote.
                    shutil.rmtree(self.store.paths.songs / song_id, ignore_errors=True)
                elif update:
                    # Quitting the app leaves the update marked so it resumes next time.
                    self.store.update(song_id, updating=job["id"] if self._stopping.is_set() else None)
                elif current.get("job_id") == job["id"] and job["id"] in self._cancel:
                    self.store.update(song_id, status="cancelled")
                return
            log.error("analysis failed for %s: %s\n%s", song_id, exc, traceback.format_exc())
            msg = str(exc) or exc.__class__.__name__
            job.update(status="error", error=msg, finished=time.time())
            if update:
                self.store.update(song_id, updating=None, update_error=msg)
                return
            self.store.update(song_id, status="error", error=msg)
        finally:
            self._cancel.discard(job["id"])
            from .separation import free_gpu_cache
            free_gpu_cache()   # don't sit on the job's GPU cache (several GB) until the app quits

    @staticmethod
    def _swap_in(song_dir: Path, staging: Path):
        """Move a finished re-analysis into place: audio first, analysis.json last."""
        # words_whisper.json too: it was made from the new vocals (left behind, the song kept the old one)
        for name in ("instrumental.flac", "vocals.flac", "lead.flac", "words.json", "words_whisper.json",
                     "analysis.json"):
            if (staging / name).exists():
                (staging / name).replace(song_dir / name)
            elif name == "lead.flac":
                (song_dir / name).unlink(missing_ok=True)  # don't leave a lead track from an older analysis
        shutil.rmtree(song_dir / "renders", ignore_errors=True)  # key/speed renders of the old audio
        shutil.rmtree(staging, ignore_errors=True)

    def resume_interrupted(self):
        """Re-queue songs whose analysis (or update) was interrupted by the app quitting."""
        for song in self.store.list():
            if song.get("status") in ("queued", "processing") or (song.get("status") == "ready" and song.get("updating")):
                self.submit(song["id"])
