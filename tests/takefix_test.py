"""takefix: old takes get their entrance timing re-measured once, keeping the original numbers.

Uses a copy of real takes when the scratch test data exists (it isn't shipped with the app)."""
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from pitchline import takefix  # noqa: E402

DATA = Path("/private/tmp/claude-501/s/697996921715/scratchpad/testdata")


class S(dict):
    def get(self, k, d=None):
        return super().get(k, d)


def main():
    assert takefix._overall({"pitch": 80, "timing": 60, "stability": 70, "coverage": 90, "expression": None}) == round(
        (0.45 * 80 + 0.15 * 60 + 0.15 * 70 + 0.15 * 90) / 0.9)
    print("  ok  overall uses scoring.js weights over the parts that exist")
    if not DATA.exists():
        print("  skip real-take checks (no scratch test data)")
        return
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        shutil.copytree(DATA / "takes", td / "takes")
        (td / "songs").mkdir()
        for sd in (DATA / "songs").iterdir():
            (td / "songs" / sd.name).mkdir()
            shutil.copy(sd / "analysis.json", td / "songs" / sd.name / "analysis.json")
        files = sorted((td / "takes").glob("*/*.json"))
        before = {p: json.loads(p.read_text()) for p in files}
        n = takefix.run(td, S(octave_flexible=True, vocal_range={"low": 46, "high": 71}))
        assert n == len(files), (n, len(files))
        early_before = early_after = 0
        for p in files:
            t, b = json.loads(p.read_text()), before[p]
            assert t["fixes"]["timing"]["overall"] == b["overall"] and t["fixes"]["timing"]["timing"] == b["scores"].get("timing")
            assert "onsetsTimed" in t["stats"]
            for k in ("pitch", "stability", "coverage", "expression"):
                assert t["scores"].get(k) == b["scores"].get(k), k
            assert t["user"] == b["user"]
            early_before += (b["stats"].get("timingBias") or 0) <= -0.07
            early_after += (t["stats"].get("timingBias") or 0) <= -0.07
        print(f"  ok  {n} takes corrected once; only timing and overall changed; originals kept "
              f"(told 'early': {early_before} -> {early_after})")
        assert takefix.run(td, S()) == 0
        print("  ok  a second run changes nothing")


if __name__ == "__main__":
    main()
    print("takefix tests passed")
