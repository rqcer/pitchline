// The thin fitted drift lines on the results chart: placed where your line is drawn (lag, octave).
//
//   node tests/heldlines.test.mjs

import assert from 'node:assert/strict';
import { DisplayTrace, driftColor, heldLines } from '../web/js/viz/trace.js';

let failed = 0;
const test = (name, fn) => {
  try { fn(); console.log(`  ok  ${name}`); } catch (e) { failed++; console.log(`  FAIL ${name}: ${e.message}`); }
};

console.log('held lines');

// A melody note 1.0-3.0 s at MIDI 60; you sing it an octave down, 70 ms late, sinking 25 c/s.
const N = 400, hop = 0.01;
const target = new Float32Array(N).fill(NaN);
for (let i = 100; i < 300; i++) target[i] = 60;
const song = { n: N, hop, target };
const lag = 7;
const midi = new Float32Array(N).fill(NaN);
for (let j = 100 + lag; j < 300 + lag; j++) midi[j] = 48 - 0.25 * ((j - 100 - lag) * hop);
const trace = new DisplayTrace(song);
for (let i = 0; i < N; i++) { const j = i + lag; trace.set(i, j < N ? midi[j] : NaN); }

// What heldnotes.py stores: [seconds of your frames, seconds, cents, cents], drift -25 c/s.
const held = { notes: [{ k: 0, b: -25, w: [1.15, 2.9, 4800, 4800 - 25 * 1.75] }] };

test('the line sits on your drawn line: shifted by the lag, in the octave shown', () => {
  const [l] = heldLines(song, trace, held, { lag, midi });
  assert.ok(Math.abs(l.t0 - (1.15 - lag * hop)) < 0.011 && Math.abs(l.t1 - (2.9 - lag * hop)) < 0.011, `${l.t0} ${l.t1}`);
  // The trace draws you at 48 + 12 = 60 (the note's octave); the line must be there, not an octave below.
  assert.ok(Math.abs(l.y0 - 60) < 0.05, l.y0);
  assert.ok(Math.abs((l.y1 - l.y0) / (l.t1 - l.t0) * 100 - -25) < 1.5, 'slope in cents per second');
  assert.equal(l.b, -25);
});

test('no octave offset when the line is drawn as sung', () => {
  const tr2 = new DisplayTrace(song, { flexible: false });
  for (let i = 0; i < N; i++) { const j = i + lag; tr2.set(i, j < N ? midi[j] : NaN); }
  const [l] = heldLines(song, tr2, held, { lag, midi });
  assert.ok(Math.abs(l.y0 - 48) < 0.05, l.y0);
});

test('notes with no fitted line, or no drawn pitch, are skipped', () => {
  assert.deepEqual(heldLines(song, trace, { notes: [{ b: 1 }, { b: 2, w: [1, 2, null, 5] }] }, { lag, midi }), []);
  assert.deepEqual(heldLines(song, trace, { notes: [{ b: 1, w: [3.5, 3.9, 100, 100] }] }, { lag, midi }), []); // nothing sung there
  assert.deepEqual(heldLines(song, trace, null, { lag, midi }), []);
});

test('colour: amber sinks, blue creeps up, white holds', () => {
  assert.equal(driftColor(-30), '#fbbf24');
  assert.equal(driftColor(25), '#7dd3fc');
  assert.ok(driftColor(-5).startsWith('rgba(255,255,255'));
});

if (failed) { console.log(`${failed} failed`); process.exit(1); }
console.log('all passed');
