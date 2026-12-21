"""Compare an analysis.json reference contour/notes with the synthetic ground truth."""
import json, sys
import numpy as np

ana = json.load(open(sys.argv[1]))
truth = json.load(open(sys.argv[2]))
ref = np.array(ana["ref"]["cents"], dtype=float) / 100.0
ref[ref == 0] = np.nan
tru = np.array([np.nan if v is None else v for v in truth["f0"]], dtype=float)
n = min(len(ref), len(tru))
ref, tru = ref[:n], tru[:n]
rv, tv = ~np.isnan(ref), ~np.isnan(tru)
both = rv & tv
print(f"frames={n} truth_voiced={tv.sum()} ref_voiced={rv.sum()}")
print(f"voicing recall={both.sum()/max(1,tv.sum()):.3f} precision={both.sum()/max(1,rv.sum()):.3f}")
d = (ref[both] - tru[both]) * 100
print(f"raw pitch acc (50c)={np.mean(np.abs(d) < 50):.3f}  median|err|={np.median(np.abs(d)):.1f}c")
folded = ((d + 600) % 1200) - 600
print(f"chroma acc (50c)={np.mean(np.abs(folded) < 50):.3f}  octave errors={np.mean((np.abs(d) > 600)):.3f}")
# where are octave errors?
bad = np.flatnonzero(both)[np.abs(d) > 600]
if bad.size:
    print("octave-error times (s):", np.unique((bad * 0.01).round(1))[:30])
# note level
notes = ana["notes"]; tn = truth["notes"]
hit = 0
for t in tn:
    m = [x for x in notes if abs(x["s"] - t["start"]) < 0.12 and x["n"] == t["midi"]]
    hit += bool(m)
print(f"notes: truth={len(tn)} detected={len(notes)} onset+pitch matched={hit} ({hit/len(tn):.2f})")
extra = [x for x in notes if not any(abs(x["s"] - t["start"]) < 0.12 for t in tn)]
print("unmatched detected notes:", [(x["s"], x["e"], x["n"]) for x in extra][:12])
