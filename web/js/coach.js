// The Coach: short generated drills aimed at your weak spots (not song excerpts). Pure logic, no DOM, so
// node can test it: node tests/coach.test.mjs. The page lives in views/coach.js.
//
// Every scored drill is a few reps of "hear it, then sing it back": soft guide tones play a short pattern,
// one silent beat lets you hear it in your head first (audiation), then you sing the same notes while the
// live pitch is scored. The patterns and cues follow standard voice teaching: descending 5-1 / 8-5-1
// figures for jumps, staccato "ha" arpeggios for onsets, sustained tones (then messa di voce) for long
// notes, 5-note scales walking up by semitones for the top of the range, and sirens on a lip trill or a
// straw to warm up.

import { noteName } from './music.js';
import { coachLine } from './jumps.js';

export const LANDED = 50;      // cents: "in tune", the app's usual width
export const BULLSEYE = 25;    // cents: dead on
export const SETTLE_OK = 0.12; // s: a clean start is on the note within 120 ms (the profile's "clean start")
export const SCOOP = 50;       // cents under the note at the start that make a scoop
export const SINK = 20;        // cents lower at the end of a held note than at its start (scoring.js HELD_STEP)
export const SAFE_TOP = 70;    // no drill note at or above MIDI 71
export const SWELL_DB = 4;     // a messa di voce has to actually get louder in the middle
export const COVER_OK = 0.9;   // a jump counts only if you sing at least 90% of its distance (untrained
                               // singers shrink jumps: Pfordresher & Brown 2007), not just land near the note

// Which weak skill (profile key) each drill trains.
export const SKILL_DRILL = { leaps: 'jumps', attack: 'onsets', steady: 'held', edges: 'edge' };

export const DRILLS = {
  siren: {
    title: 'Warm-up: sirens', minutes: 1.5, reps: 5, scored: false,
    how: 'Lip trill, hum or sing through a straw, and follow the slide up and back down.',
    cues: ['Keep the buzz easy and steady; don’t push the volume.', 'Glide smoothly through the breaks, no bumps.'],
  },
  jumps: {
    title: 'Land the jump', minutes: 2.5, reps: 8, scored: true,
    how: 'Listen to the jump, hear the landing note in your head, then sing it back on “ah”.',
    cues: ['Hear the bottom note before you leave the top one.', 'Aim all the way down: on the way down most of us stop short.', 'Keep the top note’s lightness on the way down.'],
  },
  onsets: {
    title: 'Clean starts', minutes: 2, reps: 6, scored: true,
    how: 'Short, bouncy notes on “ha”. Start each one right on the pitch.',
    cues: ['Hear the pitch first, then start right on it.', 'Air and sound start together: no slide up into the note.', 'Breathe between the notes; keep them short.'],
  },
  held: {
    title: 'Steady long note', minutes: 2, reps: 5, scored: true,
    how: 'Listen, then hold the note on “oo” or “ah” until the bar ends.',
    cues: ['Keep the end of the note as energised as the start.', 'Ribs stay wide; don’t let the chest drop.', 'Listen to yourself all the way through.'],
    messaCues: ['Swell louder, then softer: the pitch line stays flat.', 'Start with a small swell; growing comes with time.'],
  },
  edge: {
    title: 'Top of your range', minutes: 2, reps: 7, scored: true,
    how: 'A 5-note scale up and down, one semitone higher each time. Light and easy.',
    cues: ['Lighter as you go up: don’t push.', 'Narrow the vowel toward “oo” or “ee” at the top.', 'Stop the climb the moment anything strains.'],
  },
};

// Level ladders: each step up changes one thing (the interval, the tempo or the starting note).
export const JUMP_LEVELS = [
  { name: '3–1 down', degrees: [4, 0], bpm: 60 },
  { name: '5–1 down', degrees: [7, 0], bpm: 60 },
  { name: '5–3–1 down', degrees: [7, 4, 0], bpm: 66 },
  { name: '1–5–1', degrees: [0, 7, 0], bpm: 66 },
  { name: '8–5–1', degrees: [12, 7, 0], bpm: 66 },
  { name: '8–5–1, quicker', degrees: [12, 7, 0], bpm: 84 },
  { name: '1–8–5–1', degrees: [0, 12, 7, 0], bpm: 72 },
  { name: '8–1, an octave down', degrees: [12, 0], bpm: 72 },
  { name: '8–1, quicker', degrees: [12, 0], bpm: 92 },
];
export const ONSET_LEVELS = [
  { name: '“ha” ×3 on one note', degrees: [0, 0, 0], bpm: 60 },
  { name: '1–3–5–3–1', degrees: [0, 4, 7, 4, 0], bpm: 60 },
  { name: '1–3–5–3–1, quicker', degrees: [0, 4, 7, 4, 0], bpm: 76 },
  { name: '1–3–5–8–5–3–1', degrees: [0, 4, 7, 12, 7, 4, 0], bpm: 72 },
  { name: '1–3–5–8–5–3–1, quicker', degrees: [0, 4, 7, 12, 7, 4, 0], bpm: 88 },
];
export const HELD_LEVELS = [
  { name: '4 s on a middle note', hold: 4, up: 0 },
  { name: '6 s on a middle note', hold: 6, up: 0 },
  { name: '6 s, a little higher', hold: 6, up: 3 },
  { name: '8 s, a little higher', hold: 8, up: 3 },
  { name: '6 s near the top', hold: 6, up: 6 },
  { name: 'Messa di voce: swell and fade over 6 s', hold: 6, up: 0, messa: true },
  { name: 'Messa di voce, 8 s, a little higher', hold: 8, up: 3, messa: true },
];
const SCALE = [0, 2, 4, 5, 7, 5, 4, 2, 0];

const num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const median = (a) => {
  if (!a.length) return NaN;
  const s = [...a].sort((x, y) => x - y), m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
};
const mean = (a) => (a.length ? a.reduce((s, x) => s + x, 0) / a.length : NaN);
const r0 = (v) => (v == null || v !== v ? null : Math.round(v));

// ---- your voice ---------------------------------------------------------------------------------
// Range (profile, else the range test in settings), the comfortable zone, the weak top register and the
// highest note a drill may use (one below your top, never 71 or above).
export function drillVoice(profile, settings) {
  const v = profile?.voice || {}, r = settings?.vocal_range || {};
  const low = num(v.low) ?? num(r.low) ?? 48;
  const high = Math.max(low + 12, num(v.high) ?? num(r.high) ?? 67);
  const top = Math.min(high - 1, SAFE_TOP);
  const zoneLo = clamp(num(v.zone?.lo) ?? low + 2, low, top - 10);
  const zoneHi = clamp(num(v.zone?.hi) ?? high - 4, zoneLo + 7, top);
  const hiReg = (profile?.registers || []).find((g) => g.name === 'high');
  const weakTop = clamp(num(hiReg?.lo) ?? zoneHi, zoneLo + 7, top);
  return { low, high, top, zoneLo, zoneHi, weakTop, mid: Math.round((zoneLo + zoneHi) / 2) };
}

export function maxLevel(key, voice) {
  if (key === 'jumps') return JUMP_LEVELS.length - 1;
  if (key === 'onsets') return ONSET_LEVELS.length - 1;
  if (key === 'held') return HELD_LEVELS.length - 1;
  if (key === 'edge') return Math.max(0, voice.top - (voice.weakTop - 3)); // the first scale's top note climbs
  return 0;
}

export function levelName(key, level, voice) {
  if (key === 'jumps') return JUMP_LEVELS[level].name;
  if (key === 'onsets') return ONSET_LEVELS[level].name;
  if (key === 'held') return HELD_LEVELS[level].name;
  if (key === 'edge') return `5-note scales from ${noteName(edgeTop(level, voice, 0) - 7)}`;
  return 'Lip trill, hum or straw';
}

// ---- reps ---------------------------------------------------------------------------------------
// Hear it, then sing it: the guide notes, a silent beat, then the same notes for you (judged). The skill check
// (skillcheck.js) builds its trials with it too.
export function callResponse(midis, beat, judge, { staccato = false, lastBeats = 2 } = {}) {
  const notes = [];
  const lens = midis.map((_, i) => (i === midis.length - 1 && !staccato ? lastBeats : 1) * beat);
  let t = 0.4;
  for (const guide of [true, false]) {
    midis.forEach((m, i) => {
      notes.push({ midi: m, t, d: staccato ? 0.42 * beat : lens[i] * 0.94, guide, judge: guide ? null : judge });
      t += lens[i];
    });
    if (guide) t += beat; // the silent beat: hear it in your head
  }
  return { notes, dur: t + 0.7 };
}

// The top note of the k-th scale in an edge session: starts 3 below your weak top register (plus one per
// level) and climbs a semitone a rep, never past the safe top. `stopAt` (after a strained top) caps it.
export function edgeTop(level, voice, k, stopAt = Infinity) {
  return Math.min(voice.weakTop - 3 + level + k, voice.top, stopAt);
}

// One rep of a drill. `k` is the rep number in this session (the start note walks up by semitones).
export function buildRep(key, level, voice, k = 0, { stopAt = Infinity } = {}) {
  if (key === 'siren') {
    const lo = voice.zoneLo + 1, hi = Math.min(voice.zoneHi + 1 + Math.min(k, 3), voice.top);
    const notes = [
      { midi: lo, to: hi, t: 0.4, d: 2.6, guide: true, glide: true },
      { midi: hi, to: lo, t: 3.0, d: 2.6, guide: true, glide: true },
    ];
    return { key, level: 0, notes, dur: 6.4 };
  }
  if (key === 'jumps') {
    const L = JUMP_LEVELS[level], span = Math.max(...L.degrees);
    const base = Math.max(voice.low + 2, voice.zoneLo + 1) + Math.floor(level / 3);
    const root = Math.min(base + (k % 4), voice.top - span);
    const rep = callResponse(L.degrees.map((d) => root + d), 60 / L.bpm, 'land');
    const down = L.degrees[L.degrees.length - 1] < L.degrees[L.degrees.length - 2];
    return { key, level, root, ...rep, ...(down ? { sing: 'Your turn: aim all the way down' } : {}) };
  }
  if (key === 'onsets') {
    const L = ONSET_LEVELS[level], span = Math.max(...L.degrees);
    const root = Math.min(voice.mid - 3 + Math.floor(level / 2) + (k % 4), voice.top - span);
    return { key, level, root, ...callResponse(L.degrees.map((d) => root + d), 60 / L.bpm, 'onset', { staccato: true }) };
  }
  if (key === 'held') {
    const L = HELD_LEVELS[level];
    const midi = Math.min(voice.mid - 2 + L.up + [0, 1, -1, 2, 0, 1][k % 6], voice.top - 1);
    const notes = [
      { midi, t: 0.4, d: 1.8, guide: true },
      { midi, t: 3.2, d: L.hold, guide: false, judge: 'hold', messa: !!L.messa },
    ];
    return { key, level, root: midi, messa: !!L.messa, notes, dur: 3.2 + L.hold + 0.8 };
  }
  if (key === 'edge') {
    const top = edgeTop(level, voice, k, stopAt), root = top - 7;
    return { key, level, root, top, ...callResponse(SCALE.map((d) => root + d), 60 / 100, 'scale') };
  }
  throw new Error(`unknown drill ${key}`);
}

// ---- scoring ------------------------------------------------------------------------------------
// Cents from the target, folded to the nearest octave (scoring is octave-flexible across the app).
export function centsOff(midi, target) {
  const e = (midi - target) * 100;
  return e - 1200 * Math.round(e / 1200);
}

function hopOf(frames) {
  const d = [];
  for (let i = 1; i < frames.length && d.length < 50; i++) d.push(frames[i].t - frames[i - 1].t);
  const h = median(d.filter((x) => x > 0));
  return h > 0 && h < 0.05 ? h : 0.005;
}

// How one sung note went. frames: [{t, midi, db}] on the rep's clock (seconds, latency already taken
// off; midi NaN when unvoiced). You may start up to `late` s after the beat and still count.
export function noteResult(frames, note, { early = 0.12, late = 0.4 } = {}) {
  const hop = hopOf(frames);
  const a = note.t - early, b = note.t + note.d + late;
  const win = frames.filter((f) => f.t >= a && f.t <= b);
  // Onset: the start of the first run of 30 ms of voice (a stray frame isn't you starting).
  let onset = null, runStart = null, prevT = -1;
  for (const f of win) {
    if (f.midi === f.midi) {
      if (runStart == null || f.t - prevT > 2.5 * hop) runStart = f.t;
      prevT = f.t;
      if (f.t - runStart >= 0.03) { onset = runStart; break; }
    } else if (runStart != null && f.t - prevT > 2.5 * hop) runStart = null;
  }
  const voicedS = win.filter((f) => f.midi === f.midi).length * hop;
  if (onset == null || voicedS < Math.min(0.15, note.d * 0.4)) return { sung: false };
  const end = Math.min(b, onset + note.d);
  const seq = win.filter((f) => f.t >= onset && f.t <= end && f.midi === f.midi).map((f) => ({ t: f.t, e: centsOff(f.midi, note.midi), db: f.db }));
  const startErr = median(seq.filter((x) => x.t <= onset + 0.05).map((x) => x.e));
  // Settled: the first moment after which 50 ms in a row stay within LANDED.
  let settle = null;
  for (let i = 0; i < seq.length && settle == null; i++) {
    let j = i, ok = true;
    for (; j < seq.length && seq[j].t <= seq[i].t + 0.05; j++) if (Math.abs(seq[j].e) > LANDED) { ok = false; break; }
    if (ok && j > i + 2 && seq[j - 1].t - seq[i].t >= 0.04) settle = seq[i].t - onset;
  }
  const body = seq.filter((x) => x.t >= onset + Math.max(settle ?? 0.1, 0.06));
  const errs = body.map((x) => x.e);
  if (errs.length < 3) return { sung: true, onset: onset - note.t, settle, startErr, scoop: startErr <= -SCOOP, err: NaN, landed: false, bullseye: false };
  const err = median(errs);
  const in50 = errs.filter((e) => Math.abs(e) <= LANDED).length / errs.length;
  let drift = null, swell = null;
  if (body.length && body[body.length - 1].t - body[0].t >= 1.2) {
    const k = Math.floor(body.length / 3);
    drift = mean(errs.slice(-k)) - mean(errs.slice(0, k));
    const dbs = body.map((x) => x.db).filter((v) => typeof v === 'number' && Number.isFinite(v));
    if (dbs.length >= 15) {
      const f = Math.max(1, Math.floor(dbs.length / 5)), m = Math.floor(dbs.length / 3);
      swell = Math.max(...dbs.slice(m, dbs.length - m)) - mean([...dbs.slice(0, f), ...dbs.slice(-f)]);
    }
  }
  return {
    sung: true, onset: onset - note.t, settle, startErr, scoop: startErr <= -SCOOP, err, in50, drift, swell,
    landed: Math.abs(err) <= LANDED && in50 >= 0.5, bullseye: Math.abs(err) <= BULLSEYE && in50 >= 0.6,
  };
}

// How much of each jump of 3+ semitones you sang: (your second note − your first) ÷ the written jump, from
// the two notes' settled medians, so being sharp or flat on both cancels out. cover null when unsung.
export function jumpCovers(sing, res) {
  const out = [];
  for (let i = 1; i < sing.length; i++) {
    const semis = sing[i].midi - sing[i - 1].midi, a = res[i - 1], b = res[i];
    if (Math.abs(semis) < 3) continue;
    const both = a.sung && b.sung && Number.isFinite(a.err) && Number.isFinite(b.err);
    out.push({ i, semis, cover: both ? (semis + (b.err - a.err) / 100) / semis : null });
  }
  return out;
}

// Score a rep. ok: it counts as landed (the progression counts these). Plus what to tell you.
export function scoreRep(rep, frames) {
  const sing = rep.notes.filter((n) => !n.guide);
  if (rep.key === 'siren') {
    const g = rep.notes, a = g[0].t, b = g[g.length - 1].t + g[g.length - 1].d;
    const n = frames.filter((f) => f.t >= a && f.t <= b), v = n.filter((f) => f.midi === f.midi).length;
    const share = n.length ? v / n.length : 0;
    return { ok: share >= 0.3, unscored: true, voiced: Math.round(share * 100) };
  }
  const res = sing.map((n) => noteResult(frames, n));
  if (rep.key === 'jumps') {
    const lands = res.slice(1), last = lands[lands.length - 1];
    const dir = Math.sign(sing[sing.length - 1].midi - sing[sing.length - 2].midi) || -1;
    const covers = jumpCovers(sing, res), lastCover = covers.length ? covers[covers.length - 1].cover : null;
    const ok = lands.every((x) => x.landed) && covers.every((c) => c.cover == null || c.cover >= COVER_OK);
    return {
      ok, great: ok && lands.every((x) => x.bullseye), dir,
      cover: lastCover == null ? null : Math.round(lastCover * 100), // % of the last 3+ semitone jump's distance (not always the rep's last interval)
      cents: last.sung ? r0(last.err) : null,
      reach: last.sung ? r0(last.err * dir) : null, // + past the note, − short of it
      settle: last.sung && last.settle != null ? Math.round(last.settle * 1000) / 1000 : null,
      landed: lands.filter((x) => x.landed).length, of: lands.length,
    };
  }
  if (rep.key === 'onsets') {
    const clean = res.filter((x) => x.sung && !x.scoop && x.settle != null && x.settle <= SETTLE_OK && x.landed).length;
    const st = res.filter((x) => x.sung && x.settle != null).map((x) => x.settle);
    return {
      ok: clean >= res.length - 1, great: clean === res.length, clean, of: res.length,
      scoops: res.filter((x) => x.sung && x.scoop).length,
      settle: st.length ? Math.round(median(st) * 1000) / 1000 : null,
    };
  }
  if (rep.key === 'held') {
    const x = res[0];
    const drift = x.sung && x.drift != null ? r0(x.drift) : null;
    const sink = drift != null && drift <= -SINK, rise = drift != null && drift >= SINK;
    const swell = x.sung && x.swell != null ? Math.round(x.swell * 10) / 10 : null;
    let ok = !!(x.sung && x.landed && drift != null && !sink && !rise);
    if (rep.messa) ok = ok && swell != null && swell >= SWELL_DB;
    return {
      ok, great: ok && x.bullseye && Math.abs(drift) < 10, cents: x.sung ? r0(x.err) : null, drift, sink, rise, swell,
      settle: x.sung && x.settle != null ? Math.round(x.settle * 1000) / 1000 : null, messa: !!rep.messa,
    };
  }
  if (rep.key === 'edge') {
    const landed = res.filter((x) => x.landed).length, top = res[4];
    return {
      ok: landed >= res.length - 1, great: landed === res.length, landed, of: res.length, top: rep.top,
      topCents: top.sung ? r0(top.err) : null, topOk: !!top.landed,
    };
  }
  throw new Error(`unknown drill ${rep.key}`);
}

// One line about a rep, for the chips under the timeline.
export function repText(key, s) {
  if (s.unscored) return s.ok ? 'Done' : 'Didn’t hear you';
  const c = (v) => `${Math.abs(v)}¢`;
  if (key === 'jumps') {
    if (s.cents == null) return 'Didn’t hear the landing';
    const how = Math.abs(s.reach) <= 10 ? 'dead on' : s.reach < 0 ? `${c(s.reach)} short` : `${c(s.reach)} past it`;
    if (s.cover == null) return `${s.landed}/${s.of} landed · last ${how}`;
    const cue = s.dir < 0 && s.cover < 98 ? ': aim all the way down' : '';
    return `${s.landed}/${s.of} landed · last ${how} · you covered ${s.cover}% of the last big jump${cue}`;
  }
  if (key === 'onsets') return `${s.clean}/${s.of} clean${s.scoops ? ` · ${s.scoops} scooped` : ''}`;
  if (key === 'held') {
    if (s.cents == null) return 'Didn’t hear the note';
    const d = s.drift == null ? '' : s.sink ? ` · sank ${c(s.drift)}` : s.rise ? ` · rose ${c(s.drift)}` : ' · steady';
    return `${s.cents === 0 ? 'on pitch' : `${c(s.cents)} ${s.cents < 0 ? 'flat' : 'sharp'}`}${d}${s.messa && s.swell != null ? ` · swell ${Math.round(s.swell)} dB` : ''}`;
  }
  if (key === 'edge') return `${s.landed}/${s.of} in tune · top ${noteName(s.top)} ${s.topOk ? '✓' : s.topCents == null ? 'missed' : `${c(s.topCents)} ${s.topCents < 0 ? 'flat' : 'sharp'}`}`;
  return '';
}

// ---- progression --------------------------------------------------------------------------------
// After each rep: step up once 4 of the last 5 reps at this level landed (about 80%); step down when 3 of
// the last 4 missed. `oks` are this level's reps so far. Returns the change: +1, -1 or 0.
export function adapt(oks, level, max) {
  const last = (k) => oks.slice(-k);
  if (oks.length >= 5 && last(5).filter(Boolean).length >= 4 && level < max) return 1;
  if (oks.length >= 4 && last(4).filter((x) => !x).length >= 3 && level > 0) return -1;
  return 0;
}

// The edge ladder climbs inside a session, so its level moves between sessions instead: up after 80%
// of reps landed, down after 30% or less.
export function sessionStep(oks, level, max) {
  if (!oks.length) return level;
  const share = oks.filter(Boolean).length / oks.length;
  return share >= 0.8 ? Math.min(max, level + 1) : share <= 0.3 ? Math.max(0, level - 1) : level;
}

// A top note that went wrong twice in a row ends the climb: the rest of the session stays a semitone lower.
export function edgeStop(results) {
  for (let i = 1; i < results.length; i++) {
    const a = results[i - 1], b = results[i];
    if (!a.topOk && !b.topOk && a.top === b.top) return a.top - 1;
  }
  return Infinity;
}

// Where a drill starts today: where the last session of it ended.
export function startLevel(key, sessions, voice) {
  const mine = (sessions || []).filter((s) => s.drill === key && Number.isInteger(s.level_end));
  const last = mine.reduce((a, s) => (!a || (s.created || 0) > (a.created || 0) ? s : a), null);
  return last ? clamp(last.level_end, 0, maxLevel(key, voice)) : 0;
}

// "Last: 6/8 landed at 8–5–1 · best 88% · 4 sessions"
export function progressLine(key, sessions, voice) {
  const mine = (sessions || []).filter((s) => s.drill === key).sort((a, b) => (a.created || 0) - (b.created || 0));
  if (!mine.length) return 'New for you';
  if (key === 'siren') return `Done ${mine.length} time${mine.length === 1 ? '' : 's'}`;
  const last = mine[mine.length - 1];
  const pct = (s) => (s.reps ? Math.round((100 * s.landed) / s.reps) : 0);
  const best = Math.max(...mine.map(pct));
  const lvl = Number.isInteger(last.level_end) && voice ? ` · now at ${levelName(key, clamp(last.level_end, 0, maxLevel(key, voice)), voice)}` : '';
  return `Last: ${last.landed}/${last.reps} landed${lvl} · best ${best}% · ${mine.length} session${mine.length === 1 ? '' : 's'}`;
}

// ---- why this drill, from your own numbers ----------------------------------------------------------
export function whyFor(key, p) {
  if (!p) return null;
  if (key === 'siren') return 'Lip trills, humming and straws warm the voice up with the least effort, so the drills after this start easier.';
  if (key === 'jumps') {
    const down = (p.intervals?.classes || []).filter((c) => c.dir === 'down' && c.cls !== 'step' && c.cls !== 'repeat' && c.n);
    const n = down.reduce((s, c) => s + c.n, 0);
    if (!n) return null;
    const it = Math.round(down.reduce((s, c) => s + c.inTune * c.n, 0) / n);
    const ctx = (p.tendencies?.contexts || []).find((c) => c.key === 'after_down');
    const b = ctx ? Math.round(ctx.bias) : null;
    const how = b == null || Math.abs(b) < 8 ? '' : b > 0 ? `, usually ${b}¢ short of the note` : `, usually ${-b}¢ past it`;
    const cover = coachLine(p.jumps);
    return `After a jump down you land in tune ${it}% of the time${how}.${cover ? ` ${cover}` : ''}`;
  }
  if (key === 'onsets') {
    const a = p.attack;
    if (!a?.n) return null;
    return `You start ${Math.round(a.clean)}% of long notes cleanly; on ${Math.round(a.scoops)}% you scoop up from below.`;
  }
  if (key === 'held') {
    const s = p.sustain;
    if (!s?.n) return null;
    const d = num(p.tendencies?.drift?.median) ?? num(s.drift);
    const tail = d != null && d <= -3 ? `; held notes sag about ${Math.abs(Math.round(d))}¢ a second` : `; a typical one wobbles ±${Math.round(s.wobble || 0)}¢`;
    return `You hold ${Math.round(s.steady)}% of long notes steady${tail}.`;
  }
  if (key === 'edge') {
    const g = (p.registers || []).find((x) => x.name === 'high');
    if (!g) return null;
    const bias = Math.round(g.bias || 0);
    return `Your top notes (${g.from}–${g.to}) are ${Math.round(g.inTune)}% in tune${Math.abs(bias) >= 8 ? `, usually ${Math.abs(bias)}¢ ${bias < 0 ? 'flat' : 'sharp'}` : ''}. Short, light reps train them safely.`;
  }
  return null;
}

// Today's routine: the warm-up, then the drills for your weakest skills first (about 10 minutes).
export function planRoutine(profile, sessions, settings) {
  const voice = drillVoice(profile, settings);
  const skill = (k) => (profile?.skills || []).find((s) => s.key === k);
  const order = Object.keys(SKILL_DRILL).map((k, i) => ({ k, i, v: num(skill(k)?.score) ?? num(skill(k)?.value) ?? 50 + i }))
    .sort((a, b) => a.v - b.v || a.i - b.i).map((x) => SKILL_DRILL[x.k]);
  const drills = ['siren', ...order].map((key) => {
    const level = startLevel(key, sessions, voice);
    const d = DRILLS[key];
    const sk = Object.keys(SKILL_DRILL).find((k) => SKILL_DRILL[k] === key);
    const s = sk && skill(sk);
    return {
      key, title: d.title, minutes: d.minutes, reps: d.reps, scored: d.scored, how: d.how,
      cues: key === 'held' && HELD_LEVELS[level].messa ? d.messaCues : d.cues,
      why: whyFor(key, profile), level, levelName: levelName(key, level, voice),
      skill: s ? { key: s.key, label: s.label, score: num(s.score) } : null,
      progress: progressLine(key, sessions, voice),
    };
  });
  return { voice, drills, minutes: drills.reduce((t, d) => t + d.minutes, 0) };
}

// The Coach drill behind a profile warm-up ("Warm up: interval jumps" -> 'jumps'), or '' for the routine.
export function drillForWarmup(title) {
  const t = String(title || '').toLowerCase();
  if (/jump|interval/.test(t)) return 'jumps';
  if (/start|onset|scoop/.test(t)) return 'onsets';
  if (/long|held|steady|sustain/.test(t)) return 'held';
  if (/high|top/.test(t)) return 'edge';
  return '';
}

// The drill to suggest for a skill (results page), or null.
export function drillForSkill(skillKey) {
  return SKILL_DRILL[skillKey] || null;
}

// What gets saved for a finished drill (POST /api/drills).
export function sessionRecord(key, levelStart, levelEnd, results, startedAt, durationS) {
  const scored = results.filter((r) => !r.unscored);
  return {
    drill: key, level_start: levelStart, level_end: levelEnd, started: startedAt, duration: Math.round(durationS),
    reps: results.length, landed: results.filter((r) => r.ok).length, great: scored.filter((r) => r.great).length,
    results: results.slice(0, 60),
  };
}
