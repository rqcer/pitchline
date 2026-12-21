// The skill check: a short standard test (about 5 minutes) to repeat every week or two. It uses the tasks of
// the published singing-accuracy batteries (the Seattle Singing Accuracy Protocol and the Sung Performance
// Battery): single notes, jumps (intervals), short new melodies, a held note and your comfortable range.
// Each note is measured the way those studies did (the median pitch of its steady middle, in cents from the
// target) and the results are placed against their published numbers (NORMS, with SOURCES). Pure logic, no
// DOM: node tests/skillcheck.test.mjs. It runs on the Coach page (views/coach.js plays the targets, listens
// and draws, exactly as for the drills) and the results live at #/coach/check (views/skillcheck.js).
//
// The targets are a synthetic *voice* ("ah", no vibrato, in your own octave), not a pure tone: singers match
// a voice-like model more accurately than a synthetic tone (Hutchins & Peretz 2012; Lévêque et al. 2012),
// which is why the SSAP uses recorded voices and Pfordresher's studies a synthesised one.

import { buildRep, callResponse, centsOff, noteResult, SINK } from './coach.js';
import { noteName } from './music.js';

export const CHECK_VERSION = 1;
export const IN_TUNE = 50;  // cents: a note counts as matched (the SSAP / Demorest & Pfordresher criterion)
export const STEADY = 25;   // cents: a held note wobbling less than this is steady (profile.py STEADY_CENTS)
export const MAX_MISSED = 0.3; // a part with more unheard notes than this doesn't count (too little to go on)

const median = (a) => {
  if (!a.length) return NaN;
  const s = [...a].sort((x, y) => x - y), m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
};
const mean = (a) => (a.length ? a.reduce((s, x) => s + x, 0) / a.length : NaN);
const sd = (a) => { const m = mean(a); return a.length > 1 ? Math.sqrt(a.reduce((s, x) => s + (x - m) ** 2, 0) / (a.length - 1)) : NaN; };
const quantile = (a, q) => { const s = [...a].sort((x, y) => x - y); return s.length ? s[Math.min(s.length - 1, Math.max(0, Math.round(q * (s.length - 1))))] : NaN; };
const fin = (v) => typeof v === 'number' && Number.isFinite(v);
const r1 = (v) => (fin(v) ? Math.round(v * 10) / 10 : null);
const slopeOf = (xs, ys) => {
  const mx = mean(xs), my = mean(ys);
  let n = 0, d = 0;
  for (let i = 0; i < xs.length; i++) { n += (xs[i] - mx) * (ys[i] - my); d += (xs[i] - mx) ** 2; }
  return d > 0 ? n / d : NaN;
};

// ---- the test ------------------------------------------------------------------------------------
// Always the same items in the same order, placed relative to your voice, so two checks compare.
const NOTE_STEPS = [-6, -3, 0, 3, 6];                 // an octave centred on the middle of your easy range (as the SPB)
const NOTE_ORDER = [2, 0, 4, 1, 3, 0, 2, 4, 3, 1];    // each twice, never twice in a row: precision needs repeats
const INTERVALS = [5, -3, 12, -7, 2, -9, 7, -12, 3, -5, 9, -2]; // a 2nd to an octave, up and down
const MELODIES = [                                     // new tunes, 4–6 notes within a sixth (major-scale degrees)
  [0, 2, 4, 2], [7, 4, 5, 2], [0, 4, 2, 5, 4], [7, 9, 5, 4, 0], [0, 5, 4, 7, 9, 7], [9, 7, 4, 5, 2, 0],
];
const IV_NAME = { 1: 'a half step', 2: 'a step', 3: 'a minor 3rd', 4: 'a 3rd', 5: 'a 4th', 7: 'a 5th', 9: 'a 6th', 12: 'an octave' };

export const TASKS = {
  notes: { title: 'Single notes', how: 'Listen to a note, then sing the same note back on “ah”.',
    cues: ['Hear the note in your head during the silent beat, then start right on it.', 'Sing it in whichever octave is comfortable.'] },
  intervals: { title: 'Jumps', how: 'Two notes: sing them back, making the same jump.',
    cues: ['Feel how far the second note is from the first before you sing.', 'Go all the way: big jumps tend to come out small.'] },
  melody: { title: 'New melodies', how: 'A short new tune: listen, then sing it back on “la”.',
    cues: ['Follow the shape: up, down, how far.', 'Keep the tempo of the guide.'] },
  hold: { title: 'A long note', how: 'Listen, then hold the note steady on “ah” until the bar ends.',
    cues: ['Keep the end as energised as the start.', 'Natural vibrato is fine.'] },
  range: { title: 'Your comfortable range', how: 'From the guide note, slide slowly to your lowest (then highest) easy note and hold it.',
    cues: ['Easy, not extreme: stop where it still feels comfortable.', 'Never push or strain for the top.'] },
};

const clampTo = (m, voice) => Math.max(voice.low + 1, Math.min(voice.top, m));

// The target's timbre: a sung "ah" without vibrato, as harmonic amplitudes for a Web Audio PeriodicWave.
// A voice-like source falling about 6 dB an octave, shaped by the formants of a man's /a/ (Peterson &
// Barney 1952: 730, 1090 and 2440 Hz, plus F4 near 3400), cut at 5 kHz. Normalised to the loudest harmonic.
const FORMANTS = [[730, 90], [1090, 110], [2440, 160], [3400, 250]];
export function voiceHarmonics(f0, maxHz = 5000) {
  const amps = [];
  for (let k = 1; k * f0 <= maxHz || k === 1; k++) {
    const f = k * f0;
    let g = 1 / k;
    for (const [F, B] of FORMANTS) g *= (F * F) / Math.sqrt((F * F - f * f) ** 2 + (B * f) ** 2);
    amps.push(g);
  }
  const top = Math.max(...amps);
  return amps.map((a) => a / top);
}

// The whole check for a voice (coach.js drillVoice). Every rep has the Coach's shape ({notes, dur}) so the
// Coach page can play and draw it; guide notes carry `voice: true` for the voice-like target.
export function buildCheck(voice) {
  const mid = voice.zoneHi - voice.zoneLo >= 12 ? Math.max(voice.zoneLo + 6, Math.min(voice.zoneHi - 6, voice.mid)) : voice.mid;
  const tag = (rep, task, i, extra = {}) => ({
    ...rep, ...extra, key: 'check', check: true, task, i,
    notes: rep.notes.map((n) => (n.guide ? { ...n, voice: true } : n)),
  });
  const notes = NOTE_ORDER.map((k, i) => {
    const m = clampTo(mid + NOTE_STEPS[k], voice);
    return tag(callResponse([m], 0.8, 'match', { lastBeats: 2 }), 'notes', i, { target: k });
  });
  // Each jump is centred on the middle of your easy range; one too wide for it uses your whole range.
  const fit = (a, iv, lo, hi) => a + (Math.max(a, a + iv) > hi ? hi - Math.max(a, a + iv) : Math.min(a, a + iv) < lo ? lo - Math.min(a, a + iv) : 0);
  const intervals = INTERVALS.map((iv, i) => {
    let a = fit(mid - Math.round(iv / 2), iv, voice.low + 1, voice.top);
    if (Math.min(a, a + iv) < voice.low + 1 || Math.max(a, a + iv) > voice.top) a = fit(a, iv, voice.low, voice.high);
    return tag(callResponse([a, a + iv], 0.7, 'match', { lastBeats: 2 }), 'intervals', i);
  });
  const tonic = mid - 4;
  const melody = MELODIES.map((deg, i) => tag(callResponse(deg.map((d) => clampTo(tonic + d, voice)), 0.7, 'match'), 'melody', i));
  const hold = [0, 1].map((k) => tag(buildRep('held', 0, voice, k), 'hold', k));
  const range = [-1, 1].map((dir, i) => {
    const edge = dir < 0 ? voice.low : voice.high;
    return {
      key: 'check', check: true, task: 'range', i, dir, dur: 7.6,
      notes: [
        { midi: mid, t: 0.4, d: 1.2, guide: true, voice: true },
        { midi: mid, t: 2.2, d: 4.8, guide: false, judge: 'free', free: true },
      ],
      span: dir < 0 ? [edge - 4, mid + 2] : [mid - 2, edge + 4], marks: [edge],
      listen: 'Listen: your starting note', sing: dir < 0 ? 'Slide down to your lowest easy note and hold it' : 'Slide up to your highest easy note and hold it',
    };
  });
  const tasks = Object.entries({ notes, intervals, melody, hold, range }).map(([key, reps]) => ({ key, ...TASKS[key], reps }));
  const dur = tasks.reduce((t, k) => t + k.reps.reduce((s, r) => s + r.dur + 0.7, 0) + 3, 0);
  return { version: CHECK_VERSION, voice: { low: voice.low, high: voice.high, mid, zoneLo: voice.zoneLo, zoneHi: voice.zoneHi }, tasks, dur };
}

// ---- measuring a note ----------------------------------------------------------------------------
// The pitch you sang on one note: the median of its steady middle (after the first quarter, at least
// 120 ms, and before the release), as the labs measured it. err: cents from the target folded to the
// nearest octave (sing it in your own octave); raw: the unfolded MIDI, for the size of jumps. The Coach's
// note finder (noteResult) decides whether, and when, you started.
export function sungNote(frames, note) {
  const r = noteResult(frames, note);
  if (!r.sung) return { sung: false };
  const a = note.t + r.onset, from = a + Math.max(0.12, 0.25 * note.d), to = a + 0.9 * note.d;
  let seg = frames.filter((f) => f.t >= from && f.t <= to && f.midi === f.midi);
  if (seg.length < 5) seg = frames.filter((f) => f.t >= a && f.t <= a + note.d && f.midi === f.midi);
  if (seg.length < 3) return { sung: false };
  const raw = median(seg.map((f) => f.midi));
  return { sung: true, err: median(seg.map((f) => centsOff(f.midi, note.midi))), raw, onset: r.onset };
}

// ---- scoring each trial --------------------------------------------------------------------------
export function scoreTrial(rep, frames) {
  const sing = rep.notes.filter((n) => !n.guide);
  const base = { task: rep.task, i: rep.i, targets: sing.map((n) => n.midi) };
  if (rep.task === 'notes') {
    const s = sungNote(frames, sing[0]);
    const err = s.sung ? r1(s.err) : null;
    return { ...base, target: rep.target, errs: [err], ok: err != null && Math.abs(err) <= IN_TUNE };
  }
  if (rep.task === 'intervals' || rep.task === 'melody') {
    const ss = sing.map((n) => sungNote(frames, n));
    const out = { ...base, errs: ss.map((s) => (s.sung ? r1(s.err) : null)), moves: [] };
    for (let j = 1; j < sing.length; j++) {
      const T = (sing[j].midi - sing[j - 1].midi) * 100;
      if (!ss[j].sung || !ss[j - 1].sung) { out.moves.push({ T, sung: null }); continue; }
      // The jump you sang, from the unfolded pitches: an octave sung as a unison is a missed octave.
      const sung = (ss[j].raw - ss[j - 1].raw) * 100;
      const dirOk = T === 0 ? Math.abs(sung) < IN_TUNE : Math.sign(sung) === Math.sign(T) && Math.abs(sung) >= 25;
      out.moves.push({ T, sung: r1(sung), err: r1(sung - T), dirOk });
    }
    const heard = out.errs.filter((e) => e != null);
    out.ok = heard.length === sing.length && (rep.task === 'intervals'
      ? Math.abs(out.moves[0].err) <= IN_TUNE
      : heard.every((e) => Math.abs(e) <= IN_TUNE) && out.moves.every((m) => m.dirOk));
    return out;
  }
  if (rep.task === 'hold') {
    const n = sing[0], r = noteResult(frames, n);
    if (!r.sung) return { ...base, errs: [null], ok: false };
    const a = n.t + r.onset + 0.3, b = n.t + r.onset + n.d - 0.15;
    const seg = frames.filter((f) => f.t >= a && f.t <= b && f.midi === f.midi).map((f) => ({ t: f.t, e: centsOff(f.midi, n.midi) }));
    if (seg.length < 20) return { ...base, errs: [null], ok: false };
    const es = seg.map((x) => x.e);
    // drift: the straight-line slope (cents a second, as the profile reports it); change: that line's
    // rise or fall from the start of the steady part to its end; wobble: the SD (the profile's measure).
    const err = median(es), wobble = sd(es), slope = slopeOf(seg.map((x) => x.t), es);
    const change = slope * (seg[seg.length - 1].t - seg[0].t);
    return {
      ...base, errs: [r1(err)], wobble: r1(wobble), drift: r1(slope), change: r1(change),
      ok: Math.abs(err) <= IN_TUNE && wobble <= STEADY && Math.abs(change) < SINK,
    };
  }
  if (rep.task === 'range') {
    const n = rep.notes.find((x) => x.free);
    const v = frames.filter((f) => f.t >= n.t && f.t <= n.t + n.d + 0.3 && f.midi === f.midi);
    const hop = v.length > 1 ? Math.min(0.05, median(v.slice(1, 40).map((f, i) => f.t - v[i].t).filter((d) => d > 0)) || 0.005) : 0.005;
    if (v.length * hop < 0.5) return { ...base, dir: rep.dir, edge: null, ok: false };
    // The hold at the end of the slide is your comfortable edge; if there was no steady hold, use the
    // 10th (or 90th) percentile of what you sang.
    const tail = v.filter((f) => f.t >= n.t + 0.55 * n.d).map((f) => f.midi);
    const steady = tail.length * hop >= 0.4 && quantile(tail, 0.75) - quantile(tail, 0.25) <= 1;
    const all = v.map((f) => f.midi);
    const edge = steady ? median(tail) : quantile(all, rep.dir < 0 ? 0.1 : 0.9);
    return { ...base, dir: rep.dir, edge: r1(edge), reach: r1(quantile(all, rep.dir < 0 ? 0.03 : 0.97)), held: steady, ok: true };
  }
  throw new Error(`unknown check task ${rep.task}`);
}

// One line per trial, for the chips under the timeline.
export function trialText(r) {
  const c = (v) => `${Math.abs(Math.round(v))}¢`;
  const off = (v) => (Math.abs(v) < 5 ? 'on pitch' : `${c(v)} ${v < 0 ? 'flat' : 'sharp'}`);
  if (r.task === 'range') return r.edge == null ? 'Didn’t hear you' : `${r.dir < 0 ? 'Lowest' : 'Highest'} easy note: ${noteName(Math.round(r.edge))}`;
  if (r.errs.every((e) => e == null)) return 'Didn’t hear you';
  if (r.task === 'notes') return off(r.errs[0]);
  if (r.task === 'hold') return `${off(r.errs[0])} · ${r.change <= -SINK ? `sank ${c(r.change)}` : r.change >= SINK ? `rose ${c(r.change)}` : r.wobble > STEADY ? `wobbly ±${c(r.wobble)}` : 'steady'}`;
  if (r.task === 'intervals') {
    const m = r.moves[0], name = `${m.T > 0 ? 'Up' : 'Down'} ${IV_NAME[Math.abs(m.T / 100)] || `${Math.abs(m.T / 100)} semitones`}`;
    if (m.sung == null) return `${name} · missed a note`;
    if (!m.dirOk) return `${name} · went the wrong way`;
    const size = Math.sign(m.T) * m.err;
    return `${name} · ${Math.abs(size) < 15 ? 'spot on' : `${c(size)} too ${size < 0 ? 'small' : 'big'}`}`;
  }
  const heard = r.errs.filter((e) => e != null), inTune = heard.filter((e) => Math.abs(e) <= IN_TUNE).length;
  const wrong = r.moves.filter((m) => m.sung != null && !m.dirOk).length;
  return `${inTune}/${r.errs.length} in tune · ${wrong ? `${wrong} wrong turn${wrong > 1 ? 's' : ''}` : 'shape ✓'}`;
}

// ---- the summary ---------------------------------------------------------------------------------
// Everything the results page needs, as flat numbers (null when there wasn't enough singing to tell).
export const METRICS = ['matched', 'note_err', 'note_bias', 'note_in50', 'note_precision', 'note_hi_err', 'note_hi_bias', 'note_lo_err',
  'iv_err', 'iv_note_err', 'iv_slope', 'iv_dir', 'iv_up', 'iv_down', 'mel_err', 'mel_in50', 'mel_iv_err', 'mel_contour',
  'hold_err', 'hold_drift', 'hold_change', 'hold_wobble', 'range_low', 'range_high', 'range_span'];

export function summarize(plan, results) {
  const by = (task) => results.filter((r) => r.task === task);
  const m = Object.fromEntries(METRICS.map((k) => [k, null]));
  const enough = (errs) => errs.length && errs.filter((e) => e == null).length / errs.length <= MAX_MISSED;
  // Single notes: accuracy (mean absolute error), tendency (mean signed error), precision (the spread of
  // your two tries at each note, averaged: Pfordresher et al. 2010 / the SPB), and the share matched.
  const notes = by('notes'), nErr = notes.map((r) => r.errs[0]);
  const nHeard = nErr.filter((e) => e != null);
  if (enough(nErr)) {
    m.note_err = r1(mean(nHeard.map(Math.abs)));
    m.note_bias = r1(mean(nHeard));
    m.note_in50 = r1((100 * nHeard.filter((e) => Math.abs(e) <= IN_TUNE).length) / nHeard.length);
    const spreads = [];
    for (const k of new Set(notes.map((r) => r.target))) {
      const es = notes.filter((r) => r.target === k && r.errs[0] != null).map((r) => r.errs[0]);
      if (es.length >= 2) spreads.push(sd(es));
    }
    m.note_precision = spreads.length >= 3 ? r1(mean(spreads)) : null;
    // Upper against lower notes: does the top of your easy range go flat?
    const midT = plan.voice.mid, hi = notes.filter((r) => r.targets[0] > midT && r.errs[0] != null).map((r) => r.errs[0]);
    const lo = notes.filter((r) => r.targets[0] < midT && r.errs[0] != null).map((r) => r.errs[0]);
    m.note_hi_err = hi.length >= 2 ? r1(mean(hi.map(Math.abs))) : null;
    m.note_hi_bias = hi.length >= 2 ? r1(mean(hi)) : null;
    m.note_lo_err = lo.length >= 2 ? r1(mean(lo.map(Math.abs))) : null;
  }
  // Jumps: how far off the sung jump was, whether big jumps come out small (the slope of sung against
  // target size: Pfordresher & Brown 2007), direction mistakes, and up against down.
  const iv = by('intervals'), ivErrs = iv.flatMap((r) => r.errs);
  const moves = iv.map((r) => r.moves[0]).filter((x) => x && x.sung != null);
  if (enough(ivErrs) && moves.length >= 6) {
    m.iv_err = r1(mean(moves.map((x) => Math.abs(x.err))));
    m.iv_note_err = r1(mean(ivErrs.filter((e) => e != null).map(Math.abs)));
    m.iv_slope = Math.round(slopeOf(moves.map((x) => x.T), moves.map((x) => x.sung)) * 100) / 100;
    m.iv_dir = r1((100 * moves.filter((x) => !x.dirOk).length) / moves.length);
    const size = (dir) => moves.filter((x) => Math.sign(x.T) === dir && x.dirOk).map((x) => dir * x.err);
    m.iv_up = size(1).length >= 2 ? r1(mean(size(1))) : null;
    m.iv_down = size(-1).length >= 2 ? r1(mean(size(-1))) : null;
  }
  // New melodies: note accuracy, the share matched, jump accuracy and wrong turns (contour errors).
  const mel = by('melody'), mErrs = mel.flatMap((r) => r.errs), mHeard = mErrs.filter((e) => e != null);
  const mMoves = mel.flatMap((r) => r.moves).filter((x) => x.sung != null);
  if (enough(mErrs)) {
    m.mel_err = r1(mean(mHeard.map(Math.abs)));
    m.mel_in50 = r1((100 * mHeard.filter((e) => Math.abs(e) <= IN_TUNE).length) / mHeard.length);
    m.mel_iv_err = mMoves.length ? r1(mean(mMoves.map((x) => Math.abs(x.err)))) : null;
    m.mel_contour = mMoves.length ? r1((100 * mMoves.filter((x) => !x.dirOk).length) / mMoves.length) : null;
  }
  // The SSAP's headline: the share of notes matched within a quarter-tone, mixed like its 44 notes
  // (20 single-note trials, 24 notes of 4-note patterns), so it compares with Pfordresher & Demorest 2021.
  if (m.note_in50 != null && m.mel_in50 != null) m.matched = r1((20 * m.note_in50 + 24 * m.mel_in50) / 44);
  // The held note: in tune, drift (cents a second), the change start to end, and wobble (the SD).
  const hold = by('hold').filter((r) => r.errs[0] != null);
  if (hold.length) {
    m.hold_err = r1(mean(hold.map((r) => r.errs[0])));
    m.hold_drift = r1(mean(hold.map((r) => r.drift)));
    m.hold_change = r1(mean(hold.map((r) => r.change)));
    m.hold_wobble = r1(mean(hold.map((r) => r.wobble)));
  }
  // Range: your comfortable bottom and top (held MIDI), and the span in semitones.
  const lowR = by('range').find((r) => r.dir < 0 && r.edge != null), highR = by('range').find((r) => r.dir > 0 && r.edge != null);
  if (lowR) m.range_low = lowR.edge;
  if (highR) m.range_high = highR.edge;
  if (lowR && highR && highR.edge > lowR.edge) m.range_span = r1(highR.edge - lowR.edge);
  for (const k of Object.keys(m)) if (m[k] == null || !fin(m[k])) m[k] = null;
  return m;
}

// What gets saved (POST /api/skillcheck). Trials keep only what the details table shows.
export function checkRecord(plan, results, metrics, startedAt, durationS) {
  const parts = Object.keys(TASKS).filter((t) => results.some((r) => r.task === t));
  return {
    version: CHECK_VERSION, started: startedAt, duration: Math.round(durationS), voice: plan.voice,
    complete: parts.length === Object.keys(TASKS).length, metrics,
    trials: results.slice(0, 120).map((r) => {
      const t = { task: r.task, i: r.i, targets: r.targets, errs: r.errs, ok: !!r.ok };
      if (r.moves) t.moves = r.moves.map((x) => ({ T: x.T, sung: x.sung, err: x.err ?? null, dirOk: x.dirOk ?? null }));
      for (const k of ['target', 'wobble', 'drift', 'change', 'dir', 'edge', 'reach', 'held']) if (r[k] !== undefined) t[k] = r[k];
      return t;
    }),
  };
}

// ---- where you stand -----------------------------------------------------------------------------
export const SOURCES = {
  pd2021: { short: 'Pfordresher & Demorest 2021', full: 'Pfordresher, P. Q. & Demorest, S. M. (2021). The prevalence and correlates of accurate singing. Journal of Research in Music Education 69(1), 5–23. doi:10.1177/0022429420951630' },
  dp2015: { short: 'Demorest & Pfordresher 2015', full: 'Demorest, S. M. & Pfordresher, P. Q. (2015). Singing accuracy development from K-adult: a comparative study. Music Perception 32(3), Table 1. doi:10.1525/mp.2015.32.3.293' },
  pb2007: { short: 'Pfordresher & Brown 2007', full: 'Pfordresher, P. Q. & Brown, S. (2007). Poor-pitch singing in the absence of “tone deafness”. Music Perception 25(2), 95–115.' },
  p2010: { short: 'Pfordresher et al. 2010', full: 'Pfordresher, P. Q., Brown, S., Meier, K. M., Belyk, M. & Liotti, M. (2010). Imprecise singing is widespread. JASA 128(4), 2182–2190. doi:10.1121/1.3478782' },
  spb2013: { short: 'Berkowska & Dalla Bella 2013', full: 'Berkowska, M. & Dalla Bella, S. (2013). Uncovering phenotypes of poor-pitch singing: the Sung Performance Battery (SPB). Frontiers in Psychology 4, 714, Tables 1–2. doi:10.3389/fpsyg.2013.00714' },
  db2007: { short: 'Dalla Bella et al. 2007', full: 'Dalla Bella, S., Giguère, J.-F. & Peretz, I. (2007). Singing proficiency in the general population. JASA 121(2), 1182–1189 (figures as summarised by Dalla Bella, Berkowska & Sowiński 2011).' },
  ssap2015: { short: 'Demorest et al. 2015', full: 'Demorest, S. M., Pfordresher, P. Q., Dalla Bella, S., Hutchins, S., Loui, P., Rutkowski, J. & Welch, G. F. (2015). Methodological perspectives on singing accuracy (the Seattle Singing Accuracy Protocol). Music Perception 32(3), 266–271.' },
};

// Published reference points, in this check's units. typical: untrained or occasional singers; top: the
// best group a study reports; poor: where studies start to speak of poor-pitch singing. A value within
// `margin` of typical counts as typical (default: a quarter of it, at least 10¢).
export const NORMS = {
  matched: { label: 'Notes matched', unit: '%', better: 'higher', typical: 68, top: 90, margin: 10,
    refs: [{ v: 53, label: 'untrained students (lab)', src: 'pd2021' }, { v: 68, label: 'untrained adults', src: 'pd2021' },
      { v: 87, label: 'adults with music lessons', src: 'pd2021' }, { v: 90, label: '“accurate singer” line', src: 'pd2021' }] },
  note_err: { label: 'Single notes', unit: '¢', better: 'lower', typical: 66, top: 30, poor: 100,
    refs: [{ v: 30, label: 'accurate untrained singers', src: 'pb2007' }, { v: 66, label: 'typical adult', src: 'dp2015' },
      { v: 100, label: 'poor-pitch singing', src: 'pb2007' }] },
  note_precision: { label: 'Consistency', unit: '¢', better: 'lower', typical: 64, poor: 100,
    refs: [{ v: 64, label: 'occasional singers', src: 'spb2013' }, { v: 100, label: '“imprecise” (56% of students)', src: 'p2010' }] },
  iv_err: { label: 'Jumps', unit: '¢', better: 'lower', typical: 80, top: 30, poor: 100, margin: 20,
    refs: [{ v: 30, label: 'professional singers (song)', src: 'db2007' }, { v: 60, label: 'occasional singers (song)', src: 'db2007' },
      { v: 80, label: 'occasional singers (isolated jumps)', src: 'spb2013' }] },
  iv_slope: { label: 'Jump size', unit: '×', better: 'higher', typical: 0.88, poor: 0.75, margin: 0.06,
    refs: [{ v: 0.69, label: 'poor-pitch singers', src: 'pb2007' }, { v: 0.88, label: 'other untrained singers', src: 'pb2007' }, { v: 1, label: 'exact', src: null }] },
  mel_err: { label: 'New melodies', unit: '¢', better: 'lower', typical: 124,
    refs: [{ v: 124, label: 'typical adult (4-note tunes)', src: 'dp2015' }] },
  range_span: { label: 'Comfortable range', unit: ' semitones', better: 'higher', typical: 18.5, margin: 4.6,
    refs: [{ v: 18.5, label: 'occasional singers (±4.6)', src: 'spb2013' }] },
};
export const BANDS = ['poor', 'below', 'typical', 'above', 'top'];
export const BAND_TEXT = { poor: 'Poor-pitch range', below: 'Below typical', typical: 'Typical', above: 'Better than typical', top: 'Top group' };
const CORE = ['matched', 'note_err', 'note_precision', 'iv_err', 'mel_err'];

// Where a value sits against a metric's norms: one of BANDS, or null.
export function place(key, v) {
  const n = NORMS[key];
  if (!n || !fin(v)) return null;
  if (key === 'iv_slope' && v > 1) v = 2 - v; // making jumps too big is as far off as too small
  const s = n.better === 'higher' ? 1 : -1, x = s * v, typ = s * n.typical;
  const margin = n.margin ?? Math.max(10, 0.25 * n.typical);
  if (n.top != null && x >= s * n.top) return 'top';
  if (n.poor != null && x <= s * n.poor) return 'poor';
  if (x > typ + margin) return 'above';
  if (x >= typ - margin) return 'typical';
  return 'below';
}

// All placements, and the overall one: the middle of the five core pitch measures.
export function placements(metrics) {
  const out = {};
  for (const k of Object.keys(NORMS)) out[k] = place(k, metrics?.[k]);
  const ranks = CORE.map((k) => BANDS.indexOf(out[k])).filter((i) => i >= 0).sort((a, b) => a - b);
  out.overall = ranks.length >= 3 ? BANDS[ranks[(ranks.length - 1) >> 1]] : null;
  // The two published poor-pitch criteria: average 100¢ or more off (inaccurate) or the same note
  // spread over more than 100¢ (imprecise), both from Pfordresher et al. 2010.
  out.inaccurate = fin(metrics?.note_bias) && Math.abs(metrics.note_bias) >= 100;
  out.imprecise = fin(metrics?.note_precision) && metrics.note_precision > 100;
  return out;
}

const OVERALL_TEXT = {
  top: 'Your pitch matching is at the level studies report for trained or accurate singers.',
  above: 'Your pitch matching is better than a typical untrained adult’s in these studies.',
  typical: 'Your pitch matching is about where a typical untrained adult sits in these studies.',
  below: 'Your pitch matching is a little below a typical untrained adult’s in these studies: very trainable.',
  poor: 'Several measures are in the range studies call poor-pitch singing. That is common and trainable.',
};
export function overallText(band) { return OVERALL_TEXT[band] || 'Not enough singing was heard to place you: try again somewhere quiet.'; }

const cents = (v) => `${Math.abs(Math.round(v))}¢`;
// A plain sentence per measure: your value, then what it means against the norms.
export function metricLine(key, metrics) {
  const v = metrics?.[key];
  if (!fin(v)) return null;
  const b = place(key, v);
  if (key === 'matched') return `You matched ${Math.round(v)}% of notes within a quarter-tone. Untrained adults average 68% online (53% for students tested in a lab); adults with music lessons 87%; 90% is the line for an “accurate singer”.`;
  if (key === 'note_err') return `Your single notes were ${cents(v)} off on average${fin(metrics.note_bias) && Math.abs(metrics.note_bias) >= 15 ? `, tending ${cents(metrics.note_bias)} ${metrics.note_bias < 0 ? 'flat' : 'sharp'}` : ''}. A typical adult is about 66¢ off; accurate untrained singers about 30¢.`;
  if (key === 'note_precision') return `Your two tries at the same note were ${cents(v)} apart (as a spread). Occasional singers average about 64¢; over 100¢ is what studies call imprecise.`;
  if (key === 'iv_err') return `Your jumps were ${cents(v)} off their size on average. Occasional singers are about 80¢ off on isolated jumps (60¢ in a familiar song); professional singers about 30¢.`;
  if (key === 'iv_slope') return `Your jumps came out ${Math.round(v * 100)}% of their real size${b === 'poor' ? ': a strong squeeze, typical of poor-pitch singing (about 69%)' : v < 0.95 ? ', a little squeezed (untrained singers average about 88%)' : v > 1.05 ? ', slightly too big' : ', right on'}.`;
  if (key === 'mel_err') return `On new melodies your notes were ${cents(v)} off on average${fin(metrics.mel_in50) ? ` with ${Math.round(metrics.mel_in50)}% in tune` : ''}. A typical adult is about 124¢ off (46% in tune) on 4-note tunes.`;
  if (key === 'range_span') return `Your comfortable range is ${Math.round(v)} semitones${fin(metrics.range_low) && fin(metrics.range_high) ? ` (${noteName(Math.round(metrics.range_low))} to ${noteName(Math.round(metrics.range_high))})` : ''}. Occasional singers average about 18½.`;
  return null;
}

// The held note has no population norm: it is judged with the app's own thresholds.
export function holdLine(metrics) {
  const m = metrics || {};
  if (!fin(m.hold_wobble)) return null;
  const parts = [];
  parts.push(m.hold_wobble <= STEADY ? `steady (wobble ±${Math.round(m.hold_wobble)}¢)` : `wobbly (±${Math.round(m.hold_wobble)}¢; steady is under ±${STEADY}¢)`);
  if (fin(m.hold_change) && Math.abs(m.hold_change) >= SINK) parts.push(`${m.hold_change < 0 ? 'sank' : 'rose'} ${cents(m.hold_change)} from start to end`);
  else parts.push('kept its pitch to the end');
  return `Your long note was ${parts.join(' and ')}. There is no published norm for this, so it uses the app’s own lines (±${STEADY}¢ wobble, ${SINK}¢ drift).`;
}

// What to work on: up to three items, the biggest gap first, each with the Coach drill that trains it.
export function workOn(metrics) {
  const m = metrics || {}, items = [];
  const add = (sev, title, detail, drill) => { if (sev > 0) items.push({ sev, title, detail, drill }); };
  if (fin(m.iv_down) || fin(m.iv_slope)) {
    const down = fin(m.iv_down) ? -m.iv_down : 0, squeeze = fin(m.iv_slope) ? (0.95 - Math.min(m.iv_slope, 2 - m.iv_slope)) * 200 : 0;
    const worse = fin(m.iv_down) && fin(m.iv_up) && m.iv_down < m.iv_up - 15 ? ' Jumps down are the weaker side.' : '';
    add(Math.max(down - 20, squeeze) / 10, 'Make jumps full size',
      `Your jumps came out ${fin(m.iv_slope) ? `${Math.round(m.iv_slope * 100)}% of their size` : 'short'}${fin(m.iv_down) && m.iv_down < -15 ? `; jumps down landed ${cents(m.iv_down)} short` : ''}.${worse} Hear the landing note first, then go all the way.`, 'jumps');
  }
  if (fin(m.note_precision)) add((m.note_precision - 45) / 10, 'Hit the same note the same way',
    `Your two tries at a note differed by about ${cents(m.note_precision)}. Pausing to hear the note before you start makes repeats land together.`, 'onsets');
  if (fin(m.note_hi_bias) && fin(m.note_lo_err)) add((Math.abs(m.note_hi_bias) - 25) / 8 + (m.note_hi_err - m.note_lo_err) / 20, 'Upper notes',
    `Your higher notes were ${cents(m.note_hi_bias)} ${m.note_hi_bias < 0 ? 'flat' : 'sharp'} on average, against ${cents(m.note_lo_err)} off lower down. Light, easy reps near the top train them safely.`, 'edge');
  if (fin(m.hold_change) || fin(m.hold_wobble)) {
    const sink = fin(m.hold_change) ? (-m.hold_change - SINK + 5) / 5 : 0, wob = fin(m.hold_wobble) ? (m.hold_wobble - STEADY) / 5 : 0;
    add(Math.max(sink, wob), 'Steadier long notes', fin(m.hold_change) && m.hold_change <= -SINK + 5
      ? `Your long note sank ${cents(m.hold_change)} by its end. Keep the breath support going right to the end of the note.`
      : `Your long note wobbled ±${Math.round(m.hold_wobble)}¢. Even breath pressure keeps it steady.`, 'held');
  }
  if (fin(m.note_bias)) add((Math.abs(m.note_bias) - 25) / 8, `You tend to sing ${m.note_bias < 0 ? 'flat' : 'sharp'}`,
    `On average your notes were ${cents(m.note_bias)} ${m.note_bias < 0 ? 'under' : 'over'} the target. Listen through the whole guide note and match its centre.`, m.note_bias < 0 ? 'held' : 'onsets');
  if (fin(m.mel_contour)) add((m.mel_contour - 8) / 4, 'Follow the shape of new tunes',
    `${Math.round(m.mel_contour)}% of the moves in new melodies went the wrong way. Replay the tune in your head in the silent beat before you sing.`, 'jumps');
  if (fin(m.range_span)) add((14 - m.range_span) / 2, 'Widen your easy range',
    `Your comfortable range came out at ${Math.round(m.range_span)} semitones. Sirens and easy scales near the edges extend it over weeks.`, 'edge');
  return items.sort((a, b) => b.sev - a.sev).slice(0, 3);
}

// ---- over time -------------------------------------------------------------------------------------
// Changes smaller than these are within the check's own noise (about one note in eight for the matched
// share; a few cents for averages) and read as "about the same".
export const SAME = { matched: 8, note_err: 10, note_precision: 12, iv_err: 12, mel_err: 15, range_span: 2, hold_wobble: 5 };

export function trend(checks) {
  const pts = (checks || []).filter((c) => c?.metrics).sort((a, b) => (a.created || 0) - (b.created || 0));
  const last = pts[pts.length - 1], prev = pts[pts.length - 2];
  const changes = [];
  if (last && prev) {
    for (const [k, same] of Object.entries(SAME)) {
      const a = prev.metrics[k], b = last.metrics[k];
      if (!fin(a) || !fin(b)) continue;
      const better = (NORMS[k]?.better || 'lower') === 'higher' ? b - a : a - b;
      changes.push({ key: k, from: a, to: b, delta: r1(b - a), verdict: Math.abs(b - a) < same ? 'same' : better > 0 ? 'better' : 'worse' });
    }
  }
  return { points: pts.map((c) => ({ t: c.created, id: c.id, matched: c.metrics.matched, note_err: c.metrics.note_err })), changes, n: pts.length };
}

// ---- test aid ---------------------------------------------------------------------------------------
// What the simulated singer sings for a rep (?coachsim=1 in the browser, and the node tests): segments
// {t, d, from, to} in MIDI, with known mistakes: single notes off by SIM_NOTES, jumps 15% too small, one
// melody with a wrong turn, a held note that sinks 30¢, and range edges one up from your low and three
// down from your high.
export const SIM_NOTES = [12, -30, 45, -8, 20, -60, 5, 25, -15, 35];
const SIM_MEL = [10, -20, 30, -10, 40, -50];
export function simSegments(rep, voice) {
  const sing = rep.notes.filter((n) => !n.guide);
  const seg = (n, cFrom, cTo = cFrom) => ({ t: n.t + 0.08, d: n.d - 0.1, from: n.midi + cFrom / 100, to: n.midi + cTo / 100 });
  if (rep.task === 'notes') return [seg(sing[0], SIM_NOTES[rep.i % SIM_NOTES.length])];
  if (rep.task === 'intervals') {
    const T = (sing[1].midi - sing[0].midi) * 100;
    return [seg(sing[0], 10), seg(sing[1], 10 - 0.15 * T)];
  }
  if (rep.task === 'melody') return sing.map((n, j) => seg(n, (rep.i === 2 && j === 2 ? 400 : 0) + SIM_MEL[j % SIM_MEL.length]));
  if (rep.task === 'hold') return [seg(sing[0], 5, -25)];
  if (rep.task === 'range') {
    const n = sing[0], edge = rep.dir < 0 ? voice.low + 1 : voice.high - 3;
    return [{ t: n.t + 0.08, d: 2, from: n.midi, to: edge }, { t: n.t + 2.08, d: n.d - 2.2, from: edge, to: edge }];
  }
  return [];
}
