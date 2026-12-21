"""Score a traced melody against ground truth (made by scripts/make_eval_set.py).

Frame metrics follow mir_eval.melody, note metrics follow mir_eval.transcription (written out here so
nothing extra needs installing):
  vr / vfa    voicing recall / false alarm: singing frames traced as sung / silent frames traced as sung
  rpa / rca   raw pitch / chroma accuracy: singing frames traced within 50 cents (chroma: any octave)
  oct         octave errors: share of frames traced in both where the pitch is right but the octave wrong
  oa          overall accuracy: frames right about both voicing and pitch
  note_f      note F-measure, onset within 50 ms and pitch within 50 cents
  note_f_off  ... and offset within max(50 ms, 20% of the note's length)
  tgt         the note targets you are scored against: share of sung frames inside written notes whose
              target is the written note (in its octave); tgt_fa: share of silent frames given a target

Usage:  python scripts/eval_melody.py EVALSET_DIR [--stem vocal|sep_vocals]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))


def truth_arrays(truth: dict) -> np.ndarray:
    return np.array([np.nan if v is None else v for v in truth["f0"]], dtype=float)


def frame_metrics(est: np.ndarray, ref: np.ndarray) -> dict:
    n = min(len(est), len(ref))
    est, ref = est[:n], ref[:n]
    rv, ev = ~np.isnan(ref), ~np.isnan(est)
    both = rv & ev
    d = np.full(n, np.inf)
    d[both] = (est[both] - ref[both]) * 100.0
    fold = np.full(n, np.inf)
    fold[both] = np.abs(d[both] - 1200.0 * np.round(d[both] / 1200.0))
    raw_ok = both & (np.abs(d) <= 50)
    chroma_ok = both & (fold <= 50)
    return {
        "vr": both.sum() / max(1, rv.sum()),
        "vfa": (ev & ~rv).sum() / max(1, (~rv).sum()),
        "rpa": raw_ok.sum() / max(1, rv.sum()),
        "rca": chroma_ok.sum() / max(1, rv.sum()),
        "oct": (chroma_ok & ~raw_ok).sum() / max(1, both.sum()),
        "oa": (raw_ok.sum() + (~rv & ~ev).sum()) / max(1, n),
    }


def _match(hits: list[list[int]], n_est: int) -> int:
    """Size of a maximum bipartite matching (Kuhn's augmenting paths)."""
    owner = [-1] * n_est

    def augment(i, seen):
        for j in hits[i]:
            if j in seen:
                continue
            seen.add(j)
            if owner[j] < 0 or augment(owner[j], seen):
                owner[j] = i
                return True
        return False

    sys.setrecursionlimit(max(10000, 4 * len(hits)))
    return sum(augment(i, set()) for i in range(len(hits)))


def note_metrics(est: list[dict], ref: list[dict], onset_tol=0.05, pitch_tol=0.5, off_ratio=0.2,
                 off_min=0.05, tuning=0.0) -> dict:
    """est: pipeline notes [{s, e, n}] (pitch = n + tuning/100); ref: [{s, e, midi}]."""
    out = {}
    for with_off in (False, True):
        hits = []
        for r in ref:
            row = []
            tol = max(off_min, off_ratio * (r["e"] - r["s"]))
            for j, e in enumerate(est):
                if abs(e["s"] - r["s"]) > onset_tol:
                    continue
                if abs(e["n"] + tuning / 100.0 - r["midi"]) > pitch_tol:
                    continue
                if with_off and abs(e["e"] - r["e"]) > tol:
                    continue
                row.append(j)
            hits.append(row)
        m = _match(hits, len(est))
        p, r = m / max(1, len(est)), m / max(1, len(ref))
        key = "note_f_off" if with_off else "note_f"
        out[key] = 2 * p * r / max(1e-9, p + r)
        if not with_off:
            out["note_p"], out["note_r"] = p, r
    return out


def target_metrics(est: list[dict], ref: list[dict], f0: np.ndarray, hop=0.01, tuning=0.0) -> dict:
    n = len(f0)
    tgt = np.full(n, np.nan)
    for e in est:
        tgt[max(0, int(round(e["s"] / hop))):min(n, int(round(e["e"] / hop)))] = e["n"] + tuning / 100.0
    want = np.full(n, np.nan)
    for r in ref:
        want[max(0, int(round(r["s"] / hop))):min(n, int(round(r["e"] / hop)))] = r["midi"]
    sung = ~np.isnan(f0) & ~np.isnan(want)
    silent = np.isnan(f0) & np.isnan(want)
    return {"tgt": (sung & (np.abs(tgt - want) < 0.5)).sum() / max(1, sung.sum()),
            "tgt_cov": (sung & ~np.isnan(tgt)).sum() / max(1, sung.sum()),
            "tgt_fa": (silent & ~np.isnan(tgt)).sum() / max(1, silent.sum())}


def melody_notes(midi: np.ndarray, tuning: float = 0.0) -> tuple[np.ndarray, list[dict]]:
    """Notes the way the pipeline makes them (harmonic-error repair, octave repair, segmentation)."""
    from pitchline.notes import fix_harmonic_errors, segment_notes
    from pitchline.pitch import repair_octaves

    rough = segment_notes(midi, 0.0)
    midi, rough = fix_harmonic_errors(midi, rough)
    midi = repair_octaves(midi)
    return midi, segment_notes(midi, tuning)


def evaluate(midi: np.ndarray, truth: dict) -> dict:
    f0 = truth_arrays(truth)
    midi2, notes = melody_notes(midi)
    res = frame_metrics(midi2, f0)
    res.update(note_metrics(notes, truth["notes"]))
    res.update(target_metrics(notes, truth["notes"], f0))
    return res


COLS = ("vr", "vfa", "rpa", "rca", "oct", "oa", "note_f", "note_f_off", "tgt", "tgt_fa")


def table(rows: dict[str, dict]) -> str:
    out = [f"{'condition':22s} " + " ".join(f"{c:>10s}" for c in COLS)]
    for name, r in rows.items():
        out.append(f"{name:22s} " + " ".join(f"{100 * r[c]:10.1f}" for c in COLS))
    return "\n".join(out)


def main():
    import soundfile as sf

    from pitchline.pitch import extract_reference

    ap = argparse.ArgumentParser()
    ap.add_argument("evalset", type=Path)
    ap.add_argument("--stem", default="vocal", help="vocal (clean) or sep_vocals (after separation)")
    ap.add_argument("--device", default="cpu")
    args = ap.parse_args()
    rows, agg = {}, {}
    t_total = 0.0
    for d in sorted(p.parent for p in args.evalset.rglob("truth.json")):
        wav = d / f"{args.stem}.wav"
        if not wav.exists():
            continue
        truth = json.loads((d / "truth.json").read_text())
        audio, sr = sf.read(wav, dtype="float32", always_2d=True)
        t0 = time.time()
        ref = extract_reference(audio.T, sr, device=args.device)
        t_total += time.time() - t0
        r = evaluate(ref["midi"], truth)
        rows[str(d.relative_to(args.evalset))] = r
        for k, v in r.items():
            agg.setdefault(truth["cond"], {}).setdefault(k, []).append(v)
    mean = {c: {k: float(np.mean(v)) for k, v in m.items()} for c, m in agg.items()}
    mean["ALL"] = {k: float(np.mean([m[k] for m in mean.values()])) for k in COLS}
    print(table(mean))
    print(f"tracking time {t_total:.1f}s")


if __name__ == "__main__":
    main()
