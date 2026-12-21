// Live pitch tracker (web/js/audio/yin.js) on synthetic singing with known pitch.
// node tests/yin.test.mjs

import assert from 'node:assert/strict';
import * as Y from '../web/js/audio/yin.js';
import { readings, voice } from './synth_voice.mjs';

let passed = 0;
const test = (label, fn) => {
  try { fn(); passed++; console.log(`  ok  ${label}`); } catch (e) { console.error(`  FAIL ${label}\n       ${e.message}`); process.exitCode = 1; }
};
const notesAt = (ms) => ms.map((m, i) => ({ s: 0.3 + i * 1.0, e: 1.1 + i * 1.0, midi: m }));
// Readings inside notes (past 80 ms of attack): voiced share, within 50 c, octave/harmonic slips, median error.
function score(c) {
  const rd = readings(Y, voice({ dur: c.notes.at(-1).e + 0.4, ...c }));
  let tot = 0, v = 0, ok = 0, slips = 0;
  const errs = [];
  for (const r of rd) {
    const nt = c.notes.find((n) => r.t >= n.s + 0.08 && r.t <= n.e - 0.06);
    if (!nt) continue;
    tot++;
    if (r.midi !== r.midi) continue;
    v++;
    const e = r.midi - nt.midi;
    if (Math.abs(e) <= 0.5) { ok++; errs.push(Math.abs(e) * 100); } else if ([12, 19, 24, -12].some((k) => Math.abs(e - k) <= 0.5)) slips++;
  }
  errs.sort((a, b) => a - b);
  return { voiced: v / tot, within: ok / tot, slips: slips / tot, med: errs[errs.length >> 1] };
}

console.log('yin');
test('weak fundamental (low male voice, first harmonic -24 dB): no octave-high readings', () => {
  const r = score({ notes: notesAt([47, 50, 52, 55, 57, 59, 62]), h1Db: -24, h2Db: -6 });
  assert.ok(r.within >= 0.98 && r.slips === 0, JSON.stringify(r)); // was 71% within, 29% on a harmonic
});
test('breathy singing is still heard', () => {
  const r = score({ notes: notesAt([48, 52, 55, 59, 62, 64, 67]), hnrDb: 3 });
  assert.ok(r.voiced >= 0.85 && r.within >= 0.75, JSON.stringify(r)); // was 54% voiced, 45% within
});
test('off-grid pitches read to under half a cent', () => {
  const r = score({ notes: notesAt([47.3, 52.71, 58.44, 63.17, 68.9]) });
  assert.ok(r.within === 1 && r.med < 0.5, JSON.stringify(r));
});
test('wide vibrato across the whole range: fully voiced, no slips', () => {
  const r = score({ notes: notesAt([46, 50, 55, 60, 65, 69, 71]), vibCents: 50 });
  assert.ok(r.voiced === 1 && r.slips === 0, JSON.stringify(r));
});
test('room noise alone is silence', () => {
  const x = voice({ notes: [], dur: 3 });
  assert.ok(readings(Y, x).every((r) => r.midi !== r.midi));
});
console.log(`${passed} passed${process.exitCode ? ', some FAILED' : ''}`);
