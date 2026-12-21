// Scoring engine: compares a sung take with the song's reference melody.
//
// All arrays live on the song's 10 ms frame grid. Pure functions, no DOM, so this runs in tests.
//
// Scores (0-100):
//   pitch      - how close your pitch is to each note's target (vibrato-smoothed), timing-aligned
//   timing     - how close your phrase/note entrances are to the original's
//   stability  - how steady you hold long notes (drift and wobble)
//   coverage   - how much of the sung melody you actually sang
//   expression - follows the original's dynamics (loud/soft lines) and vibrato habits

import { foldSemis, noteName } from './music.js';

export const WEIGHTS = { pitch: 0.45, timing: 0.15, stability: 0.15, coverage: 0.15, expression: 0.10 };
// Notes marked unsure (analysis `u: 1`: little trace of that pitch in the vocal track) count half in the
// take's pitch, coverage and in-tune share: on the user's 37 takes the error there was 168 c against 69 c
// on the other notes, much of it doubt about the target rather than the singing (review4). profile.py
// UNSURE_WEIGHT matches.
export const UNSURE_WEIGHT = 0.5;

const ATTACK_FRAMES = 6; // first 60 ms of a note is the attack, judged separately
const SMOOTH_FRAMES = 13; // ~130 ms moving average removes most vibrato for accuracy judgments

export function movingAverageNaN(arr, k) {
  const n = arr.length;
  const out = new Float32Array(n).fill(NaN);
  const half = k >> 1;
  let sum = 0;
  let cnt = 0;
  // sliding window over [i-half, i+half]
  for (let i = -half; i < n + half; i++) {
    const add = i + half;
    if (add < n && add >= 0) {
      const v = arr[add];
      if (v === v) { sum += v; cnt++; }
    }
    const rem = i - half - 1;
    if (rem >= 0 && rem < n) {
      const v = arr[rem];
      if (v === v) { sum -= v; cnt--; }
    }
    if (i >= 0 && i < n && arr[i] === arr[i] && cnt > 0) out[i] = sum / cnt;
  }
  return out;
}

function clamp01(x) { return x < 0 ? 0 : x > 1 ? 1 : x; }
function mean(a) { return a.length ? a.reduce((s, v) => s + v, 0) / a.length : NaN; }
function median(a) {
  if (!a.length) return NaN;
  const s = Float64Array.from(a).sort();
  const m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}
function std(a) {
  if (a.length < 2) return 0;
  const m = mean(a);
  return Math.sqrt(a.reduce((s, v) => s + (v - m) * (v - m), 0) / (a.length - 1));
}
function pearson(x, y) {
  const n = x.length;
  if (n < 3) return NaN;
  const mx = mean(x), my = mean(y);
  let sxy = 0, sxx = 0, syy = 0;
  for (let i = 0; i < n; i++) {
    sxy += (x[i] - mx) * (y[i] - my);
    sxx += (x[i] - mx) ** 2;
    syy += (y[i] - my) ** 2;
  }
  return sxx > 0 && syy > 0 ? sxy / Math.sqrt(sxx * syy) : NaN;
}

export function framePitchScore(absCents) {
  if (absCents <= 25) return 1;
  if (absCents >= 100) return 0;
  return 1 - (absCents - 25) / 75;
}

function errCents(user, target, flexible) {
  const d = user - target;
  return (flexible ? foldSemis(d) : d) * 100;
}

function vibratoOf(raw, a, b) {
  // Detect vibrato in raw pitch (semitones) over frames [a, b). Returns {present, rate, extent}.
  const seg = [];
  for (let i = a; i < b; i++) seg.push(raw[i]);
  if (seg.length < 40 || seg.some((v) => v !== v)) return null;
  const sm = movingAverageNaN(Float32Array.from(seg), SMOOTH_FRAMES);
  const r = seg.map((v, i) => (v - sm[i]) * 100);
  const m = mean(r);
  const x = r.map((v) => v - m);
  const e0 = x.reduce((s, v) => s + v * v, 0);
  if (e0 <= 1e-6) return { present: false, rate: 0, extent: 0 };
  let best = -1, bestLag = 0;
  for (let lag = 12; lag <= 29; lag++) {
    let s = 0;
    for (let i = 0; i + lag < x.length; i++) s += x[i] * x[i + lag];
    const rho = s / e0 * (x.length / (x.length - lag));
    if (rho > best) { best = rho; bestLag = lag; }
  }
  const extent = 2 * Math.SQRT2 * std(x);
  const present = best >= 0.35 && extent >= 30;
  return { present, rate: present ? 1 / (bestLag * 0.01) : 0, extent: present ? extent : 0, rho: best };
}

/**
 * @param song   model from buildSongModel()
 * @param take   {midi: Float32Array, rms: Float32Array, sung: Uint8Array} on the song grid
 * @param opts   {octaveFlexible=true, range=[t0,t1], latencyCalibrated=false}
 */
export function scoreTake(song, take, opts = {}) {
  const flexible = opts.octaveFlexible !== false;
  const hop = song.hop;
  const n = Math.min(song.n, take.midi.length);
  const i0 = Math.max(0, Math.floor((opts.range?.[0] ?? 0) / hop));
  const i1 = Math.min(n, Math.ceil((opts.range?.[1] ?? song.duration) / hop));
  const user = take.midi;
  const userSm = movingAverageNaN(user, SMOOTH_FRAMES);
  const target = song.target;

  // Which frames are judged: inside a melody note (not an ad-lib), past its attack, and actually
  // played during this take.
  const scorable = new Uint8Array(n);
  let scorableCount = 0;
  for (let i = i0; i < i1; i++) {
    if (!isJudged(song, take, i)) continue;
    scorable[i] = 1;
    scorableCount++;
  }
  const result = { scorableFrames: scorableCount, range: [i0 * hop, i1 * hop] };
  if (scorableCount < 30) {
    return { ...result, insufficient: true, overall: null, scores: {}, insights: [{
      kind: 'info', title: 'Not enough singing to score',
      detail: 'Sing along with at least a few notes of the melody, then finish the take.' }] };
  }

  // ---- Octave the singer chose (most common octave offset from the target).
  const octCounts = new Map();
  for (let i = i0; i < i1; i++) {
    if (!scorable[i] || user[i] !== user[i]) continue;
    const k = Math.round((user[i] - target[i]) / 12);
    octCounts.set(k, (octCounts.get(k) || 0) + 1);
  }
  let octave = 0, octBest = -1;
  for (const [k, c] of octCounts) if (c > octBest) { octave = k; octBest = c; }

  // ---- Global lag (singer consistently early/late or residual latency): best pitch match within ±250 ms.
  const maxLag = 25;
  let bestLag = 0, bestHit = -1, hitAt0 = 0;
  for (let L = -maxLag; L <= maxLag; L++) {
    let hits = 0;
    for (let i = i0; i < i1; i++) {
      if (!scorable[i]) continue;
      const j = i + L;
      if (j < 0 || j >= n) continue;
      const u = userSm[j];
      if (u !== u) continue;
      const e = Math.abs(errCents(u - 12 * (flexible ? 0 : octave), target[i], flexible));
      if (e <= 50) hits++;
    }
    if (L === 0) hitAt0 = hits;
    if (hits > bestHit || (hits === bestHit && Math.abs(L) < Math.abs(bestLag))) { bestHit = hits; bestLag = L; }
  }
  if ((bestHit - hitAt0) / scorableCount < 0.02) bestLag = 0;
  const lag = bestLag;

  // ---- Pitch accuracy + coverage.
  const errs = new Float32Array(n).fill(NaN); // per-frame error (cents) at the aligned position
  const absList = [];
  const signed = [];
  let voicedScorable = 0;
  let frameScoreSum = 0;
  let wScorable = 0, wVoiced = 0, wInTune = 0; // weighted by note (UNSURE_WEIGHT)
  for (let i = i0; i < i1; i++) {
    if (!scorable[i]) continue;
    const w = song.notes[song.noteIdx[i]]?.unsure ? UNSURE_WEIGHT : 1;
    wScorable += w;
    const j = i + lag;
    const u = j >= 0 && j < n ? userSm[j] : NaN;
    if (u !== u) continue;
    voicedScorable++;
    const e = errCents(u, target[i], flexible);
    errs[i] = e;
    absList.push(Math.abs(e));
    signed.push(e);
    wVoiced += w;
    if (Math.abs(e) <= 50) wInTune += w;
    frameScoreSum += w * framePitchScore(Math.abs(e));
  }
  const pitch = voicedScorable >= 20 ? 100 * frameScoreSum / wVoiced : null;
  const coverage = 100 * wVoiced / wScorable;
  const inTune = absList.length ? 100 * wInTune / wVoiced : 0;
  // The steady offset ("N¢ sharp on average"): at the aligned lag when the alignment is real (you're mostly in
  // tune there), else at lag 0. The lag search maximises frames within 50¢, so for a singer far off pitch it
  // can lock onto a spurious lag where the melody's own steps cancel part of the offset (review6: a steady
  // +300¢ singer read "200¢ sharp"). An in-tune but late singer keeps the aligned value.
  let bias = signed.length ? median(signed) : 0;
  if (lag !== 0 && inTune < 50) {
    const signed0 = [];
    for (let i = i0; i < i1; i++) if (scorable[i] && userSm[i] === userSm[i]) signed0.push(errCents(userSm[i], target[i], flexible));
    if (signed0.length) bias = median(signed0);
  }
  const meanAbs = absList.length ? mean(absList) : NaN;

  // ---- Timing: entrances of notes that follow a rest in the original.
  const onsets = [];
  for (const nt of song.notes) {
    const a = Math.round(nt.s / hop);
    if (a < i0 || a >= i1 || nt.e - nt.s < 0.12 || !take.sung[a] || song.adlibMask?.[a]) continue;
    let rest = 0;
    for (let i = a - 1; i >= 0 && i >= a - 12; i--) {
      if (song.refMidi[i] !== song.refMidi[i]) rest++; else break;
    }
    if (rest < 8) continue;
    let found = null;
    for (let j = Math.max(0, a - 30); j <= Math.min(n - 5, a + 35); j++) {
      if (user[j] !== user[j] || user[j + 1] !== user[j + 1] || user[j + 2] !== user[j + 2] || user[j + 3] !== user[j + 3]) continue;
      if (Math.abs(errCents(user[j + 3], nt.target, flexible)) > 150) continue;
      found = j;
      break;
    }
    if (found == null) {
      onsets.push({ t: nt.s, note: nt.k, delta: null });
      continue;
    }
    // Only a real start says anything about timing: you were silent for 80 ms before it, and it
    // isn't the first frame searched. Otherwise you were still singing through the original's
    // rest (or a breath it took), and the search just stopped at its edge: that read as being up
    // to 300 ms early on songs sung smoothly. Those still locate the note for the attack below.
    let quiet = found > Math.max(0, a - 30);
    for (let j = Math.max(0, found - 8); quiet && j < found; j++) if (user[j] === user[j]) quiet = false;
    onsets.push({ t: nt.s, note: nt.k, delta: (found - a) * hop, clean: quiet });
  }
  const deltas = onsets.filter((o) => o.clean).map((o) => o.delta);
  const timing = deltas.length >= 2
    ? 100 * mean(deltas.map((d) => (Math.abs(d) <= 0.06 ? 1 : clamp01(1 - (Math.abs(d) - 0.06) / 0.24))))
    : null;
  const timingBias = deltas.length ? median(deltas) : 0;

  // ---- Attack: how long it takes to settle on the pitch you end up holding (scoops / slides).
  // Measured against your own settled pitch, so being flat is not mistaken for scooping.
  const lands = [];
  let scoopsFromBelow = 0;
  for (const o of onsets) {
    if (o.delta == null) continue;
    const nt = song.notes[o.note];
    if (nt.e - nt.s < 0.3) continue;
    const start = Math.round(nt.s / hop) + Math.round(o.delta / hop);
    const end = Math.min(n - 3, Math.round(nt.e / hop) + Math.round(o.delta / hop));
    const mid = [];
    for (let j = start + Math.round(0.4 * (end - start)); j < start + Math.round(0.9 * (end - start)); j++) {
      if (user[j] === user[j]) mid.push(user[j]);
    }
    if (mid.length < 8) continue;
    const settled = median(mid);
    let landed = null;
    for (let j = start; j < end; j++) {
      const ok = [0, 1, 2].every((d) => user[j + d] === user[j + d] && Math.abs((user[j + d] - settled) * 100) <= 30);
      if (ok) { landed = j; break; }
    }
    if (landed != null) {
      lands.push((landed - start) * hop);
      if (landed - start >= 6 && user[start] === user[start] && (user[start] - settled) * 100 < -40) scoopsFromBelow++;
    }
  }
  const landTime = lands.length ? median(lands) : null;

  // ---- Stability on sustained notes.
  const sustains = [];
  const vibUser = [], vibRef = [];
  for (const nt of song.notes) {
    if (nt.e - nt.s < 0.45) continue;
    const a = Math.round(nt.s / hop) + 15;
    const b = Math.round(nt.e / hop) - 8;
    if (a < i0 || b > i1 || b - a < 15 || !take.sung[a] || song.adlibMask?.[a]) continue;
    const vals = [];
    const raw = [];
    for (let i = a; i < b; i++) {
      const j = i + lag;
      if (j < 0 || j >= n) continue;
      const u = userSm[j];
      if (u === u) vals.push(errCents(u, nt.target, flexible));
      raw.push(user[j]);
    }
    if (vals.length < 0.6 * (b - a)) continue;
    // detrended wobble + drift (linear slope, cents/s)
    const t = vals.map((_, i) => i * hop);
    const mt = mean(t), mv = mean(vals);
    let num = 0, den = 0;
    for (let i = 0; i < vals.length; i++) { num += (t[i] - mt) * (vals[i] - mv); den += (t[i] - mt) ** 2; }
    const slope = den > 0 ? num / den : 0;
    const wobble = std(vals);
    sustains.push({ note: nt.k, t: nt.s, dur: nt.e - nt.s, wobble, drift: slope, offset: median(vals),
      score: wobble <= 10 ? 1 : clamp01(1 - (wobble - 10) / 35) });
    if (nt.e - nt.s >= 0.6) {
      const vu = vibratoOf(Float32Array.from(raw.map((v) => v)), 0, raw.length);
      const vr = vibratoOf(song.refMidi, a, b);
      if (vu) vibUser.push(vu);
      if (vr) vibRef.push(vr);
    }
  }
  const stability = sustains.length ? 100 * mean(sustains.map((s) => s.score)) : null;
  const held = heldDrift(song, take, userSm, lag, i0, i1, flexible);
  const vibUserRate = vibUser.length ? vibUser.filter((v) => v.present).length / vibUser.length : null;
  const vibRefRate = vibRef.length ? vibRef.filter((v) => v.present).length / vibRef.length : null;
  const vibPresent = vibUser.filter((v) => v.present);
  const vibrato = {
    userShare: vibUserRate, refShare: vibRefRate,
    rate: vibPresent.length ? mean(vibPresent.map((v) => v.rate)) : null,
    extent: vibPresent.length ? mean(vibPresent.map((v) => v.extent)) : null,
    notes: vibUser.length,
  };

  // ---- Per-line results.
  const lineResults = [];
  for (const ln of song.lines) {
    if (ln.adlib) continue;
    const a = Math.max(i0, Math.round(ln.t / hop));
    const b = Math.min(i1, Math.round((ln.end ?? ln.t + 4) / hop));
    if (b - a < 20) continue;
    let sungFrames = 0, sc = 0, voiced = 0, fs = 0;
    for (let i = a; i < b; i++) {
      if (take.sung[i]) sungFrames++;
      if (!scorable[i]) continue;
      sc++;
      if (errs[i] === errs[i]) { voiced++; fs += framePitchScore(Math.abs(errs[i])); }
    }
    if (sungFrames < 0.5 * (b - a) || sc < 10) continue;
    const lp = voiced >= 5 ? 100 * fs / voiced : 0;
    const lc = 100 * voiced / sc;
    const ld = onsets.filter((o) => o.clean && o.t >= ln.t && o.t < (ln.end ?? ln.t + 4)).map((o) => o.delta);
    const lt = ld.length ? 100 * mean(ld.map((d) => (Math.abs(d) <= 0.06 ? 1 : clamp01(1 - (Math.abs(d) - 0.06) / 0.24)))) : null;
    const parts = [[0.65, lp], [0.2, lc]];
    if (lt != null) parts.push([0.15, lt]);
    const w = parts.reduce((s, p) => s + p[0], 0);
    lineResults.push({
      i: ln.i, t: ln.t, end: ln.end, text: ln.text, label: ln.label,
      score: Math.round(parts.reduce((s, p) => s + p[0] * p[1], 0) / w),
      pitch: Math.round(lp), coverage: Math.round(lc), timing: lt == null ? null : Math.round(lt),
      timingBias: ld.length ? median(ld) : null,
    });
  }

  // ---- Dynamics: do your loud/soft lines follow the original?
  let dynamics = null, dynR = null;
  if (take.rms) {
    const xs = [], ys = [];
    for (const lr of lineResults) {
      const a = Math.round(lr.t / hop), b = Math.round((lr.end ?? lr.t + 4) / hop);
      const ur = [], rr = [];
      for (let i = a; i < b && i < n; i++) {
        const j = i + lag;
        if (j >= 0 && j < n && user[j] === user[j]) ur.push(take.rms[j]);
        if (song.refMidi[i] === song.refMidi[i]) rr.push(song.refRms[i]);
      }
      if (ur.length > 20 && rr.length > 20) { xs.push(mean(ur)); ys.push(mean(rr)); }
    }
    if (xs.length >= 4 && std(ys) > 1.0) {
      dynR = pearson(xs, ys);
      if (dynR === dynR) dynamics = 100 * clamp01((dynR + 0.2) / 0.9);
    }
  }
  let expression = null;
  const exprParts = [];
  if (dynamics != null) exprParts.push([0.6, dynamics]);
  if (vibUserRate != null && vibRefRate != null && vibUser.length >= 3) {
    exprParts.push([0.4, 100 * (1 - Math.abs(vibUserRate - vibRefRate))]);
  }
  if (exprParts.length) expression = exprParts.reduce((s, p) => s + p[0] * p[1], 0) / exprParts.reduce((s, p) => s + p[0], 0);

  // ---- Accuracy per note, named in the octave you sang it.
  const { byNote, registers } = noteAccuracy(song, errs, (i) => {
    const j = i + lag;
    return j >= 0 && j < n ? userSm[j] : NaN;
  }, i0, i1, opts.voice);

  // ---- Overall.
  const scores = { pitch, timing, stability, coverage, expression };
  let wsum = 0, total = 0;
  for (const [k, w] of Object.entries(WEIGHTS)) {
    if (scores[k] == null || scores[k] !== scores[k]) continue;
    wsum += w;
    total += w * scores[k];
  }
  const overall = wsum > 0 ? Math.round(total / wsum) : null;
  for (const k of Object.keys(scores)) if (scores[k] != null) scores[k] = Math.round(scores[k]);

  const stats = {
    inTune, bias, meanAbs, lagMs: lag * hop * 1000, octave, timingBias, landTime,
    scoopsFromBelow, onsets: onsets.length, onsetsHit: onsets.filter((o) => o.delta != null).length, onsetsTimed: deltas.length, dynR,
    sustainCount: sustains.length,
    wobble: sustains.length ? mean(sustains.map((s) => s.wobble)) : null,
    held,
  };
  const res = {
    ...result, overall, label: label(overall), scores, stats, vibrato, lines: lineResults, byNote,
    registers, sustains, onsets, errs, lag, octave,
  };
  res.insights = buildInsights(song, res, opts);
  return res;
}

// A frame is judged when it's inside a melody note (not an ad-lib line), past the note's attack,
// and was played during the take.
function isJudged(song, take, i) {
  if (!take.sung[i] || song.target[i] !== song.target[i] || song.adlibMask?.[i]) return false;
  const nt = song.notes[song.noteIdx[i]];
  return i - Math.round(nt.s / song.hop) >= ATTACK_FRAMES;
}

// Accuracy per note you aimed at, named in the octave you actually sang it: a note you took an
// octave down counts as the lower note. Each melody note gets the octave most of its frames were
// sung in, so a stray reading an octave off doesn't rename it. A note whose octave would put it
// outside the notes you sang in this take (5th-95th percentile, plus 4 semitones of leeway), or
// more than 3 semitones past your measured range, is more likely the tracker misreading a strained
// note than a real one: it keeps the octave you mostly used. Then split into low, middle, high.
// errs: per-frame error in cents (NaN = not judged); userAt(i): your pitch matched to frame i;
// voice: {low, high} from the range test, if you've done it.
function noteAccuracy(song, errs, userAt, i0, i1, voice = null) {
  const votes = new Map();
  const totals = new Map();
  const sung = [];
  for (let i = i0; i < i1; i++) {
    const e = errs[i];
    if (e !== e) continue;
    const u = userAt(i);
    if (u !== u) continue;
    const oct = Math.round((u - song.target[i] - e / 100) / 12);
    const k = song.noteIdx[i];
    let v = votes.get(k);
    if (!v) votes.set(k, (v = new Map()));
    v.set(oct, (v.get(oct) || 0) + 1);
    totals.set(oct, (totals.get(oct) || 0) + 1);
    sung.push(u);
  }
  const top = (m) => [...m.entries()].sort((a, b) => b[1] - a[1])[0][0];
  const usual = totals.size ? top(totals) : 0;
  sung.sort((a, b) => a - b);
  const pct = (f) => sung[Math.min(sung.length - 1, Math.floor(f * sung.length))];
  let lo = sung.length ? pct(0.05) - 4 : -Infinity, hi = sung.length ? pct(0.95) + 4 : Infinity;
  if (voice?.low != null && voice?.high != null) { lo = Math.max(lo, voice.low - 3); hi = Math.min(hi, voice.high + 3); }
  const noteOct = new Map();
  for (const [k, v] of votes) {
    const own = top(v);
    const m = Math.round(song.notes[k].target - song.tune) + 12 * own;
    noteOct.set(k, m >= lo && m <= hi ? own : usual);
  }
  const perNote = new Map();
  for (let i = i0; i < i1; i++) {
    const e = errs[i];
    if (e !== e) continue;
    const m = Math.round(song.target[i] - song.tune) + 12 * (noteOct.get(song.noteIdx[i]) || 0);
    const rec = perNote.get(m) || { midi: m, frames: 0, sum: 0, inTune: 0, abs: 0 };
    rec.frames++;
    rec.sum += e;
    rec.abs += Math.abs(e);
    if (Math.abs(e) <= 50) rec.inTune++;
    perNote.set(m, rec);
  }
  const byNote = [...perNote.values()].filter((r) => r.frames >= 15).sort((a, b) => a.midi - b.midi)
    .map((r) => ({ midi: r.midi, name: noteName(r.midi), frames: r.frames, bias: r.sum / r.frames,
      meanAbs: r.abs / r.frames, inTune: 100 * r.inTune / r.frames }));
  const registers = [];
  if (byNote.length >= 3) {
    const lo = byNote[0].midi, hi = byNote[byNote.length - 1].midi;
    const span = Math.max(1, hi - lo + 1);
    const names = ['low', 'middle', 'high'];
    for (let g = 0; g < 3; g++) {
      const a = lo + Math.floor(g * span / 3), b = lo + Math.floor((g + 1) * span / 3) - 1;
      const rs = byNote.filter((r) => r.midi >= a && r.midi <= (g === 2 ? hi : b));
      const frames = rs.reduce((s, r) => s + r.frames, 0);
      if (frames < 40) continue;
      registers.push({
        name: names[g], from: noteName(a), to: noteName(g === 2 ? hi : b), frames,
        bias: rs.reduce((s, r) => s + r.bias * r.frames, 0) / frames,
        inTune: rs.reduce((s, r) => s + r.inTune * r.frames, 0) / frames,
      });
    }
  }
  return { byNote, registers };
}

// For a take saved earlier: redo the per-note breakdown from its saved pitch line, with the same
// smoothing and judged frames as scoreTake, so older takes also name notes in the octave you sang.
export function storedNoteAccuracy(song, take, { lag = 0, flexible = true, range = null, voice = null } = {}) {
  const hop = song.hop;
  const n = Math.min(song.n, take.midi.length);
  const i0 = Math.max(0, Math.floor((range?.[0] ?? 0) / hop));
  const i1 = Math.min(n, Math.ceil((range?.[1] ?? song.duration) / hop));
  const userSm = movingAverageNaN(take.midi, SMOOTH_FRAMES);
  const at = (i) => {
    const j = i + lag;
    return j >= 0 && j < n ? userSm[j] : NaN;
  };
  const errs = new Float32Array(n).fill(NaN);
  for (let i = i0; i < i1; i++) {
    if (!isJudged(song, take, i)) continue;
    const u = at(i);
    if (u === u) errs[i] = errCents(u, song.target[i], flexible);
  }
  return { ...noteAccuracy(song, errs, at, i0, i1, voice), held: heldDrift(song, take, userSm, lag, i0, i1, flexible) };
}

// Held notes: does your pitch sink (or creep up) while you hold a long note? The mean of the first
// and of the last third of each note's steady part (past the attack, before the release), against the
// note itself. A change the original singer makes too (a stylistic fall-off or lift) isn't yours to
// fix, and a change over 100 cents is a different note (a run, or moving on early), not drift.
const HELD_MIN_S = 0.6;     // shorter notes are too short to drift audibly (and too noisy to measure)
const HELD_STEP = 20;       // cents from start to end that count as a note that moved
const HELD_OWN = 10;        // ...and at least this much more than the original singer moved on it
function heldDrift(song, take, userSm, lag, i0, i1, flexible) {
  const hop = song.hop, n = Math.min(song.n, take.midi.length);
  const refSm = movingAverageNaN(song.refMidi, SMOOTH_FRAMES);
  const avg = (arr, from, to, off, target) => {
    let s = 0, c = 0;
    for (let i = from; i < to; i++) {
      const v = i + off >= 0 && i + off < n ? arr[i + off] : NaN;
      if (v === v) { s += errCents(v, target, flexible); c++; }
    }
    return c >= Math.max(3, 0.6 * (to - from)) ? s / c : NaN;
  };
  const changes = [], sink = [], rise = [];
  for (const nt of song.notes) {
    if (nt.e - nt.s < HELD_MIN_S) continue;
    const a = Math.round(nt.s / hop) + 15, b = Math.round(nt.e / hop) - 8, k = Math.floor((b - a) / 3);
    if (a < i0 || b > i1 || k < 5 || !take.sung[a] || song.adlibMask?.[a]) continue;
    const d = avg(userSm, b - k, b, lag, nt.target) - avg(userSm, a, a + k, lag, nt.target);
    if (!(Math.abs(d) <= 100)) continue;
    const dr = avg(refSm, b - k, b, 0, nt.target) - avg(refSm, a, a + k, 0, nt.target);
    changes.push(d);
    if (d <= -HELD_STEP && !(d - dr > -HELD_OWN)) sink.push(d);
    else if (d >= HELD_STEP && !(d - dr < HELD_OWN)) rise.push(d);
  }
  const r = (a) => (a.length ? Math.round(median(a)) : null);
  return { notes: changes.length, sink: sink.length, rise: rise.length, median: r(changes), sinkCents: r(sink), riseCents: r(rise) };
}

// -1 when your long notes clearly sink as you hold them, +1 when they clearly creep up, else 0.
// Calibrated on 35 real takes: one note in four moves 20+ cents either way even in a good take, so it
// takes a clear lean (many more sinking than rising notes, and the typical note lower at its end).
export function heldLean(held) {
  if (!held || !(held.notes >= 8)) return 0;
  const lean = (k, other) => k >= 5 && k >= 0.2 * held.notes && k >= 1.75 * other;
  if (lean(held.sink, held.rise) && held.median <= -6) return -1;
  if (lean(held.rise, held.sink) && held.median >= 6) return 1;
  return 0;
}

// Coach's notes for a result (also used to refresh the notes of takes saved earlier).
export function insightsFor(song, result, opts = {}) {
  return buildInsights(song, result, opts);
}

export function label(score) {
  if (score == null) return '';
  if (score >= 90) return 'Outstanding';
  if (score >= 80) return 'Great take';
  if (score >= 70) return 'Good';
  if (score >= 55) return 'Getting there';
  return 'Keep practicing';
}

function buildInsights(song, r, opts) {
  const out = [];
  const s = r.stats;
  const sc = r.scores;
  if (r.octave !== 0) {
    const n = Math.abs(r.octave);
    out.push({ kind: 'info', title: `You sang ${n} octave${n > 1 ? 's' : ''} ${r.octave < 0 ? 'below' : 'above'} the original`,
      detail: opts.octaveFlexible === false
        ? 'Strict octave scoring is on, so this counts against you. Turn on octave-flexible scoring in Settings to judge notes in any octave.'
        : 'That’s fine — notes are judged in whatever octave suits your voice.' });
  }
  if (sc.pitch != null) {
    if (s.inTune >= 80) out.push({ kind: 'good', title: `In tune ${Math.round(s.inTune)}% of the time`, detail: 'Your pitch stayed within 50 cents of the melody on most notes.' });
    else out.push({ kind: 'tip', title: `In tune ${Math.round(s.inTune)}% of the time`, detail: 'Aim to stay within 50 cents (half a semitone) of each note. Watch the line on the lanes and slow the song down for tricky parts.' });
  }
  if (Math.abs(s.bias) >= 12 && sc.pitch != null) {
    const flat = s.bias < 0;
    out.push({ kind: 'tip', title: `You tend to sing ${flat ? 'flat' : 'sharp'} (${Math.round(Math.abs(s.bias))}¢ ${flat ? 'under' : 'over'})`,
      detail: flat ? 'Flat singing often comes from low breath support or tiredness. Think “up” as you approach notes and keep air flowing through the end of phrases.'
        : 'Sharp singing often comes from pushing or tension. Relax the jaw and throat and let the note sit.' });
  }
  const weakReg = r.registers.filter((g) => g.frames >= 60).sort((a, b) => a.inTune - b.inTune)[0];
  const strongReg = r.registers.filter((g) => g.frames >= 60).sort((a, b) => b.inTune - a.inTune)[0];
  if (weakReg && strongReg && weakReg !== strongReg && strongReg.inTune - weakReg.inTune >= 15) {
    const dir = weakReg.bias < -12 ? `, about ${Math.round(-weakReg.bias)}¢ flat` : weakReg.bias > 12 ? `, about ${Math.round(weakReg.bias)}¢ sharp` : '';
    out.push({ kind: 'tip', title: `Your ${weakReg.name} notes (${weakReg.from}–${weakReg.to}) need the most work`,
      detail: `In tune ${Math.round(weakReg.inTune)}% there vs ${Math.round(strongReg.inTune)}% in your ${strongReg.name} range${dir}.${weakReg.name === 'high' ? ' If the top of the song strains, try a lower key.' : ''}` });
  }
  if (sc.timing != null) {
    const ms = Math.round(s.timingBias * 1000);
    if (Math.abs(ms) >= 70) {
      const late = ms > 0;
      const latencyHint = late && !opts.latencyCalibrated
        ? ' If everything feels on time to you, run the latency calibration in Settings: Bluetooth headphones add delay.' : '';
      out.push({ kind: 'tip', title: `You come in ${late ? 'late' : 'early'} by about ${Math.abs(ms)} ms`,
        detail: (late ? 'Take your breath a beat earlier so you’re ready to start the phrase.' : 'You’re rushing entrances. Listen for the beat before you come in.') + latencyHint });
    } else if (sc.timing >= 80) {
      out.push({ kind: 'good', title: 'Great timing on your entrances', detail: 'You started phrases right with the original.' });
    }
  }
  if (s.landTime != null && s.landTime >= 0.12) {
    out.push({ kind: 'tip', title: `You ${s.scoopsFromBelow >= 2 ? 'scoop up into' : 'slide into'} notes (~${Math.round(s.landTime * 1000)} ms to land)`,
      detail: 'Picture the note before you sing it and aim for the center right away. Humming the first note of a phrase helps.' });
  }
  const lean = heldLean(s.held);
  if (sc.stability != null) {
    if (sc.stability >= 80) {
      if (!lean) out.push({ kind: 'good', title: 'Steady sustained notes', detail: 'Long notes held their pitch well.' });
    } else if (s.wobble != null) out.push({ kind: 'tip', title: `Long notes wobble (±${Math.round(s.wobble)}¢)`,
      detail: 'Keep steady breath pressure through the whole note. Try holding a single note against a drone or the tuner.' });
  }
  if (lean < 0) {
    out.push({ kind: 'tip', title: 'Your long notes sink flat as you hold them',
      detail: `${s.held.sink} of your ${s.held.notes} long notes slid down as you held them, about ${Math.abs(s.held.sinkCents)}¢ from start to end. Keep the breath moving right to the end of each note, and think of the pitch lifting slightly as you hold it.` });
  } else if (lean > 0) {
    out.push({ kind: 'tip', title: 'Your long notes creep sharp as you hold them',
      detail: `${s.held.rise} of your ${s.held.notes} long notes rose as you held them, about ${s.held.riseCents}¢ from start to end. Keep the breath steady rather than pushing harder, and let the note stay where it started.` });
  }
  if (r.vibrato.refShare != null && r.vibrato.userShare != null && r.vibrato.notes >= 3) {
    const ref = Math.round(r.vibrato.refShare * 100), you = Math.round(r.vibrato.userShare * 100);
    if (ref - you >= 35) out.push({ kind: 'info', title: `The original uses vibrato on ${ref}% of long notes, you on ${you}%`, detail: 'Once a note is steady, let it relax into a gentle wave near the end.' });
    else if (you - ref >= 35) out.push({ kind: 'info', title: `You add vibrato on ${you}% of long notes (original: ${ref}%)`, detail: 'For this song, try straighter tones and save vibrato for the ends of phrases.' });
    else if (r.vibrato.rate) out.push({ kind: 'good', title: `Vibrato matches the style (${r.vibrato.rate.toFixed(1)} Hz, ±${Math.round(r.vibrato.extent / 2)}¢)`, detail: 'Your vibrato use lines up with the original singer.' });
  }
  if (sc.coverage != null && sc.coverage < 75) {
    out.push({ kind: 'tip', title: `You sang ${Math.round(sc.coverage)}% of the melody`, detail: 'Some notes went unsung. Learn the words for the lines marked below, or loop them to memorise.' });
  }
  const weakest = [...r.lines].sort((a, b) => a.score - b.score)[0];
  if (weakest && r.lines.length >= 3 && weakest.score < 80) {
    out.push({ kind: 'action', title: `Hardest line: “${weakest.text || weakest.label}” (${weakest.score})`,
      detail: 'Loop it a few times at a slower speed, then bring it back up to full speed.', line: weakest.i });
  }
  return out;
}

// Quick live accuracy for HUD (last ~N frames). Returns {acc, frames}.
export function liveAccuracy(song, take, fromIdx, toIdx, flexible = true) {
  let sum = 0, cnt = 0;
  for (let i = Math.max(0, fromIdx); i < Math.min(song.n, toIdx); i++) {
    const t = song.target[i];
    if (t !== t || !take.sung[i]) continue;
    const u = take.midi[i];
    if (u !== u) continue;
    const e = Math.abs((flexible ? foldSemis(u - t) : u - t) * 100);
    sum += framePitchScore(e);
    cnt++;
  }
  return { acc: cnt ? 100 * sum / cnt : null, frames: cnt };
}
