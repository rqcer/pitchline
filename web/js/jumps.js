// Your jumps (the engine's jumps.py, as profile.jumps): the words and colours of the jump map on the
// Profile, its headline and the coaching line. Pure (no DOM), so tests can run it: node tests/jumps.test.mjs
// A bin is {dir: 'up'|'down', size, lo, hi, n, err, reach, ratio, landed, trend, worst}. reach is the
// landing error along the jump: negative = you fell short of it, positive = you went past it.

import { fmtTime } from './music.js';

export const NEUTRAL = 25;   // cents: within this a bin lands the right distance (jumps.py NEUTRAL_CENTS)
export const MIN_N = 5;      // jumps a bin needs before it says anything (jumps.py MIN_BIN)
export const SIZE_NAMES = ['Steps', 'Small jumps', 'Medium jumps', 'Big jumps'];
export const SIZE_HINTS = ['1–2 semitones', '3–4 semitones, a third', '5–7 semitones, a fourth or fifth', '8–12 semitones, a sixth to an octave'];

// short | past | ok (within the neutral band) | none (not enough singing yet), and how strong (0-1).
export function cellTone(bin) {
  if (!bin || bin.reach == null || bin.n < MIN_N) return { kind: 'none', strength: 0 };
  const a = Math.abs(bin.reach);
  if (a <= NEUTRAL) return { kind: 'ok', strength: 0 };
  return { kind: bin.reach < 0 ? 'short' : 'past', strength: Math.min(1, Math.max(0.3, (a - NEUTRAL) / 75)) };
}

// The cell's fill: neutral within 25¢, amber when you fall short, blue when you go past, stronger with size.
export function cellColor(bin) {
  const t = cellTone(bin);
  if (t.kind === 'none') return 'rgba(154,163,181,0.06)';
  if (t.kind === 'ok') return 'rgba(154,163,181,0.18)';
  const alpha = (0.2 + 0.6 * t.strength).toFixed(2);
  return t.kind === 'short' ? `rgba(251,191,36,${alpha})` : `rgba(96,165,250,${alpha})`;
}

// The two medians can disagree in a skewed bin (ratio 1.01 next to "40¢ short"): then talk in cents.
export const ratioAgrees = (b) => b?.ratio != null && b.reach != null && (b.reach < 0) === (b.ratio < 1);

// Big number in the cell: how much of the distance you cover (jumps of 3+ semitones), else the cents.
export function cellMain(bin) {
  if (cellTone(bin).kind === 'none') return '–';
  if (ratioAgrees(bin)) return `${Math.round(bin.ratio * 100)}%`;
  return `${bin.reach > 0 ? '+' : bin.reach < 0 ? '−' : ''}${Math.abs(Math.round(bin.reach))}¢`;
}

export function reachText(reach) {
  const r = Math.round(reach);
  if (Math.abs(r) <= 10) return 'right on';
  return `${Math.abs(r)}¢ ${r < 0 ? 'short' : 'past'}`;
}

export function cellSub(bin) {
  const t = cellTone(bin);
  if (t.kind === 'none') return bin && bin.n ? `${bin.n} so far` : 'none yet';
  return t.kind === 'ok' ? 'right distance' : reachText(bin.reach);
}

export function binName(bin) {
  return `${SIZE_NAMES[bin.size]} ${bin.dir}`;
}

// What to do about it, in the jump's own direction.
export function cueFor(bin) {
  const t = cellTone(bin);
  if (t.kind === 'short') return bin.dir === 'down' ? 'Aim all the way down.' : 'Reach all the way up.';
  if (t.kind === 'past') return 'Aim a touch short of where it feels.';
  return '';
}

// The bin to talk about: the biggest miss, trusting a bin more the more jumps it rests on (a few big
// jumps can't outshout many medium ones). null when every bin with enough singing is within the band.
export function focusBin(jumps) {
  const bins = (jumps?.bins || []).filter((b) => b.n >= MIN_N && b.reach != null && Math.abs(b.reach) > NEUTRAL);
  if (!bins.length) return null;
  const weight = (b) => Math.abs(b.reach) * Math.min(1, b.n / 20);
  return bins.reduce((best, b) => (weight(b) > weight(best) ? b : best));
}

// The card's headline: one plain sentence and the cue, e.g. "Medium jumps down (5–7 semitones, a fourth
// or fifth): you cover about 94% of the distance." + "Aim all the way down."
export function jumpHeadline(jumps) {
  const bins = (jumps?.bins || []).filter((b) => b.n >= MIN_N && b.reach != null);
  if (!bins.length) return { text: 'Sing a few more songs and your jumps will map here: how far you move on each size of jump, up and down.', cue: '', bin: null };
  const b = focusBin(jumps);
  if (!b) return { text: 'Your jumps land the right distance in every size you sing often (within 25¢).', cue: 'Keep it there in new songs.', bin: null };
  const what = `${binName(b)} (${SIZE_HINTS[b.size]})`;
  let text;
  if (ratioAgrees(b) && b.reach < 0) text = `${what}: you cover about ${Math.round(b.ratio * 100)}% of the distance.`;
  else if (ratioAgrees(b)) text = `${what}: you go about ${Math.round((b.ratio - 1) * 100)}% too far.`;
  else text = `${what}: you land about ${Math.abs(Math.round(b.reach))}¢ ${b.reach < 0 ? 'short' : 'past'}.`;
  return { text, cue: cueFor(b), bin: b };
}

// "Across jumps of 3 or more semitones you cover 95% of the distance going up and 92% going down."
export function slopeLine(jumps) {
  const s = jumps?.slope || {};
  const pct = (v) => `${Math.round(v.value * 100)}%`;
  if (s.up && s.down) return `Across jumps of 3 or more semitones you cover ${pct(s.up)} of the distance going up and ${pct(s.down)} going down.`;
  const one = s.up ? ['up', s.up] : s.down ? ['down', s.down] : null;
  return one ? `Across jumps of 3 or more semitones going ${one[0]} you cover ${pct(one[1])} of the distance.` : '';
}

// The trend of a bin, in words: your latest take of each song against your earlier ones.
export function trendText(bin) {
  const t = bin?.trend;
  if (!t) return '';
  if (t.change === 'better') return `Getting better: ${reachText(t.recent)} in your latest takes, ${reachText(t.older)} before.`;
  if (t.change === 'worse') return `Slipping: ${reachText(t.recent)} in your latest takes, ${reachText(t.older)} before.`;
  return 'About the same as in your earlier takes.';
}

// One worst spot, for the list under the map: "0:42 · jump down to E3 · 62¢ short, 85% of the jump".
export function spotText(w) {
  const parts = [fmtTime(w.t), w.spot?.label || 'jump', reachText(w.reach) + (w.ratio != null ? `, ${Math.round(w.ratio * 100)}% of the jump` : '')];
  if (w.takes > 1) parts.push(`${w.takes} takes`);
  return parts.join(' · ');
}

// The coaching line for the Coach's "Land the jump" (its why), from the jump map. '' when it has nothing.
export function coachLine(jumps) {
  const b = focusBin(jumps);
  if (!b || b.ratio == null || b.reach >= 0) return '';
  return `On ${SIZE_NAMES[b.size].toLowerCase()} ${b.dir} in your songs you cover about ${Math.round(b.ratio * 100)}% of the distance.`;
}
