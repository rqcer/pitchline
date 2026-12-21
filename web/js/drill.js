// Drilling one spot: a short loop around a jump or a note, scored on that spot only.
// Pure helpers (no DOM) so tests can run them: node tests/drill.test.mjs
// A "spot" is { s, e, ps?, pe?, midi?, kind: 'jump'|'note', semis?, label? }: the focus note's
// start/end in seconds, and for a jump the note you jump from.

export const LANDED_CENTS = 50;   // same "in tune" width as the rest of the app
export const LANDED_SHARE = 0.6;  // "for most of the note"
export const MIN_LOOP = 1.5, MAX_LOOP = 4;
const SPEED_STEPS = [0.7, 0.8, 0.9, 1];

// The loop around a spot: from just before the note you jump from (or a beat before the note),
// to a little after the focus note ends, kept to 1.5-4 s. The engine adds the lead-in.
export function spotLoop(spot, duration = Infinity) {
  const start = spot.ps != null ? spot.ps : spot.s;
  let a = start - 0.4, b = spot.e + 0.4;
  if (b - a > MAX_LOOP) a = Math.max(a, b - MAX_LOOP);        // long notes: keep the end of it
  if (b - a < MIN_LOOP) { const m = (a + b) / 2; a = m - MIN_LOOP / 2; b = m + MIN_LOOP / 2; }
  if (a < 0) { b -= a; a = 0; }
  if (b > duration) { a = Math.max(0, a - (b - duration)); b = duration; }
  return { a: Math.round(a * 100) / 100, b: Math.round(b * 100) / 100, lead: 0.8 };
}

// Did this pass land the focus note? errs: per-frame error in cents (NaN = not judged, octave
// handled by the caller's scoring). Judged after the first 100 ms (or 20% of a short note), the
// attack, so a clean slide into the centre still counts. null when too little was sung to say.
export function focusResult(errs, hop, spot) {
  const dur = spot.e - spot.s;
  const skip = Math.min(0.1, dur * 0.2);
  const i0 = Math.max(0, Math.round((spot.s + skip) / hop)), i1 = Math.min(errs.length, Math.round(spot.e / hop));
  let judged = 0, hit = 0;
  for (let i = i0; i < i1; i++) {
    const e = errs[i];
    if (e !== e) continue;
    judged++;
    if (Math.abs(e) <= LANDED_CENTS) hit++;
  }
  const total = Math.max(1, i1 - i0);
  if (judged < 5 || judged < total * 0.4) return null;
  return { landed: hit / judged >= LANDED_SHARE, share: hit / judged, frames: judged };
}

// "3 of the last 5 passes landed" (history: array of booleans, oldest first).
export function tally(history, n = 5) {
  const last = history.slice(-n);
  const landed = last.filter(Boolean).length;
  const some = history.length > n ? 'the last ' : '';
  return { landed, of: last.length, text: last.length ? `${landed} of ${some}${last.length} pass${last.length === 1 ? '' : 'es'} landed` : '' };
}

// One gentle suggestion once it lands consistently: 3 in a row, or 4 of the last 5 (needs 5 passes
// on the slower speeds). At full speed the next step is the whole line. Returns null until then.
export function speedSuggestion(history, speed) {
  const last3 = history.slice(-3), last5 = history.slice(-5);
  const steady = (last3.length === 3 && last3.every(Boolean)) || (last5.length === 5 && last5.filter(Boolean).length >= 4);
  if (!steady) return null;
  const next = SPEED_STEPS.find((s) => s > speed + 1e-6);
  if (next == null) return { speed: null, text: 'This spot is landing. Try singing the whole line through.' };
  const pct = Math.round(next * 100);
  return { speed: next, text: `This is landing consistently. Try ${pct}% speed.`, button: `${pct}% speed` };
}

// The take's worst jump: a leap of 3+ semitones within a phrase that landed 50-150 cents off the
// note (beyond that you sang another note, which is a different job). errs as in focusResult.
// range limits it to what was sung. Returns a spot with how it missed, or null.
export function worstJump(notes, errs, hop, range = null, noteLabel = (m) => String(m)) {
  let best = null;
  for (let k = 1; k < notes.length; k++) {
    const p = notes[k - 1], nt = notes[k];
    const semis = Math.round(nt.n - p.n);
    if (Math.abs(semis) < 3 || nt.s - p.e > 0.35) continue;
    if (range && (p.s < range[0] || nt.e > range[1])) continue;
    const i0 = Math.round(nt.s / hop) + 6, i1 = Math.min(errs.length, i0 + 25);
    const v = [];
    for (let i = i0; i < i1; i++) if (errs[i] === errs[i]) v.push(errs[i]);
    if (v.length < 5) continue;
    v.sort((a, b) => a - b);
    const land = v[v.length >> 1];
    const a = Math.abs(land);
    if (a <= LANDED_CENTS || a > 150) continue;
    if (!best || a > best.abs) best = { abs: a, land, spot: { kind: 'jump', ps: p.s, pe: p.e, s: nt.s, e: nt.e, midi: nt.n, semis,
      label: `jump ${semis > 0 ? 'up' : 'down'} to ${noteLabel(nt.n)}` } };
  }
  if (!best) return null;
  const c = Math.round(best.abs);
  return { spot: best.spot, cents: c, sharp: best.land > 0,
    title: `The ${best.spot.label} lands ${c}¢ ${best.land > 0 ? 'sharp' : 'flat'}` };
}

// Session payload for practice.js (pitchline.loopSpan) from a spot.
export function spanFor(spot, speed, duration = Infinity) {
  const { a, b } = spotLoop(spot, duration);
  const out = { a, b, focus: { s: spot.s, e: spot.e, midi: spot.midi ?? null }, label: spot.label || (spot.kind === 'jump' ? 'this jump' : 'this note') };
  if (spot.ps != null) { out.focus.ps = spot.ps; out.focus.pe = spot.pe; }
  if (speed != null && [0.7, 0.8, 0.9].includes(+speed)) out.speed = String(+speed);
  return out;
}

// ---- the jump ladder (the Profile's "Your jumps" opens a spot with it) ----------------------------
// Hear it, then sing it slow, then at full speed, then inside its phrase (research: slow before fast,
// and hear it first). Each sung step passes on the landing rule above (focusResult) twice in a row.
export const LADDER = [
  { key: 'listen', title: 'Listen', speed: 0.7, text: 'Listen first: hear the jump in the original voice. You sing from the next pass.' },
  { key: 'slow', title: '70% speed', speed: 0.7, text: 'Sing it at 70% speed. Land it twice in a row to move on.' },
  { key: 'full', title: 'Full speed', speed: 1, text: 'Now at full speed. Land it twice in a row.' },
  { key: 'phrase', title: 'In the phrase', speed: 1, text: 'Now sing the whole phrase around it, landing the jump twice in a row.' },
];
export const LADDER_PASSES = 2;

// The loopSpan payload that opens a spot with the ladder, from its first step (70%, listening).
export function ladderSpan(spot, duration = Infinity) {
  return { ...spanFor(spot, LADDER[0].speed, duration), ladder: 0 };
}

// After a pass: the next ladder state. state {step, hist, done}; landed: true/false for a sung pass
// (focusResult), null for the listening pass. A step ends after LADDER_PASSES landed passes in a row.
export function ladderAfterPass(state, landed) {
  const st = { step: state.step, hist: [...(state.hist || [])], done: !!state.done };
  if (st.done) return st;
  if (LADDER[st.step].key === 'listen') {
    if (landed !== null) return st; // a sung pass during "listen" (listen-first was off): wait for the listening one
    return { step: st.step + 1, hist: [], done: false };
  }
  if (landed == null) return st;
  st.hist.push(!!landed);
  const run = st.hist.slice(-LADDER_PASSES);
  if (run.length === LADDER_PASSES && run.every(Boolean)) {
    if (st.step === LADDER.length - 1) return { step: st.step, hist: st.hist, done: true };
    return { step: st.step + 1, hist: [], done: false };
  }
  return st;
}

// What the panel shows: each step as done / now / next, the instruction, and the run so far.
export function ladderView(state) {
  const steps = LADDER.map((s, i) => ({ title: s.title, state: state.done || i < state.step ? 'done' : i === state.step ? 'now' : 'next' }));
  if (state.done) return { steps, text: 'You landed it at every step. Sing the whole song through to use it for real.', run: '' };
  const cur = LADDER[state.step];
  let run = '';
  if (cur.key !== 'listen' && state.hist?.length) {
    let n = 0;
    for (let i = state.hist.length - 1; i >= 0 && state.hist[i]; i--) n++;
    run = n ? `${n} of ${LADDER_PASSES} in a row` : 'Missed: go again';
  }
  return { steps, text: `Step ${state.step + 1} of ${LADDER.length}: ${cur.text}`, run };
}

// The last step's loop: the lyric line (or phrase) holding the jump, so you sing it in context. lines:
// [{t, end}] as the song model has them. 4-12 s around the jump (a line that is little more than the jump
// gets some of its neighbours); never smaller than the spot's loop.
export function phraseLoop(spot, lines = [], duration = Infinity) {
  const own = spotLoop(spot, duration);
  const t0 = spot.ps != null ? spot.ps : spot.s;
  const ln = lines.find((l) => l.t <= t0 + 0.05 && t0 < (l.end ?? l.t + 4));
  let a = ln ? ln.t - 0.15 : t0 - 2.5, b = ln ? (ln.end ?? ln.t + 4) + 0.35 : spot.e + 2.5;
  if (b < spot.e + 0.4) b = spot.e + 0.4;
  if (b - a > 12) { a = Math.max(a, t0 - 6); b = Math.min(b, a + 12); }
  if (b - a < 4) { const pad = (4 - (b - a)) / 2; a -= pad; b += pad; }
  a = Math.max(0, Math.min(a, own.a));
  b = Math.min(duration, Math.max(b, own.b));
  return { a: Math.round(a * 100) / 100, b: Math.round(b * 100) / 100, lead: 1.0 };
}
