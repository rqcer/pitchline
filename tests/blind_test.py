"""Pitch (blind): the profile shows pitch over blind takes only, and the level does not change.

    PYTHONPATH=backend python tests/blind_test.py
"""

import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from pitchline import profile as pf  # noqa: E402
from profile_test import write_data  # noqa: E402

FAILED = []


def check(label, ok):
    print(f"  {'ok ' if ok else 'FAIL'} {label}")
    if not ok:
        FAILED.append(label)


def tag(root: Path, feedback_for):
    """Set `feedback` on saved takes: feedback_for(song_id, index) -> 'blind' | 'notes' | None."""
    for sd in sorted((root / "takes").iterdir()):
        for j, p in enumerate(sorted(sd.glob("*.json"))):
            t = json.loads(p.read_text())
            fb = feedback_for(sd.name, j)
            if fb:
                t["feedback"] = fb
            p.write_text(json.dumps(t))


settings = {"octave_flexible": True, "vocal_range": {"low": 45, "high": 66}}
root = Path(tempfile.mkdtemp(prefix="pl-blind-"))
try:
    # Songs 0-1 are sung cleanly with the line, songs 2-3 sloppily (jumps land short, scooped), tagged
    # blind on the second take of each.
    write_data(root, [[{"noise": 4}, {"noise": 4}], [{"noise": 4}, {"noise": 4}],
                      [{"noise": 30}, {"noise": 30}], [{"noise": 30}, {"noise": 30}]])
    before = pf.build_profile(root, settings)
    check("no feedback field: no blind pitch", before["pitch_blind"] is None)

    tag(root, lambda sid, j: "blind" if sid in ("song_2", "song_3") and j == 1 else ("notes" if j == 1 else None))
    after = pf.build_profile(root, settings)
    pb = after["pitch_blind"]
    check("blind takes give a blind pitch", pb is not None and pb["takes"] == 2 and pb["songs"] == 2)
    pitch = next(s for s in after["skills"] if s["key"] == "pitch")["value"]
    check("blind pitch is below the all-takes pitch here (the blind takes were the sloppy ones)", pb["value"] < pitch)
    check("notes-only takes are not counted as blind", pb["takes"] == 2)
    check("the level, its index and every skill are unchanged by the tags",
          after["level"]["index"] == before["level"]["index"] and after["skills"] == before["skills"])
    json.dumps(after, allow_nan=False)

    # Blind loop passes are not full takes: they stay out of it, like they stay out of Pitch.
    tag(root, lambda sid, j: "blind")
    for p in (root / "takes" / "song_0").glob("*.json"):
        t = json.loads(p.read_text())
        t["mode"] = "loop"
        p.write_text(json.dumps(t))
    loops = pf.build_profile(root, settings)
    check("blind loop takes are left out", loops["pitch_blind"]["songs"] == 3)
finally:
    shutil.rmtree(root, ignore_errors=True)
print(f"{'FAILED: ' + ', '.join(FAILED) if FAILED else 'all passed'}")
sys.exit(1 if FAILED else 0)
