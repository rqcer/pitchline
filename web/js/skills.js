// Pure helpers for the singing profile: the level scale, chart geometry and practice links.
// No DOM, so the tests can run them.

import { spanFor } from './drill.js';

export const LEVELS = ['Beginner', 'Developing', 'Intermediate', 'Advanced'];
export const LEVEL_COLORS = ['#f87171', '#fbbf24', '#a3e635', '#34d399'];

// A position on the level scale (0-1 Beginner, 1-2 Developing, 2-3 Intermediate, 3-4 Advanced).
export function levelOf(index) {
  if (index == null || !isFinite(index)) return null;
  const i = Math.max(0, Math.min(3, Math.floor(index)));
  return {
    i, name: LEVELS[i], color: LEVEL_COLORS[i],
    next: i < 3 ? LEVELS[i + 1] : null,
    progress: i < 3 ? Math.max(0, Math.min(1, index - i)) : 1,
  };
}

// Where a level index sits along a track split into the four levels (0..1).
export function trackFraction(index) {
  return index == null ? 0 : Math.max(0, Math.min(1, index / 4));
}

// Points of a radar polygon: one axis per value (0..4 on the level scale, null counts as 0),
// starting at the top and going clockwise.
export function radarPoints(values, cx, cy, radius) {
  const n = values.length;
  return values.map((v, k) => {
    const a = -Math.PI / 2 + (2 * Math.PI * k) / n;
    const r = radius * Math.max(0, Math.min(4, v ?? 0)) / 4;
    return { x: cx + r * Math.cos(a), y: cy + r * Math.sin(a), angle: a };
  });
}

// Trailing mean over k points (fewer at the start), for the trend line.
export function rolling(values, k = 5) {
  const out = [];
  let sum = 0;
  for (let i = 0; i < values.length; i++) {
    sum += values[i];
    if (i >= k) sum -= values[i - k];
    out.push(sum / Math.min(i + 1, k));
  }
  return out;
}

// What opening a plan item does: the practice screen loops a line when these session keys are
// set before it opens (see practice.js), at one of its speeds.
const SPEEDS = ['1', '0.9', '0.8', '0.7'];
export function practiceTarget(item) {
  if (!item?.song_id) return null;
  const session = {};
  if (item.spot && item.spot.s != null && item.spot.e > item.spot.s) {
    // A named jump or note: loop just that spot (see drill.js), not the whole line.
    session['pitchline.loopSpan'] = JSON.stringify(spanFor(item.spot, item.speed));
  } else if (item.line != null && Number.isInteger(item.line) && item.line >= 0) {
    session['pitchline.loopLine'] = String(item.line);
    const sp = item.speed != null ? String(item.speed) : null;
    if (sp && SPEEDS.includes(sp) && sp !== '1') session['pitchline.loopSpeed'] = sp;
  }
  if (Number.isInteger(item.shift) && item.shift !== 0 && Math.abs(item.shift) <= 7) session['pitchline.shift'] = String(item.shift);
  return { hash: `#/sing/${item.song_id}`, session };
}

export function signedCents(c) {
  if (c == null || !isFinite(c)) return '';
  const r = Math.round(c);
  if (Math.abs(r) < 3) return 'centred';
  return `${Math.abs(r)}¢ ${r > 0 ? 'sharp' : 'flat'}`;
}

// ---- progress after a take and the "what to practise next" strip (views/progress.js) ----
export const SKILL_UNITS = { pitch: 'in tune', steady: 'steady', timing: 'on time', attack: 'clean', leaps: 'landed', edges: 'in tune' };

// "78% steady", or "62/100" for expression (same wording as the Profile page).
export function skillValueText(s) {
  if (s?.value == null) return '–';
  return s.key === 'expression' ? `${Math.round(s.value)}/100` : `${Math.round(s.value)}% ${SKILL_UNITS[s.key]}`;
}

// How a take moved your level, in plain words: { name, next, pct, delta, change, note }.
// prog is `progress` from GET /api/profile?take=<id>.
export function levelSummary(prog) {
  const L = prog?.level;
  const lv = L ? levelOf(L.index) : null;
  if (!lv) return null;
  const out = { name: lv.name, next: lv.next, pct: Math.round(lv.progress * 100), delta: null, change: '', note: '' };
  if (!prog.counts) { out.note = 'Practising a section doesn’t change your level. Sing the whole song through to update it.'; return out; }
  if (!prog.latest) { out.note = 'This is an older take, so your level is shown as it stands now.'; return out; }
  if (!prog.before) { out.note = 'This first take sets your starting level; it firms up as you sing more songs.'; return out; }
  const d = prog.delta ?? 0;
  out.delta = d;
  out.change = d === 0 ? 'no change' : `${d > 0 ? '+' : '−'}${Math.abs(d)}`;
  const was = levelOf(prog.before.index);
  if (was && was.i < lv.i) out.note = `You’ve moved up to ${lv.name}.`;
  else if (was && was.i > lv.i) out.note = `Back in ${lv.name} for now: your level follows your latest takes.`;
  else if (d < 0) out.note = 'A little lower this time. Your level follows your latest takes, so one take only nudges it.';
  else if (d === 0) out.note = 'Steady: one take rarely moves it much.';
  return out;
}

// One next step as plain text for a button and a line: { title, detail, button }. Lines are named by
// number and time, never by their words.
export function stepText(step, songTitle, fmt) {
  if (!step) return null;
  const pct = step.speed != null ? `${Math.round(parseFloat(step.speed) * 100)}%` : null;
  if (step.spot && step.reason === 'line') {
    const sp = step.spot, at = fmt(sp.ps ?? sp.s);
    const lead = sp.kind === 'jump' ? `the ${sp.label}` : `${sp.label || 'this note'}`;
    return { title: `Drill ${lead} (${at})${pct && pct !== '100%' ? ` at ${pct} speed` : ''}`,
      detail: `It was the shakiest spot in your weakest line (line ${step.line + 1}). Loop just that spot until it lands, then sing the line through.`, button: 'Drill this spot' };
  }
  if (step.line != null && step.reason === 'line') {
    return { title: `Loop line ${step.line + 1} (${fmt(step.t)})${pct && pct !== '100%' ? ` at ${pct} speed` : ''}`,
      detail: `It was your weakest line this time (it scored ${step.score}). Loop it until it feels easy, then sing the song through.`, button: 'Loop it' };
  }
  if (step.reason === 'key' || step.shift) {
    return { title: step.title, detail: 'Part of the melody sat outside your range the way you sang it. A better key lets you work on tuning instead of reaching.', button: 'Try this key' };
  }
  return { title: step.title, detail: step.detail || '', button: step.kind === 'loop' ? 'Loop it' : 'Sing' };
}

// A compact line for the library strip: what to work on, and the key or line it's at.
export function suggestionText(item) {
  const what = item.why || (item.kind === 'loop' ? 'Weakest recent line' : 'Worth singing next');
  let where = '';
  if (item.spot) where = `${item.spot.label || 'one spot'} · line ${item.line + 1}${item.speed && String(item.speed) !== '1' ? ` at ${Math.round(parseFloat(item.speed) * 100)}%` : ''}`;
  else if (item.line != null) where = `line ${item.line + 1}${item.speed && String(item.speed) !== '1' ? ` at ${Math.round(parseFloat(item.speed) * 100)}%` : ''}`;
  else if (item.shift) where = item.key && item.key !== 'as written' ? item.key : `key ${item.shift > 0 ? '+' : '−'}${Math.abs(item.shift)}`;
  else where = 'original key';
  return { what, where };
}

// Up to n plan items that open a song (the warm-up has none), one per song.
export function nextUp(plan, n = 3, ready = () => true) {
  const seen = new Set(), out = [];
  for (const a of plan || []) {
    if (!a.song_id || seen.has(a.song_id) || !ready(a.song_id)) continue;
    seen.add(a.song_id);
    out.push(a);
    if (out.length >= n) break;
  }
  return out;
}
