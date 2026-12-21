// Held notes that sink flat (or creep sharp) while you hold them: the coach's note and its guards.
//
//   node tests/helddrift.test.mjs

import assert from 'node:assert/strict';
import { buildSongModel } from '../web/js/analysis.js';
import { heldLean, insightsFor, scoreTake, storedNoteAccuracy } from '../web/js/scoring.js';

// 16 one-second notes with short breaths between them.
const notes = [];
for (let k = 0, t = 0.5; k < 16; k++, t += 1.25) { const n = [57, 60, 62, 64, 65, 67, 64, 62][k % 8]; notes.push({ s: t, e: t + 1.0, p: n, n }); }
const N = Math.round((notes.at(-1).e + 1) / 0.01);
// fall(k, x): cents away from the note at fraction x of note k (the original singer's line).
const songWith = (fall = () => 0) => {
  const cents = new Array(N).fill(0);
  notes.forEach((nt, k) => {
    const a = Math.round(nt.s / 0.01), b = Math.round(nt.e / 0.01);
    for (let i = a; i < b; i++) cents[i] = Math.round(nt.n * 100 + fall(k, (i - a) / (b - a)));
  });
  return buildSongModel({ hop: 0.01, duration: N * 0.01, ref: { cents, conf: cents.map((c) => (c ? 90 : 0)), rms: cents.map(() => -20) },
    notes, lines: [], phrases: [], tuning_cents: 0, range: { low: 57, high: 67 }, key: { tonic: 0, mode: 'major' }, beats: [] }, 0);
};
// A take that follows the notes, `dev(k, x)` cents off at fraction x of note k (plus a touch of jitter).
const takeWith = (song, dev) => {
  const take = { midi: new Float32Array(N).fill(NaN), rms: null, sung: new Uint8Array(N).fill(1) };
  notes.forEach((nt, k) => {
    const a = Math.round(nt.s / 0.01), b = Math.round(nt.e / 0.01);
    for (let i = a; i < b; i++) take.midi[i] = nt.n + (dev(k, (i - a) / (b - a)) + 3 * Math.sin(i * 1.7)) / 100;
  });
  return take;
};
const flatSong = songWith();
const score = (dev, song = flatSong) => scoreTake(song, takeWith(song, dev), { octaveFlexible: true });
const titles = (r) => r.insights.map((i) => i.title.toLowerCase()).join(' | ');
let passed = 0;
const test = (label, fn) => {
  try { fn(); passed++; console.log(`  ok  ${label}`); } catch (e) { console.error(`  FAIL ${label}\n       ${e.message}`); process.exitCode = 1; }
};

const SINKING = new Set([0, 1, 3, 4, 6, 8, 9, 11, 12, 14]); // 10 of 16 notes slide 60 cents a second
const sinks = (k, x) => (SINKING.has(k) ? -60 * x : 0);

const steady = score(() => 0);
test('steady long notes: no drift note, and they are called steady', () => {
  assert.equal(heldLean(steady.stats.held), 0);
  assert.ok(!/sink|creep/.test(titles(steady)), titles(steady));
  assert.ok(/steady sustained/.test(titles(steady)), titles(steady));
});

const vib = score((k, x) => 35 * Math.sin(2 * Math.PI * 5.5 * x));
test('vibrato on long notes is not drift', () => {
  assert.equal(heldLean(vib.stats.held), 0, JSON.stringify(vib.stats.held));
});

const sag = score(sinks);
test('long notes that sink as you hold them get the note, with counts and size', () => {
  const h = sag.stats.held;
  assert.equal(h.notes, 16);
  assert.equal(h.sink, 10);
  assert.equal(h.rise, 0);
  assert.ok(h.sinkCents <= -25 && h.sinkCents >= -40, `sinkCents ${h.sinkCents}`);
  const ins = sag.insights.find((i) => /sink flat/.test(i.title));
  assert.ok(ins, titles(sag));
  assert.match(ins.detail, /^10 of your 16 long notes slid down/);
  assert.match(ins.detail, new RegExp(`about ${-h.sinkCents}¢`));
  assert.ok(/breath/.test(ins.detail), ins.detail);
});
test('...and are not also praised as steady', () => {
  assert.ok(!/steady sustained/.test(titles(sag)), titles(sag));
});

const creep = score((k, x) => -sinks(k, x));
test('long notes that creep sharp get the mirror note', () => {
  assert.equal(heldLean(creep.stats.held), 1);
  assert.ok(/creep sharp/.test(titles(creep)) && !/sink flat/.test(titles(creep)), titles(creep));
});

const mixed = score((k, x) => (k % 2 ? -60 * x : 60 * x));
test('as many rising as sinking notes is no pattern', () => {
  assert.equal(heldLean(mixed.stats.held), 0, JSON.stringify(mixed.stats.held));
});

const few = score((k, x) => (k < 3 ? -60 * x : 0));
test('a few sinking notes are not a pattern', () => {
  assert.equal(heldLean(few.stats.held), 0, JSON.stringify(few.stats.held));
});

test('when the original singer falls off the same notes, it is the style, not you', () => {
  const styled = score(sinks, songWith(sinks));
  assert.equal(styled.stats.held.sink, 0, JSON.stringify(styled.stats.held));
  assert.ok(!/sink flat/.test(titles(styled)), titles(styled));
});

test('moving on to another note (over 100 cents) is not drift', () => {
  const jumps = score((k, x) => (SINKING.has(k) && x > 0.6 ? -200 : 0));
  assert.equal(jumps.stats.held.sink, 0, JSON.stringify(jumps.stats.held));
});

test('a take saved earlier gets the note from its pitch line', () => {
  const take = takeWith(flatSong, sinks);
  const stored = storedNoteAccuracy(flatSong, take, { lag: sag.lag, flexible: true });
  assert.deepEqual(stored.held, sag.stats.held);
  const { held, ...oldStats } = sag.stats; // what a take saved before this change has
  assert.ok(held);
  const before = insightsFor(flatSong, { ...sag, stats: oldStats }, { octaveFlexible: true });
  const after = insightsFor(flatSong, { ...sag, stats: { ...oldStats, held: stored.held } }, { octaveFlexible: true });
  assert.ok(!before.some((i) => /sink flat/.test(i.title)));
  assert.ok(after.some((i) => /sink flat/.test(i.title)));
});

console.log(`${passed} passed${process.exitCode ? ', some FAILED' : ''}`);
