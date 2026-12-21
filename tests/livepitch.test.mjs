// Live pitch line timing and octave decisions (web/js/audio/yin.js), plus the metrics of
// tests/livepitch_eval.mjs (the offline check on real takes).
// node tests/livepitch.test.mjs

import assert from 'node:assert/strict';
import * as Y from '../web/js/audio/yin.js';
import { counts, summary } from './livepitch_eval.mjs';

let passed = 0;
const test = (label, fn) => {
  try { fn(); passed++; console.log(`  ok  ${label}`); } catch (e) { console.error(`  FAIL ${label}\n       ${e.message}`); process.exitCode = 1; }
};

const SR = 48000;
const midiOf = (hz) => 69 + 12 * Math.log2(hz / 440);
// A sung-like tone gliding +/-4 semitones around A3 every 2 s, with its instantaneous pitch.
const glideHz = (t) => 220 * 2 ** ((Math.sin(2 * Math.PI * 0.5 * t) * 4) / 12);
function glide(dur = 4) {
  const x = new Float32Array(SR * dur);
  let ph = 0;
  for (let i = 0; i < x.length; i++) {
    ph += (2 * Math.PI * glideHz(i / SR)) / SR;
    x[i] = 0.1 * (Math.sin(ph) + 0.5 * Math.sin(2 * ph) + 0.25 * Math.sin(3 * ph));
  }
  return x;
}
// How late (ms) a pitch line is: where it moves, the time shift that would put each value on the truth.
function lateMs(points) {
  const d = [];
  for (const [t, m] of points) {
    const slope = (midiOf(glideHz(t + 0.001)) - midiOf(glideHz(t - 0.001))) / 0.002;
    if (t < 0.5 || t > 3.5 || Math.abs(slope) < 10 || m !== m) continue;
    d.push(((midiOf(glideHz(t)) - m) / slope) * 1000);
  }
  d.sort((a, b) => a - b);
  return d[d.length >> 1];
}
function run(x, onFrame) {
  const tr = new Y.PitchTracker(SR, {});
  for (let s = 0; s < x.length; s += 128) tr.push(x.subarray(s, s + 128), Math.min(128, x.length - s), s / SR, onFrame);
}

test('each reading is stamped with the time of the sound it measured (within 1.5 ms)', () => {
  // The difference function compares the newest samples, so a change shows as soon as it is sung;
  // comparing the oldest ones put every reading ~6 ms after its stamp.
  const pts = [];
  run(glide(), (fr) => { if (fr.f0 > 0) pts.push([fr.t, midiOf(fr.f0)]); });
  const late = lateMs(pts);
  assert.ok(Math.abs(late) < 1.5, `readings ${late.toFixed(2)} ms late`);
});

test('the smoothed line lands on the 10 ms song grid on time (within 2.5 ms on average)', () => {
  // engine.js + practice.js: smoother, readings placed LIVE.shiftMs earlier, the last reading per frame
  // kept. Where the readings fall against the grid moves the line by up to half a reading (2.5 ms).
  const lates = [];
  for (const phase of [0, 60, 120, 180]) {
    const sm = Y.liveSmoother();
    const line = new Float32Array(400).fill(NaN);
    const x = glide();
    const y = new Float32Array(x.length + phase);
    y.set(x, phase);
    const tr = new Y.PitchTracker(SR, {});
    for (let s = 0; s < y.length; s += 128) {
      tr.push(y.subarray(s, s + 128), Math.min(128, y.length - s), (s - phase) / SR, (fr) => {
        const m = sm.push(fr.f0 > 0 && fr.conf >= 0.5 ? midiOf(fr.f0) : NaN, fr.conf, NaN);
        const i = Math.round((fr.t - Y.LIVE.shiftMs / 1000) / 0.01);
        if (i >= 0 && i < line.length) line[i] = m;
      });
    }
    lates.push(lateMs(Array.from(line, (m, i) => [i / 100, m])));
  }
  const mean = lates.reduce((a, b) => a + b, 0) / lates.length;
  const shown = lates.map((v) => v.toFixed(1)).join(', ');
  assert.ok(Math.abs(mean) < 2.5 && lates.every((v) => Math.abs(v) < 5.5), `line late by ${shown} ms`);
});

const feed = (sm, seq, conf, hint = () => NaN) => seq.map((m, k) => sm.push(m, conf, hint(k)));

test('a clear octave leap you really sing is shown at once, even against the melody', () => {
  // You sing 60 then leap to 72 where the melody stays on 60 (an octave above the guide).
  const seq = [...Array(60).fill(60), ...Array(200).fill(72)];
  const out = feed(Y.liveSmoother(), seq, 0.99, () => 60);
  const low = out.slice(66).filter((v) => v === v && Math.abs(v - 60) < 1).length;
  assert.equal(low, 0, `${low} readings folded down to the melody's octave`);
  // The same leap read unsurely is still treated as a likely slip and folded at first.
  const unsure = feed(Y.liveSmoother(), seq, 0.8, () => 60);
  assert.ok(unsure.slice(66, 100).every((v) => v !== v || Math.abs(v - 60) < 1), 'an unsure slip was not folded');
});

test('a clear phrase in the melody\'s own octave is not pulled down to the octave learned for the song', () => {
  // A song sung an octave down for 4 s (45 against melody 57), then you sing the melody's own octave.
  const seq = [...Array(800).fill(45), ...Array(200).fill(57)];
  const out = feed(Y.liveSmoother(), seq, 0.99, () => 57);
  const pulled = out.slice(806).filter((v) => v === v && Math.abs(v - 45) < 1).length;
  assert.equal(pulled, 0, `${pulled} readings pulled an octave down`);
});

test('a clear reading ends a fold started by unsure ones', () => {
  // Unsure readings an octave low (folded up to 57), then the tracker reads 45 clearly: believe it.
  const sm = Y.liveSmoother();
  feed(sm, Array(60).fill(57), 0.99);
  const folded = feed(sm, Array(6).fill(45), 0.7);
  assert.ok(folded.every((v) => v !== v || Math.abs(v - 57) < 1), 'the unsure low readings were not folded');
  const clear = feed(sm, Array(10).fill(45), 0.99);
  assert.ok(Math.abs(clear.at(-1) - 45) < 0.1 && Math.abs(clear[2] - 45) < 0.1, `shown ${clear.map((v) => v.toFixed(0)).join(',')}`);
});

test('eval metrics: a perfect line scores 100 with no lag; a line 2 frames late reads as lag 2', () => {
  const n = 3000, G = new Float32Array(n).fill(NaN), rms = new Float32Array(n).fill(-80);
  for (let i = 0; i < n; i++) {
    const ph = i % 300;
    if (ph >= 40 && ph < 260) { G[i] = 57 + 5 * Math.floor(i / 300) % 7 + 0.3 * Math.sin(i / 4); rms[i] = -30; }
  }
  const s = summary(counts(G, G, rms, 0, n, -50));
  assert.equal(s.rpa, 100);
  assert.equal(s.gross, 0);
  assert.equal(s.fa, 0);
  assert.ok(Math.abs(s.lag) < 0.05, `lag ${s.lag}`);
  const late = new Float32Array(n).fill(NaN);
  late.set(G.subarray(0, n - 2), 2);
  const s2 = summary(counts(late, G, rms, 0, n, -50));
  assert.ok(Math.abs(s2.lag - 2) < 0.2, `lag ${s2.lag}`);
  assert.ok(s2.onset50 === 2, `onset ${s2.onset50}`);
  const oct = G.map((g) => g - 12);
  assert.equal(summary(counts(oct, G, rms, 0, n, -50)).octave, 100);
});

console.log(`${passed} passed${process.exitCode ? ', some FAILED' : ''}`);
