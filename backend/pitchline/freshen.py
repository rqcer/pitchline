"""Keep saved songs on the current melody tracker and word aligner without a full re-analysis.

When pitch.MELODY_VERSION or align.VERSION moves on, songs analysed at the current ANALYSIS_VERSION
are brought up to date in the background after startup, one at a time, from what is already saved
(vocals.flac, words.json, the lyric lines): no re-separation, roughly 10-90 s a song. Songs on an
older ANALYSIS_VERSION are left to the library's "Update" (a full re-analysis). A song whose lyrics
change while it is being updated is left alone and retried at the next start; hand fixes to word
timing (lyricfix) are laid back on top just before saving."""
from __future__ import annotations

import logging
import time

from . import ANALYSIS_VERSION, align, lyricfix, wordsync
from .config import write_json_atomic
from .pitch import MELODY_VERSION

log = logging.getLogger(__name__)


def stale(analysis: dict | None) -> tuple[bool, bool]:
    """(the melody needs re-tracing, the word times need re-aligning), for an analysis at the current
    ANALYSIS_VERSION; (False, False) for anything else."""
    if not analysis or analysis.get("version") != ANALYSIS_VERSION:
        return False, False
    mel = (analysis.get("melody") or {}).get("version")
    timing = (analysis.get("sync") or {}).get("word_timing") or {}
    wt = timing.get("version")
    has_lines = any(ln.get("text") for ln in analysis.get("lines") or [])
    # "anchors" = Save lyrics' instant no-model times, left for good when its background model pass was
    # dropped (a line fixed meanwhile) or the app quit first.
    return (isinstance(mel, int) and mel < MELODY_VERSION,
            has_lines and isinstance(wt, int) and (wt < align.VERSION or timing.get("engine") == "anchors"))


def _stamp(analysis: dict | None) -> list:
    # What a lyrics edit changes, including a whole-song shift (same texts, new starts), and a re-analysis
    # swapped in meanwhile ("created"); a hand fix is re-applied before saving anyway.
    a = analysis or {}
    return [a.get("created")] + [(ln.get("text"), ln.get("t")) for ln in a.get("lines") or []]


def freshen_song(song_dir, analysis: dict, device: str = "auto") -> dict | None:
    """The song's analysis brought up to date (not saved), or None when nothing was stale."""
    from .pipeline import refresh_melody  # pipeline imports torch-heavy modules; only when needed

    mel, words = stale(analysis)
    if not (mel or words):
        return None
    if mel:
        analysis = refresh_melody(song_dir, analysis, device=device)
    # A new melody changes the voiced frames the aligner leans on, so words follow it.
    return wordsync.update_word_times(song_dir, analysis, device=device, force=mel) or analysis


def run(store, jobs, settings, delay: float = 20.0, poll: float = 5.0) -> int:
    """One pass over the library, for a daemon thread at startup. Waits `delay` so the app opens
    first and gives way to analysis jobs, which need the GPU more. Returns how many songs changed."""
    time.sleep(delay)
    changed = 0
    for song in store.list():
        sid = song.get("id")
        if not sid or song.get("status") != "ready":
            continue
        analysis = store.analysis(sid)
        mel, words = stale(analysis)
        if not (mel or words):
            continue
        while jobs.active():  # a song being imported or re-analysed goes first
            time.sleep(poll)
        t0 = time.time()
        stamp = _stamp(analysis)
        try:
            new = freshen_song(store.dir(sid), analysis, settings.get("device") or "auto")
        except Exception:  # noqa: BLE001 - one song failing must not stop the rest
            log.exception("could not bring %s up to date", sid)
            continue
        if new is None:
            continue
        latest = store.analysis(sid)
        if latest is None or latest.get("version") != analysis.get("version") or _stamp(latest) != stamp:
            log.info("left %s for next time: it changed while being updated", sid)
            continue
        lyricfix.apply(store.dir(sid), new)
        write_json_atomic(store.dir(sid) / "analysis.json", new)
        # The library card shows the key and range; a re-traced melody can re-detect both.
        key = (new.get("key") or {}).get("name")
        store.update(sid, range=new.get("range"), has_lyrics=bool(new.get("lines")), **({"key": key} if key else {}))
        changed += 1
        log.info("brought %s up to date (melody %s, words %s) in %.0f s", sid, mel, words, time.time() - t0)
    if changed:
        log.info("brought %d songs up to the current melody and word timing", changed)
    from .separation import free_gpu_cache
    free_gpu_cache()   # an idle engine kept the pass's unused GPU cache (GBs after a melody pass) until quit
    return changed
