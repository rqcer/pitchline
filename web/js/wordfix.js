// Pure helpers for the practice screen's "Fix timing" mode: instant previews of a hand fix while the
// server (lyricfix.py) saves and returns the real result.

export const STEP = 0.05; // arrow nudge, seconds (Shift: FINE)
export const FINE = 0.01;
const GAP = 0.02; // smallest start-to-start step between words, as on the server

// Words after moving word j's start to t: it is marked fixed, neighbours give way to keep order.
export function previewWord(words, j, t) {
  const w = words.map((x) => ({ ...x }));
  if (!w[j]) return w;
  const dur = Math.max(GAP, w[j].e - w[j].t);
  w[j].t = Math.max(0, t);
  w[j].e = w[j].t + dur;
  w[j].c = 1;
  w[j].f = 1;
  for (let i = j - 1; i >= 0; i--) if (w[i].t > w[i + 1].t - GAP) w[i].t = Math.max(0, w[i + 1].t - GAP);
  for (let i = j + 1; i < w.length; i++) if (w[i].t < w[i - 1].t + GAP) w[i].t = w[i - 1].t + GAP;
  for (let i = 0; i < w.length; i++) {
    const next = i + 1 < w.length ? w[i + 1].t : Infinity;
    w[i].e = Math.max(w[i].t + 0.01, Math.min(Math.max(w[i].e, w[i].t), next));
  }
  return w;
}

// Every word moved by d seconds (a whole-line shift).
export function previewShift(words, d) {
  const lo = -Math.min(...words.map((x) => x.t)); // keep every word at or after 0
  const k = Math.max(d, lo);
  return words.map((x) => ({ ...x, t: x.t + k, e: x.e + k }));
}

// Where to start listening to a word or line, and where to stop after it.
export function auditionSpan(words, j, lineT, lineEnd) {
  const last = words.length ? words[words.length - 1].e : lineEnd ?? lineT + 3;
  const from = (j >= 0 && words[j] ? words[j].t : lineT) - 2;
  return { from: Math.max(0, from), to: Math.max(last, lineEnd ?? 0) + 0.3 };
}
