// The "N¢ sharp/flat on average" offset (stats.bias) must read a steady offset at its real size.
// A melody of short notes with mostly small steps lets the global lag search lock onto a spurious lag for a
// singer far off pitch (review6: a steady +300¢ singer read "200¢ sharp"). node tests/bias.test.mjs
import assert from 'node:assert/strict';
import { buildSongModel } from '../web/js/analysis.js';
import { scoreTake } from '../web/js/scoring.js';

// 0.2 s notes stepping 70, 67, 66, 65, 64, 63 (steps -3, -1, -1, -1, -1, +7) for 30 s.
const hop = 0.01, N = 3000, cycle = [70, 67, 66, 65, 64, 63];
const notes = [], cents = new Array(N).fill(0);
for (let k = 0; k * 20 < N; k++) {
  const midi = cycle[k % cycle.length], a = k * 20, b = Math.min(N, a + 20);
  notes.push({ s: a * hop, e: b * hop - 0.04, p: midi, n: midi });
  for (let i = a; i < b - 4; i++) cents[i] = midi * 100;
}
const song = buildSongModel({ hop, duration: N * hop, ref: { cents, conf: cents.map((c) => (c ? 90 : 0)), rms: cents.map(() => -20) },
  notes, lines: [], tuning_cents: 0, range: { low: 60, high: 72 }, key: { tonic: 0, mode: 'major' }, beats: [] }, 0);

// The simulated singer: the target plus `off` cents on every melody frame, `late` frames behind.
function take(off, late = 0) {
  const midi = new Float32Array(song.n).fill(NaN), rms = new Float32Array(song.n).fill(-90), sung = new Uint8Array(song.n).fill(1);
  for (let i = 0; i + late < song.n; i++) if (song.target[i] === song.target[i]) { midi[i + late] = song.target[i] + off / 100; rms[i + late] = -18; }
  return scoreTake(song, { midi, rms, sung }, { octaveFlexible: true });
}

let failed = 0;
const test = (label, fn) => { try { fn(); console.log(`  ok  ${label}`); } catch (e) { failed++; console.error(`  FAIL ${label}\n       ${e.message}`); } };
// (A moderate offset that one melody step cancels exactly, like +150¢ against -1 semitone steps, can still
// fool the lag search; that needs an offset-free lag search, not this fix.)
for (const off of [300, -300, 250]) {
  test(`a steady ${off > 0 ? '+' : ''}${off}¢ singer reads about ${off}¢`, () => {
    const r = take(off);
    assert.ok(Math.abs(r.stats.bias - off) <= 25, `bias ${Math.round(r.stats.bias)} (lag ${r.stats.lagMs} ms, ${Math.round(r.stats.inTune)}% in tune)`);
  });
}
test('an in-tune singer gets no offset (no chip: under 5¢)', () => {
  const r = take(0);
  assert.ok(Math.abs(r.stats.bias) < 5, `bias ${r.stats.bias}`);
});
test('an in-tune singer 150 ms late keeps the aligned offset (no chip) and is seen as late', () => {
  const r = take(0, 15);
  assert.ok(Math.abs(r.stats.bias) < 5, `bias ${r.stats.bias}`);
  assert.ok(r.stats.lagMs >= 80, `lag ${r.stats.lagMs}`);
});
test('a singer 40¢ sharp reads about 40¢', () => {
  const r = take(40);
  assert.ok(Math.abs(r.stats.bias - 40) <= 8, `bias ${r.stats.bias}`);
});
if (failed) process.exitCode = 1;
else console.log('bias: all passed');
