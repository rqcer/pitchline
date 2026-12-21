"""HTTP API + static web UI (FastAPI). Binds to 127.0.0.1 only."""

from __future__ import annotations

import hashlib
import html
import json
import logging
import os
import re
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import ANALYSIS_VERSION, __version__, align, lyricfix, wordsync, youtube
from .audio_io import AUDIO_EXTENSIONS, find_ffmpeg
from .config import Paths, Settings, write_json_atomic
from .library import Library, read_tags
from .lyrics import LyricsUnavailable, fetch_lrclib, parse_lrc, with_line_ends
from .pipeline import STAGE_LABELS
from .songs import JobQueue, SongStore, file_digest, valid_id
from .spotify import CLIENT_ID_RE, REGISTERED_REDIRECT, Spotify, SpotifyError

log = logging.getLogger(__name__)

ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


def _hostname(host_header: str) -> str:
    if host_header.startswith("["):
        return host_header.split("]")[0] + "]"
    return host_header.rsplit(":", 1)[0]


def create_app(paths: Paths, web_dir: Path, port: int) -> FastAPI:
    settings = Settings(paths.data / "settings.json")
    wordsync.configure(paths.data)
    align.configure(paths.models)
    from .separation import configure as configure_separation

    configure_separation(paths.models)
    store = SongStore(paths)
    jobs = JobQueue(store, settings)
    library = Library(paths, settings)
    spotify = Spotify(paths, settings)
    takes_root = paths.data / "takes"
    takes_root.mkdir(exist_ok=True)
    model_state = {"status": "unknown", "error": None}

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            jobs.stop()
            monitor.shutdown()

    app = FastAPI(title="Pitchline", version=__version__, docs_url=None, redoc_url=None, lifespan=lifespan)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Only answer requests addressed to this machine (blocks DNS-rebinding tricks) and require a
        # custom header on state-changing API calls (blocks cross-site form posts).
        if _hostname(request.headers.get("host", "")) not in ALLOWED_HOSTS:
            return JSONResponse({"detail": "forbidden host"}, status_code=403)
        if (request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path.startswith("/api/")
                and request.headers.get("x-pitchline") != "1"):
            return JSONResponse({"detail": "missing X-Pitchline header"}, status_code=403)
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        elif "cache-control" not in response.headers:
            # App files: always check for a newer copy, so an update never mixes old and new modules.
            response.headers["Cache-Control"] = "no-cache"
        return response

    # ---- health / settings -------------------------------------------------------------------
    @app.get("/api/health")
    def health():
        from .separation import model_is_downloaded

        model = settings.get("separation_model")
        if model_state["status"] not in ("downloading",):
            model_state["status"] = "ready" if model_is_downloaded(model, bool(settings.get("lead_vocals"))) else "missing"
        return {"app": "pitchline", "version": __version__, "analysis_version": ANALYSIS_VERSION,
                "youtube_error": youtube.unavailable(),
                "ffmpeg": bool(find_ffmpeg()), "model": model, "model_status": model_state["status"],
                "model_error": model_state["error"], "data_dir": str(paths.data), "port": port}

    @app.post("/api/models/prepare")
    def prepare_models():
        if model_state["status"] == "downloading":
            return {"status": "downloading"}
        model_state.update(status="downloading", error=None)

        def work():
            from .separation import preload

            try:
                preload(settings.get("separation_model"), settings.get("device"), bool(settings.get("lead_vocals")))
                model_state["status"] = "ready"
            except Exception as exc:  # noqa: BLE001
                model_state.update(status="error", error=str(exc))

        threading.Thread(target=work, daemon=True).start()
        return {"status": "downloading"}

    @app.get("/api/settings")
    def get_settings():
        return settings.all()

    @app.put("/api/settings")
    async def put_settings(request: Request):
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, "expected an object")
        if "music_folders" in body:
            body["music_folders"] = [str(f) for f in body["music_folders"] if str(f).strip()][:10]
        from .separation import MODELS

        if "separation_model" in body and body["separation_model"] not in MODELS:
            raise HTTPException(400, "unknown model")
        if "lead_vocals" in body:
            body["lead_vocals"] = bool(body["lead_vocals"])
        if "vocal_range" in body and body["vocal_range"] is not None:
            vr = body["vocal_range"]
            try:
                low, high = int(vr["low"]), int(vr["high"])
            except (KeyError, TypeError, ValueError):
                raise HTTPException(400, "vocal_range needs low and high MIDI notes")
            if not (24 <= low < high <= 96):
                raise HTTPException(400, "vocal_range out of bounds")
            body["vocal_range"] = {"low": low, "high": high}
        if "take_audio_keep" in body:
            try:
                body["take_audio_keep"] = max(0, min(1000, int(body["take_audio_keep"])))
            except (TypeError, ValueError):
                raise HTTPException(400, "take_audio_keep must be a number")
        if "latency_ms" in body and body["latency_ms"] is not None:
            body["latency_ms"] = max(-500.0, min(800.0, float(body["latency_ms"])))
        for k in ("output_device_id", "output_device_label"):
            if k in body and body[k] is not None:
                body[k] = str(body[k])[:300] or None
        if "monitor_mode" in body and body["monitor_mode"] not in ("jack", "mac", "app"):
            raise HTTPException(400, "monitor_mode must be 'jack' or 'mac'")
        for k in ("monitor_volume", "monitor_reverb", "guide_volume", "instrumental_volume"):
            if k in body:
                try:
                    body[k] = max(0.0, min(1.0, float(body[k])))
                except (TypeError, ValueError):
                    raise HTTPException(400, f"{k} must be a number from 0 to 1")
        if "spotify_client_id" in body:
            cid = str(body["spotify_client_id"] or "").strip().strip("'\"").strip()
            if cid and not CLIENT_ID_RE.match(cid):
                raise HTTPException(400, "That doesn't look like a Spotify Client ID. Copy the Client ID "
                                         "(32 letters and numbers) from your app's page in the dashboard.")
            if cid != spotify.client_id:
                spotify.logout()  # a sign-in belongs to the Spotify app that issued it
            body["spotify_client_id"] = cid
        return settings.update(body)

    # ---- songs -------------------------------------------------------------------------------
    def song_view(song: dict) -> dict:
        s = dict(song)
        job = jobs.get(s.get("job_id") or "")
        if job and job["status"] in ("queued", "running"):
            s["job"] = {**job, "label": STAGE_LABELS.get(job["stage"], job["stage"]),
                        "position": jobs.position(job["id"])}
        upd = jobs.get(s.get("updating") or "")
        if upd and upd["status"] in ("queued", "running"):
            s["update_job"] = {**upd, "label": STAGE_LABELS.get(upd["stage"], upd["stage"]),
                               "position": jobs.position(upd["id"])}
        source = s.pop("source", {})
        if source.get("kind") == "youtube":
            s["youtube_id"] = source["video_id"]
        s["needs_reanalysis"] = (s.get("status") == "ready" and s.get("analysis_version") != ANALYSIS_VERSION
                                 and not s.get("update_job"))
        return s

    @app.get("/api/songs")
    def list_songs():
        return {"songs": [song_view(s) for s in store.list()]}

    @app.get("/api/songs/{song_id}")
    def get_song(song_id: str):
        song = store.get(song_id)
        if not song:
            raise HTTPException(404, "song not found")
        out = song_view(song)
        if song.get("status") == "ready":
            analysis = store.analysis(song_id)
            # Songs analysed before word sync: time their lyrics to the words sung and drop leaked
            # instruments from the melody, once (a second or two, all on this Mac).
            if analysis:
                try:
                    updated = wordsync.resync(store.dir(song_id), analysis)
                except Exception:  # never let this stop a song from opening
                    log.exception("word sync failed for %s", song_id)
                    updated = None
                if updated is not None:
                    lyricfix.apply(store.dir(song_id), updated)
                    write_json_atomic(store.dir(song_id) / "analysis.json", updated)
                    store.update(song_id, range=updated.get("range"), has_lyrics=bool(updated.get("lines")))
                    analysis = updated
                    out = song_view(store.get(song_id) or song)
            out["analysis"] = analysis
        return out

    @app.delete("/api/songs/{song_id}")
    def delete_song(song_id: str):
        song = store.get(song_id)
        if not song:
            raise HTTPException(404, "song not found")
        if song.get("job_id"):
            jobs.cancel(song["job_id"])
        store.delete(song_id)
        return {"ok": True}

    def _create_song(song_id: str, src: Path, kind: str, meta: dict) -> dict:
        tags = read_tags(src)
        existing = store.get(song_id)
        song = existing or {"id": song_id, "added": time.time()}
        song.update({
            "title": meta.get("title") or tags.get("title") or src.stem,
            "artists": meta.get("artists") or ([tags["artist"]] if tags.get("artist") else []),
            "album": meta.get("album") or tags.get("album") or "",
            "image": meta.get("image") or song.get("image"),
            "duration": meta.get("duration") or tags.get("duration"),
            "spotify_id": meta.get("spotify_id") or song.get("spotify_id"),
            "source": {"kind": kind, "path": str(src)},
            "status": "queued",
            "error": None,
        })
        store.save(song)
        job = jobs.submit(song_id)
        return {"song": song_view(store.get(song_id)), "job": job}

    def _clean_meta(raw) -> dict:
        if isinstance(raw, str):
            try:
                raw = json.loads(raw) if raw else {}
            except ValueError:
                raw = {}
        raw = raw if isinstance(raw, dict) else {}
        artists = raw.get("artists") or []
        if not isinstance(artists, list):
            artists = [artists] if isinstance(artists, str) else []
        sid = raw.get("spotify_id") or raw.get("id")
        if sid and not re.match(r"^[A-Za-z0-9]{10,40}$", str(sid)):
            sid = None
        dur = raw.get("duration")
        try:
            dur = float(dur) if dur else None
        except (TypeError, ValueError):
            dur = None
        return {"title": str(raw.get("title") or "")[:300], "artists": [str(a)[:200] for a in artists][:8],
                "album": str(raw.get("album") or "")[:300], "image": raw.get("image") if str(raw.get("image") or "").startswith("https://") else None,
                "duration": dur, "spotify_id": sid}

    @app.post("/api/songs/upload")
    async def upload_song(file: UploadFile = File(...), meta: str = Form("")):
        ext = Path(file.filename or "").suffix.lower()
        if ext not in AUDIO_EXTENSIONS:
            raise HTTPException(400, f"Unsupported file type {ext or '(none)'}. Use mp3, m4a, flac, wav, ogg...")
        tmp = paths.uploads / f"incoming-{uuid.uuid4().hex}{ext}"
        size = 0
        with open(tmp, "wb") as out:
            while chunk := await file.read(1 << 20):
                size += len(chunk)
                if size > 500 * 1024 * 1024:
                    out.close()
                    tmp.unlink(missing_ok=True)
                    raise HTTPException(413, "File is larger than 500 MB")
                out.write(chunk)
        digest = file_digest(tmp)
        final = paths.uploads / f"{digest}{ext}"
        if final.exists():
            tmp.unlink()
        else:
            tmp.replace(final)
        m = _clean_meta(meta)
        if not m["title"]:  # use the uploaded file's name, not our hashed copy
            m["title"] = Path(file.filename or "Untitled").stem
        song_id = f"sp_{m['spotify_id']}" if m["spotify_id"] else f"f_{digest}"
        return _create_song(song_id, final, "upload", m)

    @app.post("/api/songs/local")
    async def add_local(request: Request):
        body = await request.json()
        src = Path(str(body.get("path") or "")).expanduser()
        if not src.is_file() or src.suffix.lower() not in AUDIO_EXTENSIONS:
            raise HTTPException(400, "That file doesn't exist or isn't a supported audio file.")
        m = _clean_meta(body.get("meta") or {})
        song_id = f"sp_{m['spotify_id']}" if m["spotify_id"] else f"f_{file_digest(src)}"
        return _create_song(song_id, src.resolve(), "local", m)

    @app.post("/api/youtube/search")
    def youtube_search(body: dict):
        try:
            return {"results": youtube.search(str(body.get("q") or ""))}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except youtube.YouTubeError as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.post("/api/songs/youtube")
    async def add_youtube(body: dict):
        try:
            vid = youtube.video_id(str(body.get("url") or ""))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        meta = _clean_meta(body.get("meta"))
        meta["duration"] = None  # Only use the length of the actual recording.
        sid = meta["spotify_id"]
        song_id = f"sp_{sid}" if sid else f"yt_{vid}"
        existing = store.get(song_id)
        if existing:
            source = existing.get("source") or {}
            if source.get("video_id") == vid:
                if existing["status"] in ("error", "cancelled"):
                    job = jobs.submit(song_id)
                    return {"song": song_view(store.get(song_id)), "job": job}
                return {"song": song_view(existing), "duplicate": True}
            if source.get("path") or existing["status"] not in ("error", "cancelled"):
                raise HTTPException(409, "This song already has audio or is being prepared. Check My songs.")
        if problem := youtube.unavailable():
            raise HTTPException(503, problem)
        song = {"id": song_id, "added": time.time(), **meta,
                "title": meta["title"] or f"YouTube · {vid}",
                "image": meta["image"] or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                "source": {"kind": "youtube", "video_id": vid}, "status": "queued", "error": None}
        store.save(song)
        job = jobs.submit(song_id)
        return {"song": song_view(store.get(song_id)), "job": job}

    @app.post("/api/songs/{song_id}/reanalyze")
    def reanalyze(song_id: str):
        if not store.get(song_id):
            raise HTTPException(404, "song not found")
        return {"job": jobs.submit(song_id)}

    @app.put("/api/songs/{song_id}/lyrics")
    async def set_lyrics(song_id: str, request: Request):
        song = store.get(song_id)
        analysis = store.analysis(song_id) if song else None
        if not analysis:
            raise HTTPException(404, "song not ready")
        body = await request.json()
        lrc = str(body.get("lrc") or "")
        offset = float(body.get("offset") or 0.0)
        synced = parse_lrc(lrc) if lrc else [{"t": l["t"], "text": l["text"]} for l in analysis["lines"]]
        import numpy as np

        cents = np.array(analysis["ref"]["cents"])
        voiced = cents > 0
        # Pasted lyrics are timed to the words this Mac heard the singer sing, when it heard them
        # (plain lyrics work too); a nudge (offset) just shifts what's there.
        words = wordsync.load_words(store.dir(song_id)) if lrc and not offset else None
        res = None
        if words:
            if synced:
                res = wordsync.align(synced, words, analysis["duration"], True, voiced, analysis["hop"])
            else:
                res = wordsync.align(wordsync.plain_lines(lrc), words, analysis["duration"], False, voiced, analysis["hop"])
        if lrc and not synced and not res:
            raise HTTPException(400, "No timestamps found. Paste lyrics in LRC format: [mm:ss.xx] line")
        old_lines = lyricfix.automatic(store.dir(song_id), analysis.get("lines") or [])  # fixes are laid back below
        if res:
            analysis["lines"] = res[0]
        else:
            shifted = [{"t": round(max(0.0, l["t"] + offset), 3), "text": l["text"]} for l in synced]
            analysis["lines"] = with_line_ends(shifted, voiced, analysis["hop"], analysis["duration"])
        analysis["lyrics"] = {**analysis.get("lyrics", {}), "source": "manual" if lrc else analysis["lyrics"].get("source"),
                              **({"timing": "words"} if res else {})}
        # Word-by-word times. A nudge moves the words already there by the same amount; new lyrics
        # get instant times from the recognised words now and the aligner's in the background.
        retime = False
        if not lrc and len(old_lines) == len(analysis["lines"]):
            for ln, old in zip(analysis["lines"], old_lines):
                if old.get("words") and old.get("text") == ln.get("text"):
                    ln["words"] = [{**w, "t": round(max(0.0, w["t"] + offset), 3),
                                    "e": round(max(0.0, w["e"] + offset), 3)} for w in old["words"]]
        else:
            if lrc and res:  # the pasted lyrics are now the "LRCLIB" times the aligner may fall back on
                analysis["lyrics"]["raw"] = [{"t": l["t"], "text": l["text"]} for l in synced if l.get("text")]
                analysis.setdefault("sync", {})["shift"] = res[1].get("shift", 0.0)
            elif lrc:
                analysis["lyrics"].pop("raw", None)
            analysis = wordsync.update_word_times(store.dir(song_id), analysis, use_model=False, force=True) or analysis
            retime = True
        lyricfix.apply(store.dir(song_id), analysis)  # hand fixes go back on top
        write_json_atomic(store.dir(song_id) / "analysis.json", analysis)
        store.update(song_id, has_lyrics=bool(analysis["lines"]))
        if retime and analysis["lines"]:
            stamp = [(ln.get("text"), ln.get("t")) for ln in analysis["lines"]]

            def align_words():
                try:
                    current = store.analysis(song_id)
                    if not current or [(ln.get("text"), ln.get("t")) for ln in current.get("lines") or []] != stamp:
                        return
                    # Hand fixes off first: a fixed line keeps its "fx" mark through re-timing, so apply() would
                    # keep the instant (no-model) times as its originals and drop the model's.
                    current["lines"] = lyricfix.automatic(store.dir(song_id), current.get("lines") or [])
                    done = wordsync.update_word_times(store.dir(song_id), current, force=True)
                    latest = store.analysis(song_id)  # don't overwrite lyrics edited again meanwhile
                    if done and latest and [(ln.get("text"), ln.get("t")) for ln in latest.get("lines") or []] == stamp:
                        lyricfix.apply(store.dir(song_id), done)
                        write_json_atomic(store.dir(song_id) / "analysis.json", done)
                except Exception:  # noqa: BLE001 - the instant word times stay
                    log.exception("word alignment failed for %s", song_id)

            threading.Thread(target=align_words, name="align-words", daemon=True).start()
        return {"lines": analysis["lines"]}

    @app.put("/api/songs/{song_id}/wordfix")
    async def word_fix(song_id: str, request: Request):
        # One hand fix to word timing: {line, word?, t?, shift?, reset?}. Saved per song and
        # re-applied after any re-timing (lyricfix.py); returns the lines so the UI needn't reload.
        if not valid_id(song_id):
            raise HTTPException(404, "song not found")
        analysis = store.analysis(song_id)
        if not analysis:
            raise HTTPException(404, "song not ready")
        body = await request.json()
        try:
            def num(k):
                return None if body.get(k) is None else float(body[k])
            word = body.get("word")
            lyricfix.edit(store.dir(song_id), analysis, int(body.get("line", -1)),
                          None if word is None else int(word), num("t"), num("shift"), bool(body.get("reset")))
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from exc
        write_json_atomic(store.dir(song_id) / "analysis.json", analysis)
        return {"lines": analysis["lines"]}

    @app.get("/api/songs/{song_id}/audio/{stem}")
    def song_audio(song_id: str, stem: str, shift: int = 0, speed: float = 1.0):
        from .render import STEMS, render

        if stem not in STEMS or not valid_id(song_id):
            raise HTTPException(404, "not found")
        d = store.dir(song_id)
        if not (d / f"{stem}.flac").exists():
            raise HTTPException(404, "audio not ready")
        try:
            path = render(d, stem, shift, speed)
        except Exception as exc:  # noqa: BLE001
            log.exception("render failed")
            raise HTTPException(500, f"Could not prepare that key/speed: {exc}") from exc
        return FileResponse(path, media_type="audio/flac", headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/api/songs/{song_id}/cover")
    def song_cover(song_id: str):
        # Album art is loaded straight from Spotify's CDN by the UI; this keeps a stable URL.
        song = store.get(song_id)
        if not song or not song.get("image"):
            raise HTTPException(404, "no cover")
        return Response(status_code=307, headers={"Location": song["image"]})

    # ---- jobs --------------------------------------------------------------------------------
    @app.get("/api/jobs")
    def list_jobs():
        return {"jobs": [{**j, "label": STAGE_LABELS.get(j["stage"], j["stage"])} for j in jobs.recent()]}

    @app.delete("/api/jobs/{job_id}")
    def cancel_job(job_id: str):
        return {"ok": jobs.cancel(job_id)}

    # ---- takes -------------------------------------------------------------------------------
    @app.post("/api/takes")
    async def save_take(request: Request):
        raw = await request.body()
        if len(raw) > 8 * 1024 * 1024:
            raise HTTPException(413, "take too large")
        take = json.loads(raw)
        song_id = str(take.get("song_id") or "")
        if not store.get(song_id):
            raise HTTPException(404, "song not found")
        take["id"] = uuid.uuid4().hex[:12]
        take["created"] = time.time()
        d = takes_root / song_id
        d.mkdir(parents=True, exist_ok=True)
        write_json_atomic(d / f"{take['id']}.json", take)
        return {"id": take["id"], "created": take["created"]}

    def _take_summary(t: dict) -> dict:
        return {k: t.get(k) for k in ("id", "song_id", "created", "overall", "scores", "mode", "range",
                                      "shift", "speed", "duration_sung", "octave", "feedback")}

    @app.get("/api/songs/{song_id}/takes")
    def song_takes(song_id: str):
        if not valid_id(song_id):
            raise HTTPException(404, "not found")
        d = takes_root / song_id
        out = []
        if d.exists():
            for p in d.glob("*.json"):
                try:
                    out.append(_take_summary(json.loads(p.read_text())))
                except (OSError, ValueError):
                    continue
        out.sort(key=lambda t: t.get("created") or 0)
        return {"takes": out}

    @app.get("/api/takes/recent")
    def recent_takes(limit: int = 30):
        out = []
        for d in takes_root.iterdir():
            if not d.is_dir():
                continue
            for p in d.glob("*.json"):
                try:
                    out.append(_take_summary(json.loads(p.read_text())))
                except (OSError, ValueError):
                    continue
        out.sort(key=lambda t: t.get("created") or 0, reverse=True)
        return {"takes": out[: max(1, min(200, limit))]}

    @app.get("/api/takes/{song_id}/{take_id}")
    def get_take(song_id: str, take_id: str):
        if not valid_id(song_id) or not re.match(r"^[a-f0-9]{12}$", take_id):
            raise HTTPException(404, "not found")
        p = takes_root / song_id / f"{take_id}.json"
        if not p.exists():
            raise HTTPException(404, "not found")
        take = json.loads(p.read_text())
        if take.get("user_refined") and not take.get("held"):
            take["held"] = _held_for(p, take)  # takes re-measured before held notes were fitted (not saved: cheap)
        return {**take, "audio_available": p.with_suffix(".flac").exists()}

    @app.get("/api/held")
    def held_notes(song: str = "", take: str = ""):
        """Why your held notes sink: the breath link and drift picture over all your takes (profile.py).
        With song and take: also that take's held-note fit and the coach's note for it."""
        from . import heldnotes, profile
        out = profile.held_overview(paths.data, settings.all())
        if song and take:
            p = _take_path(song, take)
            t = json.loads(p.read_text())
            held = t.get("held") or (_held_for(p, t) if t.get("user_refined") else None)
            out["take"] = {"held": held, "line": heldnotes.take_line(held, out.get("breath"))}
        return out

    @app.get("/api/high")
    def high_notes():
        """The high-note plan: pitch strip, shift area, every song's key ladder, this week's passaggio song (highnotes.py)."""
        from . import profile
        return profile.high_overview(paths.data, settings.all())

    @app.delete("/api/takes/{song_id}/{take_id}")
    def delete_take(song_id: str, take_id: str):
        if not valid_id(song_id) or not re.match(r"^[a-f0-9]{12}$", take_id):
            raise HTTPException(404, "not found")
        (takes_root / song_id / f"{take_id}.json").unlink(missing_ok=True)
        (takes_root / song_id / f"{take_id}.flac").unlink(missing_ok=True)
        from .selftune import remove_tuned
        remove_tuned(takes_root / song_id, take_id)
        from .besttake import remove_for_take
        remove_for_take(store.dir(song_id), take_id)  # a best version built from it is stale for good
        return {"ok": True}

    # ---- your voice, measured precisely after a take (voice.py) ------------------------------
    # The take's recording is saved (FLAC, a few per song) and its pitch re-measured with CREPE
    # full, one take at a time in the background; the page rescores with the refined line.
    voice_jobs: dict[str, dict] = {}
    voice_lock = threading.Lock()
    voice_sem = threading.Semaphore(1)

    def _take_path(song_id: str, take_id: str) -> Path:
        if not valid_id(song_id) or not re.match(r"^[a-f0-9]{12}$", take_id):
            raise HTTPException(404, "not found")
        p = takes_root / song_id / f"{take_id}.json"
        if not p.exists():
            raise HTTPException(404, "take not found")
        return p

    def _held_for(p: Path, take: dict):
        """Held-note drift, vibrato and loudness slope for a take with a re-measure (heldnotes.py)."""
        from . import voice
        from .profile import Song

        try:
            a = json.loads((paths.data / "songs" / p.parent.name / "analysis.json").read_text())
        except (OSError, ValueError):
            return None
        if not a.get("notes"):
            return None
        try:
            adlib = Song(a, int(take.get("shift") or 0)).adlib
        except (KeyError, TypeError, ValueError, IndexError):
            adlib = None
        return voice.held_summary(a, take, adlib)

    def _refine(p: Path, x, sr: int, offset: float, speed: float):
        import numpy as np

        from . import voice

        key = p.stem
        state = voice_jobs[key]
        with voice_sem:
            state["status"] = "running"
            try:
                take = json.loads(p.read_text())
                user = take.get("user") or {}
                i0, live_c = int(user.get("start") or 0), user.get("cents") or []
                res = voice.analyze(x, sr, i0, i0 + len(live_c), offset=offset, speed=speed,
                                    vocal_range=settings.get("vocal_range"), device=settings.get("device"),
                                    progress=lambda f: state.update(progress=round(0.05 + 0.9 * f, 3)))
                midi = res["midi"]
                live = np.array([c / 100 if c > 0 else np.nan for c in live_c])
                lag, agree, agree0 = voice.align_lag(midi, live)
                # The recording and the live line share one timeline; the live line trails by its own
                # smoothing (~1 frame). A big lag would mean the recording was placed wrong: follow
                # the live line then, which is what you saw while singing.
                shift = lag if abs(lag) >= 3 and agree - agree0 > 0.1 else 0
                if shift > 0:
                    midi = np.concatenate([np.full(shift, np.nan), midi[:-shift]])
                elif shift < 0:
                    midi = np.concatenate([midi[-shift:], np.full(-shift, np.nan)])
                cents = [int(round(m * 100)) if m == m else 0 for m in midi]
                take = json.loads(p.read_text())  # re-read: the page may have updated it meanwhile
                take["user_refined"] = {
                    "start": i0, "cents": cents, "rms": [int(round(max(-90.0, v))) for v in res["rms_db"]],
                    "model": "crepe_full", "lag": lag, "shift": shift, "agreement": round(agree, 3),
                    "agreement_at_0": round(agree0, 3)}
                held = _held_for(p, take)
                if held:
                    take["held"] = held
                write_json_atomic(p, take)
                state.update(status="done", progress=1.0)
            except Exception as exc:  # noqa: BLE001 - the live line stays; say why
                log.exception("voice refine failed for %s", key)
                state.update(status="error", error=str(exc))
            finally:
                from .separation import free_gpu_cache
                free_gpu_cache()  # CREPE full leaves GBs cached on the GPU after each take

    @app.post("/api/takes/{song_id}/{take_id}/voice")
    async def take_voice(song_id: str, take_id: str, request: Request, offset: float = 0.0, speed: float = 1.0):
        import io

        import numpy as np
        import soundfile as sf

        from . import voice

        p = _take_path(song_id, take_id)
        raw = await request.body()
        if len(raw) > 200 * 1024 * 1024:
            raise HTTPException(413, "recording too large")
        try:
            x, sr = sf.read(io.BytesIO(raw), dtype="float32", always_2d=True)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(400, f"could not read the recording: {exc}") from exc
        x = x.mean(axis=1)
        if not (0.25 <= speed <= 2.0) or not np.isfinite(offset) or len(x) < sr * 0.2:
            raise HTTPException(400, "bad recording")
        keep = settings.get("take_audio_keep")
        audio = None
        if keep and keep > 0:
            audio = {**voice.save_recording(p.with_suffix(".flac"), x, sr), "offset": offset, "speed": speed}
            from .selftune import remove_tuned
            remove_tuned(p.parent, take_id)  # a tuned copy of an older recording no longer matches
            take = json.loads(p.read_text())
            take["audio"] = audio
            take.pop("tuned", None)
            write_json_atomic(p, take)
            voice.prune_recordings(p.parent, keep)
        with voice_lock:
            voice_jobs[take_id] = {"status": "queued", "progress": 0.0, "error": None}
        threading.Thread(target=_refine, args=(p, x, sr, offset, speed), daemon=True).start()
        return {"status": "queued", "audio": audio}

    @app.get("/api/takes/{song_id}/{take_id}/voice")
    def take_voice_status(song_id: str, take_id: str):
        p = _take_path(song_id, take_id)
        state = dict(voice_jobs.get(take_id) or {"status": "none", "progress": 0.0, "error": None})
        if state["status"] in ("done", "none"):
            refined = json.loads(p.read_text()).get("user_refined")
            if refined:
                return {**state, "status": "done", "refined": refined}
        return state

    @app.put("/api/takes/{song_id}/{take_id}")
    async def update_take(song_id: str, take_id: str, request: Request):
        # The page rescored the take with the refined pitch line: keep the result, and the live line
        # for comparison.
        p = _take_path(song_id, take_id)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, "expected an object")
        allowed = {"overall", "scores", "stats", "insights", "lines", "byNote", "registers", "vibrato",
                   "lag", "octave", "user", "user_live", "pitch_source", "duration_sung"}
        take = json.loads(p.read_text())
        take.update({k: v for k, v in body.items() if k in allowed})
        write_json_atomic(p, take)
        return {"ok": True}

    @app.get("/api/takes/{song_id}/{take_id}/audio")
    def take_audio(song_id: str, take_id: str):
        p = _take_path(song_id, take_id).with_suffix(".flac")
        if not p.exists():
            raise HTTPException(404, "no recording kept for this take")
        return FileResponse(p, media_type="audio/flac")

    # ---- hear yourself in tune (selftune.py) -------------------------------------------------
    # Your take with each sung note moved onto the melody: rendered on demand in the background
    # (about a second per take, CPU only), and for the practice page's guide vocal also at the key
    # and speed you're practising in. The tuned files live next to the recording and go with it.
    tune_jobs: dict[str, dict] = {}
    tune_lock = threading.Lock()
    tune_sem = threading.Semaphore(1)
    MAX_GUIDE_SHIFT = 5  # further than this from the key you sang it in, your voice stops sounding like you

    def _tune_target(p: Path, shift: int | None, speed: float | None) -> tuple[dict, int, float]:
        from .render import normalize

        take = json.loads(p.read_text())
        take_shift = int(take.get("shift") or 0)
        take_speed = float((take.get("audio") or {}).get("speed") or take.get("speed") or 1.0)
        if shift is None and speed is None:
            return take, 0, 1.0
        shift, speed = normalize(take_shift if shift is None else shift, take_speed if speed is None else speed)
        dshift = shift - take_shift
        if abs(dshift) > MAX_GUIDE_SHIFT:
            raise HTTPException(409, f"That take was sung {abs(dshift)} semitones from this key: too far to move your voice naturally.")
        return take, dshift, round(speed / take_speed, 3)

    def _tune_file(p: Path, take: dict, dshift: int, stretch: float) -> Path | None:
        from . import selftune

        base = selftune.tuned_path(p)
        if not base.exists() or (take.get("tuned") or {}).get("version") != selftune.VERSION:
            return None
        if dshift == 0 and stretch == 1.0:
            return base
        v = selftune.variant_path(p, dshift, stretch)
        return v if v.exists() else None

    def _tune(p: Path, song_id: str, key: str, dshift: int, stretch: float):
        from . import selftune

        state = tune_jobs[key]
        with tune_sem:
            state["status"] = "running"
            try:
                take = json.loads(p.read_text())
                if _tune_file(p, take, 0, 1.0) is None:
                    if not p.with_suffix(".flac").exists():
                        raise ValueError("no recording kept for this take")
                    line = selftune.sung_line(take)
                    if line is None:
                        # The precise pitch line is still being measured: wait for it, else measure here.
                        for _ in range(1200):
                            if (voice_jobs.get(p.stem) or {}).get("status") not in ("queued", "running"):
                                break
                            time.sleep(0.5)
                        take = json.loads(p.read_text())
                        line = selftune.sung_line(take) or _measure_line(p, take)
                    analysis = json.loads((store.dir(song_id) / "analysis.json").read_text())
                    stats = selftune.render(p, analysis, line=line)
                    take = json.loads(p.read_text())  # re-read: the page may have updated it meanwhile
                    take["tuned"] = {**stats, "created": time.time()}
                    write_json_atomic(p, take)
                if dshift or stretch != 1.0:
                    selftune.render_variant(p, dshift, stretch)
                state.update(status="done", stats=take.get("tuned"))
            except Exception as exc:  # noqa: BLE001 - the original take still plays; say why
                log.exception("tuning failed for %s", key)
                state.update(status="error", error=str(exc))

    def _measure_line(p: Path, take: dict):
        import numpy as np
        import soundfile as sf

        from . import voice

        x, sr = sf.read(str(p.with_suffix(".flac")), dtype="float32", always_2d=True)
        audio, user = take.get("audio") or {}, take.get("user") or {}
        i0 = int(user.get("start") or 0)
        with voice_sem:
            try:
                res = voice.analyze(x.mean(axis=1), sr, i0, i0 + len(user.get("cents") or []),
                                    offset=float(audio.get("offset") or 0.0), speed=float(audio.get("speed") or 1.0),
                                    vocal_range=settings.get("vocal_range"), device=settings.get("device"))
            finally:
                from .separation import free_gpu_cache
                free_gpu_cache()
        return i0, np.asarray(res["midi"], dtype=np.float64), 0

    def _tune_state(p: Path, take: dict, key: str, dshift: int, stretch: float) -> dict:
        audio = take.get("audio") or {}
        base = {"take": p.stem, "dshift": dshift, "stretch": stretch,
                # where the file's first sample sits on the played timeline at the requested speed
                "offset": float(audio.get("offset") or 0.0) / stretch}
        if _tune_file(p, take, dshift, stretch) is not None:
            return {**base, "status": "done", "error": None, "stats": take.get("tuned")}
        state = tune_jobs.get(key) or {"status": "none", "error": None}
        if state["status"] == "done":  # finished, but the file has since gone (pruned, re-recorded)
            state = {"status": "none", "error": None}
        return {**base, **state}

    @app.post("/api/takes/{song_id}/{take_id}/tuned")
    def tune_take(song_id: str, take_id: str, shift: int | None = None, speed: float | None = None):
        p = _take_path(song_id, take_id)
        take, dshift, stretch = _tune_target(p, shift, speed)
        if not p.with_suffix(".flac").exists():
            raise HTTPException(404, "no recording kept for this take")
        key = f"{take_id}|{dshift}|{stretch}"
        with tune_lock:
            st = _tune_state(p, take, key, dshift, stretch)
            if st["status"] in ("none", "error"):
                tune_jobs[key] = {"status": "queued", "error": None}
                threading.Thread(target=_tune, args=(p, song_id, key, dshift, stretch), daemon=True).start()
                st = _tune_state(p, take, key, dshift, stretch)
        return st

    @app.get("/api/takes/{song_id}/{take_id}/tuned")
    def tune_status(song_id: str, take_id: str, shift: int | None = None, speed: float | None = None):
        p = _take_path(song_id, take_id)
        take, dshift, stretch = _tune_target(p, shift, speed)
        return _tune_state(p, take, f"{take_id}|{dshift}|{stretch}", dshift, stretch)

    @app.get("/api/takes/{song_id}/{take_id}/tuned/audio")
    def tuned_audio(song_id: str, take_id: str, shift: int | None = None, speed: float | None = None):
        p = _take_path(song_id, take_id)
        take, dshift, stretch = _tune_target(p, shift, speed)
        f = _tune_file(p, take, dshift, stretch)
        if f is None:
            raise HTTPException(404, "not tuned yet")
        return FileResponse(f, media_type="audio/flac")

    @app.get("/api/songs/{song_id}/guide-take")
    def guide_take(song_id: str):
        # Your in-tune guide for the practice page: the best of your recent full takes with a recording.
        from .selftune import pick_guide

        if not valid_id(song_id):
            raise HTTPException(404, "not found")
        d = takes_root / song_id
        return {"take": pick_guide(d) if d.exists() else None, "max_shift": MAX_GUIDE_SHIFT}

    # ---- your best version (besttake.py) -----------------------------------------------------
    # The best take of each lyric line stitched together and mixed with the instrumental, one per key
    # you've sung the song in. Built on demand in the background (one at a time); listing is cheap.
    best_jobs: dict[str, dict] = {}
    best_lock = threading.Lock()
    best_sem = threading.Semaphore(1)

    def _best_state(song_id: str) -> list[dict]:
        from . import besttake

        d = store.dir(song_id)
        try:
            analysis = json.loads((d / "analysis.json").read_text())
        except (OSError, ValueError):
            return []
        groups = besttake.state(d, takes_root / song_id, analysis)
        for g in groups:
            job = best_jobs.get(f"{song_id}|{g['shift']}")
            if job and job["status"] in ("building", "error"):
                g["job"] = {"status": job["status"], "error": job.get("error")}
        return groups

    def _best_run(song_id: str, shift: int, key: str):
        from . import besttake

        with best_sem:
            try:
                d = store.dir(song_id)
                besttake.build(d, takes_root / song_id, json.loads((d / "analysis.json").read_text()), shift)
                best_jobs.pop(key, None)
            except Exception as exc:  # noqa: BLE001 - say why on the card
                log.exception("best version failed for %s", song_id)
                best_jobs[key] = {"status": "error", "error": str(exc)}

    @app.get("/api/songs/{song_id}/habits")
    def song_habits(song_id: str):
        # Places where 2+ of your takes agree with each other against the original (habits.py).
        from . import habits

        if not valid_id(song_id):
            raise HTTPException(404, "not found")
        return habits.for_song(paths.data, song_id, ANALYSIS_VERSION)

    @app.get("/api/songs/{song_id}/best")
    def best_version(song_id: str):
        if not valid_id(song_id):
            raise HTTPException(404, "not found")
        return {"versions": _best_state(song_id)}

    @app.post("/api/songs/{song_id}/best")
    def build_best_version(song_id: str, shift: int = 0):
        if not valid_id(song_id):
            raise HTTPException(404, "not found")
        key = f"{song_id}|{shift}"
        with best_lock:
            g = next((g for g in _best_state(song_id) if g["shift"] == shift), None)
            if g is None:
                raise HTTPException(404, "no take with a recording in that key")
            if g["status"] != "ready" and (best_jobs.get(key) or {}).get("status") != "building":
                best_jobs[key] = {"status": "building", "error": None}
                threading.Thread(target=_best_run, args=(song_id, shift, key), daemon=True).start()
        return {"versions": _best_state(song_id)}

    @app.get("/api/songs/{song_id}/best/audio")
    def best_version_audio(song_id: str, shift: int = 0):
        from .besttake import build_path

        if not valid_id(song_id):
            raise HTTPException(404, "not found")
        f = build_path(store.dir(song_id), shift)
        if not f.exists():
            raise HTTPException(404, "not built yet")
        return FileResponse(f, media_type="audio/flac", headers={"Cache-Control": "no-cache"})

    @app.get("/api/best")
    def best_overview():
        # For the Progress page: each song that has takes with recordings, its richest key's version.
        out = {}
        for d in takes_root.iterdir():
            if d.is_dir() and valid_id(d.name) and any(d.glob("*.flac")):
                v = [{k: x for k, x in g.items() if k != "choices"} for g in _best_state(d.name)]  # the card doesn't need them
                if v:
                    out[d.name] = v
        return {"songs": out}

    # ---- singing profile ---------------------------------------------------------------------
    @app.get("/api/profile")
    def singing_profile(take: str | None = None):
        # Your level, skills, strengths, weak spots and a practice plan, recomputed from every
        # saved pitch line against the songs' current analyses (measured takes are cached).
        from .profile import build_profile

        # ?take=<id> adds "progress": what that take did for your level and a next step.
        return build_profile(paths.data, settings.all(), focus=take or None)

    # ---- coach drills ------------------------------------------------------------------------
    # One small JSON file per finished drill session (web/js/coach.js sessionRecord): the Coach page
    # reads them back to pick up each drill's level where you left off and to show your progress.
    drills_root = paths.data / "drills"

    @app.post("/api/drills")
    async def save_drill(request: Request):
        raw = await request.body()
        if len(raw) > 256 * 1024:
            raise HTTPException(413, "drill session too large")
        try:
            s = json.loads(raw)
        except ValueError:
            raise HTTPException(400, "not JSON") from None
        if not isinstance(s, dict) or not re.match(r"^[a-z][a-z0-9_-]{0,31}$", str(s.get("drill") or "")):
            raise HTTPException(400, "drill must be a short name")
        for k in ("level_start", "level_end", "reps", "landed", "great", "duration"):
            if k in s and (isinstance(s[k], bool) or not isinstance(s[k], (int, float))):
                raise HTTPException(400, f"{k} must be a number")
        if not isinstance(s.get("results", []), list) or len(s.get("results", [])) > 200:
            raise HTTPException(400, "results must be a list")
        s["id"] = uuid.uuid4().hex[:12]
        s["created"] = time.time()
        drills_root.mkdir(exist_ok=True)
        write_json_atomic(drills_root / f"{s['id']}.json", s)
        return {"id": s["id"], "created": s["created"]}

    @app.get("/api/drills")
    def list_drills(limit: int = 300, results: bool = False):
        out = []
        for p in drills_root.glob("*.json") if drills_root.exists() else []:
            try:
                s = json.loads(p.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(s, dict):
                if not results:
                    s.pop("results", None)  # the per-rep detail is only needed on request
                out.append(s)
        out.sort(key=lambda s: s.get("created") or 0, reverse=True)
        return {"sessions": out[: max(1, min(1000, limit))]}

    # ---- weak-spot deck and voice load -------------------------------------------------------
    # spots.py: the hardest places from your takes on a spaced schedule (<data>/spots.json, built
    # from your takes on first use). voiceload.py: voiced minutes per day and week.
    @app.get("/api/spots")
    def spots_today(limit: int = 5, all: bool = False):
        from . import spots

        out = spots.today(paths.data, settings.all(), n=max(1, min(20, limit)))
        if all:
            out["deck"] = spots.load_deck(paths.data / "spots.json")["spots"]
        return out

    @app.post("/api/spots/rebuild")
    def spots_rebuild():
        # Forget the schedule and build the deck again from every take (boxes start over).
        from . import spots

        spots.reset(paths.data)
        return spots.today(paths.data, settings.all())

    @app.post("/api/spots/{spot_id}/result")
    async def spots_result(spot_id: str, request: Request):
        from . import spots

        if not re.match(r"^[a-f0-9]{12}$", spot_id):
            raise HTTPException(400, "bad id")
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "not JSON") from None
        if not isinstance(body, dict) or not isinstance(body.get("passed"), bool):
            raise HTTPException(400, "passed must be true or false")
        sp = spots.record_result(paths.data, spot_id, body["passed"])
        if sp is None:
            raise HTTPException(404, "no such spot")
        return {"id": sp["id"], "box": sp["box"], "due": sp["due"]}

    def _voice_summary():
        from . import voiceload
        from .profile import load_takes

        takes, _ = load_takes(paths.data, settings.all())
        sessions = list_drills(limit=1000)["sessions"]
        return voiceload.summary(paths.data, takes, sessions)

    @app.get("/api/voiceload")
    def voice_load():
        return _voice_summary()

    @app.post("/api/voiceload")
    async def voice_load_add(request: Request):
        from . import voiceload

        try:
            body = await request.json()
            if not isinstance(body, dict) or isinstance(body.get("seconds"), bool):
                raise ValueError
            if "goal_min" in body:
                voiceload.set_goal(paths.data, None if body["goal_min"] is None else float(body["goal_min"]))
            if "seconds" in body:
                voiceload.log_seconds(paths.data, str(body.get("source")), float(body["seconds"]))
        except (ValueError, TypeError):
            raise HTTPException(400, "expected {source: 'drill'|'coach', seconds} or {goal_min}") from None
        return _voice_summary()

    # ---- skill checks ------------------------------------------------------------------------
    # One small JSON file per finished skill check (web/js/skillcheck.js checkRecord): the results
    # page and the Profile's history read them back. Stored like the drill sessions.
    checks_root = paths.data / "skillchecks"

    @app.post("/api/skillcheck")
    async def save_skillcheck(request: Request):
        raw = await request.body()
        if len(raw) > 256 * 1024:
            raise HTTPException(413, "skill check too large")
        try:
            c = json.loads(raw)
        except ValueError:
            raise HTTPException(400, "not JSON") from None
        if not isinstance(c, dict) or not isinstance(c.get("metrics"), dict):
            raise HTTPException(400, "expected an object with metrics")
        for k, v in c["metrics"].items():
            if not re.match(r"^[a-z][a-z0-9_]{0,31}$", str(k)) or isinstance(v, bool) or not (v is None or isinstance(v, (int, float))):
                raise HTTPException(400, "metrics must be short names with numbers")
        for k in ("version", "started", "duration"):
            if k in c and (isinstance(c[k], bool) or not isinstance(c[k], (int, float))):
                raise HTTPException(400, f"{k} must be a number")
        if not isinstance(c.get("trials", []), list) or len(c.get("trials", [])) > 200:
            raise HTTPException(400, "trials must be a list")
        c["id"] = uuid.uuid4().hex[:12]
        c["created"] = time.time()
        checks_root.mkdir(exist_ok=True)
        write_json_atomic(checks_root / f"{c['id']}.json", c)
        return {"id": c["id"], "created": c["created"]}

    @app.get("/api/skillcheck")
    def list_skillchecks(limit: int = 200, trials: bool = False):
        out = []
        for p in checks_root.glob("*.json") if checks_root.exists() else []:
            try:
                c = json.loads(p.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(c, dict) and isinstance(c.get("metrics"), dict):
                if not trials:
                    c.pop("trials", None)  # the per-trial detail is only needed on request
                out.append(c)
        out.sort(key=lambda c: c.get("created") or 0, reverse=True)
        return {"checks": out[: max(1, min(1000, limit))]}

    @app.get("/api/skillcheck/{check_id}")
    def get_skillcheck(check_id: str):
        if not re.match(r"^[a-f0-9]{12}$", check_id):
            raise HTTPException(400, "bad id")
        p = checks_root / f"{check_id}.json"
        try:
            return json.loads(p.read_text())
        except FileNotFoundError:
            raise HTTPException(404, "no such skill check") from None
        except (OSError, ValueError):
            raise HTTPException(500, "skill check file is damaged") from None

    # ---- local library -----------------------------------------------------------------------
    @app.get("/api/library/status")
    def library_status():
        return library.status()

    @app.post("/api/library/scan")
    def library_scan():
        threading.Thread(target=library.scan, daemon=True).start()
        time.sleep(0.05)
        return library.status()

    @app.post("/api/library/match")
    async def library_match(request: Request):
        body = await request.json()
        tracks = [t for t in (body.get("tracks") or []) if isinstance(t, dict) and t.get("id")][:5000]
        return {"matches": library.match(tracks)}

    # ---- spotify -----------------------------------------------------------------------------
    def spotify_error(exc: SpotifyError):
        return JSONResponse({"detail": str(exc)}, status_code=exc.status if 400 <= exc.status < 600 else 400)

    @app.get("/api/spotify/status")
    def spotify_status():
        out = {"configured": bool(spotify.client_id), "connected": spotify.connected(),
               "redirect_uri": REGISTERED_REDIRECT, "user": None}
        if out["connected"]:
            try:
                out["user"] = spotify.me()
            except SpotifyError as exc:
                out["error"] = str(exc)
                if exc.status == 401:
                    out["connected"] = False
        return out

    @app.post("/api/spotify/login")
    async def spotify_login(request: Request):
        body = await request.json() if request.headers.get("content-length") not in (None, "0") else {}
        try:
            url = spotify.login_url(port)
        except SpotifyError as exc:
            return spotify_error(exc)
        external = bool((body or {}).get("external"))
        state = url.split("state=")[1].split("&")[0]
        spotify._pending[state]["external"] = external  # noqa: SLF001 - remember how to finish
        return {"url": url}

    @app.get("/callback")
    def spotify_callback(code: str | None = None, state: str | None = None, error: str | None = None):
        external = bool(spotify._pending.get(state or "", {}).get("external"))  # noqa: SLF001
        try:
            spotify.handle_callback(code, state, error)
            ok, msg = True, "Spotify is connected."
        except SpotifyError as exc:
            ok, msg = False, str(exc)
        if not external and ok:
            return HTMLResponse('<!doctype html><meta http-equiv="refresh" content="0;url=/#/library">')
        color = "#1ed760" if ok else "#ff6b6b"
        body = (f"<!doctype html><title>Pitchline</title><body style='background:#0d0f14;color:#e9ecf2;"
                f"font:16px -apple-system,system-ui;display:grid;place-items:center;height:100vh;margin:0'>"
                f"<div style='text-align:center;max-width:460px'><div style='font-size:42px;color:{color}'>"
                f"{'✓' if ok else '!'}</div><h2>{html.escape(msg)}</h2><p style='opacity:.7'>"
                f"{'You can close this tab and go back to Pitchline.' if ok else 'Go back to Pitchline and try again.'}"
                f"</p><p><a style='color:#8ab4ff' href='/#/library'>Open Pitchline here instead</a></p></div>")
        return HTMLResponse(body, status_code=200 if ok else 400)

    @app.post("/api/spotify/logout")
    def spotify_logout():
        spotify.logout()
        return {"ok": True}

    def annotate(tracks: list[dict]) -> list[dict]:
        matches = library.match(tracks) if library.entries else {}
        out = []
        for t in tracks:
            song = store.get(f"sp_{t['id']}")
            out.append({**t, "song_status": song.get("status") if song else None,
                        "local": matches.get(t["id"])})
        return out

    def auto_prepare(tracks: list[dict]) -> int:
        """Queue liked songs that have a matching local file (when enabled in Settings)."""
        if not settings.get("auto_prepare_matches"):
            return 0
        queued = 0
        for t in tracks:
            if queued >= 25:  # a gentle batch per refresh; the rest follow next time
                break
            local = t.get("local")
            if not local or t.get("song_status") or not Path(local["path"]).is_file():
                continue
            meta = _clean_meta({**t, "spotify_id": t["id"]})
            _create_song(f"sp_{t['id']}", Path(local["path"]).resolve(), "local", meta)
            t["song_status"] = "queued"
            queued += 1
        return queued

    def ensure_library_scanned(max_age: float = 24 * 3600):
        """Look for your songs in the music folders the first time (then daily), without a click."""
        if not library.scanning and library.folders() and time.time() - library.scanned_at > max_age:
            threading.Thread(target=library.scan, daemon=True).start()
            time.sleep(0.05)

    @app.get("/api/spotify/liked")
    def spotify_liked(refresh: bool = False):
        try:
            data = spotify.liked(refresh=refresh)
        except SpotifyError as exc:
            return spotify_error(exc)
        ensure_library_scanned()
        tracks = annotate(data["tracks"])
        return {**data, "tracks": tracks, "auto_queued": auto_prepare(tracks), "library": library.status()}

    @app.get("/api/spotify/top")
    def spotify_top(time_range: str = "medium_term"):
        if time_range not in ("short_term", "medium_term", "long_term"):
            time_range = "medium_term"
        try:
            return {"tracks": annotate(spotify.top(time_range))}
        except SpotifyError as exc:
            return spotify_error(exc)

    @app.get("/api/spotify/search")
    def spotify_search(q: str):
        try:
            return {"tracks": annotate(spotify.search(q[:200]))}
        except SpotifyError as exc:
            return spotify_error(exc)

    # ---- lyrics for any song (read along before you have its audio) --------------------------
    lyrics_dir = paths.cache / "lyrics"
    lyrics_dir.mkdir(exist_ok=True)

    def lyric_lines(res: dict | None) -> list[str]:
        if not res:
            return []
        raw = [ln["text"] for ln in res["synced"]] if res.get("synced") else (res.get("plain") or "").splitlines()
        out: list[str] = []
        for line in raw:
            line = line.strip()
            if line or (out and out[-1]):  # one blank line between verses, none at the start
                out.append(line)
        while out and not out[-1]:
            out.pop()
        return out

    @app.get("/api/lyrics")
    def lyrics_lookup(title: str, artist: str = "", album: str = "", duration: float | None = None):
        title, artist, album = title.strip()[:200], artist.strip()[:200], album.strip()[:200]
        if not title:
            raise HTTPException(400, "title is required")
        key = hashlib.sha1(f"{title}\n{artist}\n{album}\n{round(duration or 0)}".lower().encode()).hexdigest()
        cache_file = lyrics_dir / f"{key}.json"
        if cache_file.exists():
            try:
                cached = json.loads(cache_file.read_text())
                if cached.get("found") or time.time() - cached.get("fetched_at", 0) < 7 * 86400:
                    return cached
            except (OSError, ValueError):
                pass
        try:
            res = fetch_lrclib(title, artist, album, duration, raise_errors=True)
        except LyricsUnavailable:
            return JSONResponse({"detail": "Couldn't reach LRCLIB.net for lyrics. Check your internet "
                                           "connection and try again."}, status_code=503)
        lines = lyric_lines(res)
        out = {"found": bool(lines), "synced": bool(res and res.get("synced")), "lines": lines,
               "source": "LRCLIB.net", "fetched_at": time.time()}
        write_json_atomic(cache_file, out)
        return out

    # ---- live monitoring through the Mac's headphone jack (native CoreAudio helper) ---------------
    from fastapi import Body

    from .monitor import NativeMonitor, clean as clean_monitor

    monitor = NativeMonitor(settings, paths.data)

    @app.get("/api/monitor")
    def get_monitor():
        return monitor.state()

    @app.put("/api/monitor")
    def put_monitor(body: dict = Body(...)):
        try:
            clean_monitor(body)
        except (TypeError, ValueError):
            raise HTTPException(400, "level, echo and frames must be numbers")
        ok, state = monitor.apply(body)
        if not ok:
            return JSONResponse({**state, "detail": state.get("error") or "Live monitoring couldn't start."},
                                status_code=409)
        return state

    # ---- startup -----------------------------------------------------------------------------
    jobs.resume_interrupted()
    # Saved takes get one-time corrections when a scoring bug is fixed (originals kept in the take).
    from . import takefix
    threading.Thread(target=takefix.run, args=(paths.data, settings), daemon=True).start()
    # Songs analysed with an older melody tracker or word aligner are brought up to date in the
    # background, one at a time and without re-separating (freshen.py).
    from . import freshen
    threading.Thread(target=freshen.run, args=(store, jobs, settings), name="freshen", daemon=True).start()

    # ---- web UI ------------------------------------------------------------------------------
    dev_dir = os.environ.get("PITCHLINE_DEV_DIR")
    if dev_dir and Path(dev_dir).is_dir():  # test fixtures (simulated singers) during development
        app.mount("/dev-files", StaticFiles(directory=dev_dir), name="dev")

    if web_dir.exists():
        @app.get("/")
        def index():
            return FileResponse(web_dir / "index.html", headers={"Cache-Control": "no-cache"})

        app.mount("/", StaticFiles(directory=str(web_dir)), name="web")

    app.state.store = store
    app.state.jobs = jobs
    app.state.settings = settings
    app.state.spotify = spotify
    app.state.library = library
    app.state.monitor = monitor
    return app


def cleanup_uploads(paths: Paths):
    for p in paths.uploads.glob("incoming-*"):
        try:
            p.unlink()
        except OSError:
            pass


__all__ = ["create_app", "cleanup_uploads"]
