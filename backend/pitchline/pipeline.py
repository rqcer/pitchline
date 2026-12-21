"""Song analysis pipeline: decode -> separate -> pitch -> lyrics + word timing -> notes -> key/tempo -> analysis.json."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Callable

import numpy as np

from . import ANALYSIS_VERSION, align, leadmelody, lyricfix, wordsync
from .audio_io import decode, read_audio, write_flac
from .config import write_json_atomic
from .keydetect import detect as detect_harmony
from .lyrics import auto_offset, fetch_lrclib, sidecar_lrc, with_line_ends
from .notes import fix_harmonic_errors, group_phrases, mark_unsure, melody_range, segment_notes
from .pitch import HOP_S, MELODY_VERSION, extract_reference, repair_octaves, salience_at
from .separation import pick_device, separate
from .wordsync import SYNC_VERSION

log = logging.getLogger(__name__)

SR = 44100
# (stage, start_fraction, end_fraction) for the overall progress bar.
STAGES = {
    "decode": (0.0, 0.03),
    "separate": (0.03, 0.72),
    "pitch": (0.72, 0.86),
    "lyrics": (0.86, 0.88),
    "words": (0.88, 0.92),
    "harmony": (0.92, 0.95),
    "align": (0.95, 0.99),
    "finish": (0.99, 1.0),
}
STAGE_LABELS = {
    "queued": "Waiting in line",
    "download": "Downloading YouTube audio",
    "decode": "Reading the audio file",
    "separate": "Splitting vocals from the instrumental",
    "pitch": "Tracing the singer's melody",
    "harmony": "Detecting key, tuning and tempo",
    "lyrics": "Finding lyrics",
    "align": "Timing each word of the lyrics",
    "words": "Timing the lyrics to the singing",
    "finish": "Saving",
}


from .errors import Cancelled  # noqa: E402  (re-exported for callers)


def _pack_cents(midi: np.ndarray) -> list[int]:
    """MIDI float array (NaN = unvoiced) -> integer cents above MIDI 0 (0 = unvoiced)."""
    out = np.where(np.isnan(midi), 0, np.round(midi * 100.0))
    return out.astype(np.int32).tolist()


def analyze(source: str | Path, out_dir: str | Path, meta: dict | None = None,
            model: str = "htdemucs_ft", device: str = "auto", fetch_lyrics: bool = True,
            progress: Callable[[str, float], None] | None = None,
            cancelled: Callable[[], bool] | None = None, lead: bool = False,
            lyrics: dict | None = None) -> dict:
    """Analyse one song. Writes instrumental.flac, vocals.flac and analysis.json into out_dir.

    lead: with a RoFormer model, also split the lead singer from backing vocals (lead.flac) and take
    the melody from the lead, so harmonies and ad-libs aren't scored as melody.
    lyrics: lyrics to use instead of looking them up ({"source", "synced"?, "plain"?}), e.g. ones you pasted.
    """
    meta = meta or {}
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    timings: dict[str, float] = {}

    def report(stage: str, frac: float = 0.0):
        if cancelled and cancelled():
            raise Cancelled()
        if progress:
            a, b = STAGES[stage]
            progress(stage, a + (b - a) * max(0.0, min(1.0, frac)))

    t0 = time.time()
    report("decode")
    mix = decode(source, SR, 2)
    duration = mix.shape[1] / SR
    if duration < 5:
        raise RuntimeError("This file is shorter than 5 seconds; is it really a song?")
    if duration > 20 * 60:
        raise RuntimeError("This file is longer than 20 minutes; Pitchline works on single songs.")
    timings["decode"] = time.time() - t0

    t0 = time.time()
    report("separate")
    dev = pick_device(device)
    stems = separate(mix, SR, model=model, device=dev, progress=lambda f: report("separate", f), lead=lead)
    vocals, inst = stems["vocals"], stems["instrumental"]
    write_flac(out / "instrumental.flac", inst, stems["sr"])
    write_flac(out / "vocals.flac", vocals, stems["sr"])
    # With the lead singer split out, the melody you're scored against comes from the lead (merged
    # with the full vocal by leadmelody.merge once the lyrics are timed). What you hear (guide and
    # music) is unchanged, and the lyrics are timed on all the vocals (more words are heard that way).
    lead_audio = stems.get("lead")
    if lead_audio is not None:
        write_flac(out / "lead.flac", lead_audio, stems["sr"])
    timings["separate"] = time.time() - t0

    t0 = time.time()
    report("pitch")
    parts = 2 if lead_audio is not None else 1
    ref = extract_reference(vocals, stems["sr"], device=stems["device"],
                            progress=lambda f: report("pitch", f / parts))
    ref_lead = None
    if lead_audio is not None:
        ref_lead = extract_reference(lead_audio, stems["sr"], device=stems["device"],
                                     progress=lambda f: report("pitch", 0.5 + f / 2))
    timings["pitch"] = time.time() - t0

    t0 = time.time()
    report("lyrics")
    lyr = lyrics or sidecar_lrc(source)
    if lyr is None and fetch_lyrics and meta.get("title"):
        artists = meta.get("artists") or []
        lyr = fetch_lrclib(meta["title"], artists[0] if artists else "", meta.get("album", ""),
                           meta.get("duration") or duration)
    timings["lyrics"] = time.time() - t0

    # Time the lyrics to the words actually sung (macOS on-device speech recognition on the vocal
    # track). The heard words also show where the vocal track really is singing, so instrument
    # sounds that leaked into it are dropped from the melody before notes are made.
    t0 = time.time()
    report("words")
    locale = wordsync.guess_locale((lyr or {}).get("plain", ""))
    words = wordsync.transcribe(out / "vocals.flac", locale)
    if words:
        wordsync.save_words(out, words, locale)
    # Whisper hears more of fast or densely worded singing: more anchors for word timing (align.py).
    heard2 = wordsync.whisper_words(out, vocals, stems["sr"], locale, stems["device"], cancelled,
                                    fresh=True) if lyr else None
    voiced = ~np.isnan(ref["midi"])
    lines, lyrics_info, stats, res = [], {"source": None}, {}, None
    if words and lyr and lyr.get("synced"):
        res = wordsync.align(lyr["synced"], words, duration, True, voiced, HOP_S)
    elif words and lyr and lyr.get("plain"):
        res = wordsync.align(wordsync.plain_lines(lyr["plain"]), words, duration, False, voiced, HOP_S)
    if res:
        lines, stats = res
        lyrics_info = {"source": lyr["source"], "offset": 0.0, "plain": lyr.get("plain", ""), "timing": "words",
                       "raw": [{"t": l["t"], "text": l["text"]} for l in (lyr.get("synced") or [])]}
    elif lyr and lyr.get("synced"):
        off = auto_offset(lyr["synced"], voiced, HOP_S)
        shifted = [{"t": round(l["t"] + off, 3), "text": l["text"]} for l in lyr["synced"]]
        lines = with_line_ends(shifted, voiced, HOP_S, duration)
        lyrics_info = {"source": lyr["source"], "offset": off, "plain": lyr.get("plain", ""), "timing": "lrc"}
    elif lyr:
        lyrics_info = {"source": lyr["source"], "offset": 0.0, "plain": lyr.get("plain", "")}
    melody = {"source": "vocals"}
    tracker = ref.get("tracker")
    if ref_lead is not None:
        ref, melody = leadmelody.merge(ref, ref_lead, lines, HOP_S, wordsync.is_adlib)
    melody.update(tracker=tracker, version=MELODY_VERSION)
    removed = 0.0
    if words:
        ref["midi"], removed = wordsync.remove_leaks(ref["midi"], vocals.mean(axis=0), stems["sr"], HOP_S, words, lines)
    sync = {"version": SYNC_VERSION, "engine": "apple-speech" if words else None, "locale": locale,
            "words": len(words or []), **stats, "leaks_removed_s": round(removed, 2)}
    timings["words"] = time.time() - t0

    t0 = time.time()
    report("harmony")
    inst_mono = inst.mean(axis=0)
    rough_notes = _repair_octaves(ref)
    harmony = detect_harmony(inst_mono, stems["sr"], rough_notes)
    tuning = harmony["tuning_cents"]
    notes = mark_unsure(segment_notes(ref["midi"], tuning, rms_db=ref["rms_db"]), ref.get("sal_at"))
    phrases = group_phrases(notes)
    timings["harmony"] = time.time() - t0

    # Every lyric word gets its own start and end (forced alignment of the lyrics to the vocal
    # track, anchored on the recognised words; see align.py), for word-by-word highlighting.
    t0 = time.time()
    report("align")
    if lines:
        raw = [l for l in ((lyr or {}).get("synced") or []) if l.get("text")]
        alt = [l["t"] + stats.get("shift", 0.0) for l in raw] if res and len(raw) == len(lines) else None
        lines, sync["word_timing"] = align.time_words(
            lines, words, vocals, stems["sr"], notes, ~np.isnan(ref["midi"]), HOP_S, duration,
            stems["device"], progress=lambda f: report("align", f), cancelled=cancelled, alt_t=alt, heard2=heard2,
            # lines still at LRCLIB's times (too little heard to re-time them) get the second look too
            params={"refit_lines": True} if lyrics_info.get("timing") == "lrc" else None)
    timings["align"] = time.time() - t0

    report("finish")
    analysis = {
        "version": ANALYSIS_VERSION,
        "duration": round(duration, 3),
        "hop": HOP_S,
        "ref": {
            "cents": _pack_cents(ref["midi"]),
            "conf": np.round(ref["conf"] * 100).astype(np.int32).tolist(),
            "rms": np.round(np.maximum(ref["rms_db"], -90.0)).astype(np.int32).tolist(),
            "gate_db": round(ref["gate_db"], 1),
        },
        "notes": notes,
        "phrases": phrases,
        "lines": lines,
        "lyrics": lyrics_info,
        "sync": sync,
        "key": harmony["key"],
        "key_alternatives": harmony["alternatives"],
        "key_changes": harmony["key_changes"],
        "tuning_cents": tuning,
        "tempo": harmony["tempo"],
        "beats": harmony["beats"],
        "range": melody_range(notes),
        "separation": {"model": stems["model"], "device": stems["device"],
                       "lead": stems.get("lead") is not None},
        "melody": melody,
        "timings": {k: round(v, 2) for k, v in timings.items()},
        "created": time.time(),
    }
    lyricfix.apply(out, analysis)  # hand fixes to word timing survive a re-analysis
    write_json_atomic(out / "analysis.json", analysis)
    report("finish", 1.0)
    return analysis


def _repair_octaves(ref: dict) -> list[dict]:
    """Harmonic and octave repairs on the (leak-filtered) contour, in place, checked against the
    tracker's salience map. Returns first-pass notes (no tuning): they feed the key detector."""
    sal = ref.pop("sal", None)
    rough = segment_notes(ref["midi"], 0.0)
    ref["midi"], rough = fix_harmonic_errors(ref["midi"], rough, sal=sal)
    ref["midi"] = repair_octaves(ref["midi"], sal)
    ref["sal_at"] = salience_at(sal, ref["midi"])  # for mark_unsure; the map itself is freed
    return rough


def refresh_melody(song_dir: str | Path, analysis: dict, device: str = "auto",
                   progress: Callable[[float], None] | None = None) -> dict:
    """Re-trace an analysed song's melody with the current tracker from its saved vocals.flac (and
    lead.flac), without separating again: about 0.3x the song's length (CREPE full) instead of a full
    re-analysis.

    Lyrics and word timing, tuning and tempo are kept; the melody contour, notes, phrases and range
    are replaced, using the same steps as analyze(), and the key is detected again (it also reads the
    melody's notes) when instrumental.flac is there. Returns the updated analysis (the caller saves it).
    """
    d = Path(song_dir)
    t0 = time.time()
    vocals, sr = read_audio(d / "vocals.flac")
    dev = pick_device(device)
    lead_path = d / "lead.flac"
    use_lead = lead_path.exists() and bool((analysis.get("separation") or {}).get("lead"))
    parts = 2 if use_lead else 1
    ref = extract_reference(vocals, sr, device=dev, progress=(lambda f: progress(f / parts)) if progress else None)
    tracker = ref.get("tracker")
    lines = [ln for ln in (analysis.get("lines") or []) if ln.get("text")]
    melody = {"source": "vocals"}
    if use_lead:
        lead, lsr = read_audio(lead_path)
        ref_lead = extract_reference(lead, lsr, device=dev,
                                     progress=(lambda f: progress(0.5 + f / 2)) if progress else None)
        ref, melody = leadmelody.merge(ref, ref_lead, lines, HOP_S, wordsync.is_adlib)
    melody.update(tracker=tracker, version=MELODY_VERSION)
    words = wordsync.load_words(d)
    removed = 0.0
    if words:
        ref["midi"], removed = wordsync.remove_leaks(ref["midi"], vocals.mean(axis=0), sr, HOP_S, words, lines)
    rough = _repair_octaves(ref)
    notes = mark_unsure(segment_notes(ref["midi"], float(analysis.get("tuning_cents") or 0.0), rms_db=ref["rms_db"]),
                        ref.get("sal_at"))
    out = dict(analysis)
    if (d / "instrumental.flac").exists():
        try:
            inst, isr = read_audio(d / "instrumental.flac")
            harmony = detect_harmony(inst.mean(axis=0), isr, rough)
            out.update(key=harmony["key"], key_alternatives=harmony["alternatives"],
                       key_changes=harmony["key_changes"])
        except Exception:  # noqa: BLE001 - keep the saved key rather than fail the update
            log.warning("key detection failed during the melody refresh", exc_info=True)
    out["ref"] = {
        "cents": _pack_cents(ref["midi"]),
        "conf": np.round(ref["conf"] * 100).astype(np.int32).tolist(),
        "rms": np.round(np.maximum(ref["rms_db"], -90.0)).astype(np.int32).tolist(),
        "gate_db": round(ref["gate_db"], 1),
    }
    out["notes"] = notes
    out["phrases"] = group_phrases(notes)
    out["range"] = melody_range(notes)
    out["melody"] = melody
    if isinstance(out.get("sync"), dict):
        out["sync"] = {**out["sync"], "leaks_removed_s": round(removed, 2)}
    out["timings"] = {**(out.get("timings") or {}), "pitch": round(time.time() - t0, 2)}
    return out


def _cli():
    import argparse
    import json

    from .config import Paths

    logging.basicConfig(level=logging.INFO)
    wordsync.configure(Paths().data)  # model caches and the speech helper live in the app's data folder
    align.configure(Paths().models)
    from .separation import configure as configure_separation

    configure_separation(Paths().models)
    ap = argparse.ArgumentParser(description="Analyse a song file (for testing).")
    ap.add_argument("source")
    ap.add_argument("out")
    ap.add_argument("--model", default="htdemucs")
    ap.add_argument("--device", default="auto")
    ap.add_argument("--title", default="")
    ap.add_argument("--artist", default="")
    args = ap.parse_args()
    meta = {"title": args.title, "artists": [args.artist] if args.artist else []}
    last = [None]

    def prog(stage, frac):
        if stage != last[0]:
            print(f"  {frac*100:5.1f}%  {STAGE_LABELS.get(stage, stage)}", flush=True)
            last[0] = stage

    t = time.time()
    a = analyze(args.source, args.out, meta, model=args.model, device=args.device, progress=prog)
    summary = {k: a[k] for k in ("duration", "key", "tuning_cents", "tempo", "range", "timings", "separation")}
    summary["notes"] = len(a["notes"])
    summary["lines"] = len(a["lines"])
    print(json.dumps(summary, indent=1))
    print(f"total {time.time()-t:.1f}s")


if __name__ == "__main__":
    _cli()
