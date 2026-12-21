// What you see of your pitch (viz/trace.js) and the octave rules of the live smoother (yin.js).
// node tests/display.test.mjs

import assert from 'node:assert/strict';
import { MedianSmoother, liveSmoother } from '../web/js/audio/yin.js';
import { DisplayTrace, NeedleCents, OneEuro, ShownPitch } from '../web/js/viz/trace.js';

let passed = 0;
const test = (label, fn) => {
  try { fn(); passed++; console.log(`  ok  ${label}`); } catch (e) { console.error(`  FAIL ${label}\n       ${e.message}`); process.exitCode = 1; }
};
let seed = 11;
const rnd = () => { seed = (seed * 1664525 + 1013904223) >>> 0; return seed / 2 ** 32; };
const gauss = () => Math.sqrt(-2 * Math.log(rnd() + 1e-12)) * Math.cos(2 * Math.PI * rnd());

// A melody of notes [{s, e, n}] as the song model DisplayTrace needs (10 ms frames).
function songOf(notes, dur) {
  const n = Math.round(dur / 0.01), target = new Float32Array(n).fill(NaN);
  for (const nt of notes) for (let i = Math.round(nt.s / 0.01); i < Math.round(nt.e / 0.01); i++) target[i] = nt.n;
  return { n, hop: 0.01, target };
}
// Times the line moved by an octave or more that you didn't sing (sung: what you sang per frame).
const octaveJumps = (pos, sung) => {
  let j = 0;
  for (let i = 1; i < pos.length; i++) {
    if (pos[i] !== pos[i] || pos[i - 1] !== pos[i - 1]) continue;
    if (Math.abs((pos[i] - pos[i - 1]) - (sung[i] - sung[i - 1])) >= 10) j++;
  }
  return j;
};

console.log('display');

test('line smoothing: a new note shows within 25 ms', () => {
  const f = new OneEuro();
  let reached = null;
  for (let k = 0; k < 200; k++) {
    const t = k * 0.005, y = f.push((t < 0.5 ? 60 : 62) + 0.03 * gauss(), t);
    if (t >= 0.5 && reached === null && Math.abs(y - 62) < 0.3) reached = t - 0.5;
  }
  assert.ok(reached !== null && reached <= 0.025, `took ${reached}`);
});

test('line smoothing: keeps most of a vibrato, removes jitter', () => {
  const f = new OneEuro(), g = new OneEuro();
  let lo = Infinity, hi = -Infinity, jIn = 0, jOut = 0, prev = NaN;
  for (let k = 0; k < 600; k++) {
    const t = k * 0.005;
    const y = f.push(60 + 0.4 * Math.sin(2 * Math.PI * 5.5 * t), t);
    if (t > 1.5) { lo = Math.min(lo, y); hi = Math.max(hi, y); }
    const x = 60 + 0.1 * gauss(), z = g.push(x, t);
    if (t > 0.5) { jIn += (x - 60) ** 2; if (prev === prev) jOut += (z - 60) ** 2; }
    prev = z;
  }
  assert.ok((hi - lo) / 0.8 >= 0.75, `vibrato kept ${((hi - lo) / 0.8).toFixed(2)}`);
  assert.ok(Math.sqrt(jOut / jIn) <= 0.5, `jitter ratio ${Math.sqrt(jOut / jIn).toFixed(2)}`);
});

test('line never flips octave when you sit half way between octaves of the note', () => {
  const song = songOf([{ s: 0, e: 3, n: 60 }], 3);
  const tr = new DisplayTrace(song);
  const sung = Array.from({ length: song.n }, (_, i) => 54 + (i % 2 ? 0.3 : -0.3) + 0.2 * Math.sin(i / 5));
  sung.forEach((m, i) => tr.set(i, m));
  assert.equal(octaveJumps(tr.pos, sung), 0);
});

test('line never flips when the melody leaps and you arrive late', () => {
  const song = songOf([{ s: 0, e: 1, n: 60 }, { s: 1, e: 2, n: 67 }, { s: 2, e: 3, n: 57 }], 3);
  const tr = new DisplayTrace(song);
  const sung = Array.from({ length: song.n }, (_, i) => { const t = i * 0.01; return t < 1.15 ? 60 : t < 2.15 ? 67 : 57; });
  sung.forEach((m, i) => tr.set(i, m));
  assert.equal(octaveJumps(tr.pos, sung), 0);
});

test('line follows you onto the bar when you take a high note an octave down', () => {
  const song = songOf([{ s: 0, e: 1, n: 50 }, { s: 1, e: 2, n: 62 }], 2);
  const tr = new DisplayTrace(song);
  for (let i = 0; i < song.n; i++) tr.set(i, i < 100 ? 50 : 50.2);  // stays at 50: the 62 an octave down
  assert.ok(Math.abs(tr.pos[150] - 62.2) < 0.01, `drawn at ${tr.pos[150]}`);
  // It waits ~0.2 s first: at that point you could just be late off the previous note.
  let wrong = 0;
  for (let i = 100; i < 200; i++) if (Math.abs(tr.pos[i] - 62.2) > 1) wrong++;
  assert.ok(wrong <= 25, `${wrong} frames off the bar`);
});

test('two readings in one 10 ms frame give the same result as one', () => {
  const song = songOf([{ s: 0, e: 2, n: 60 }], 2);
  const a = new DisplayTrace(song), b = new DisplayTrace(song);
  for (let i = 0; i < song.n; i++) {
    const m = 60 + 0.4 * Math.sin(i / 7) + (i > 100 ? 0.6 : 0);
    a.set(i, m);
    b.set(i, m + 3);  // an earlier reading for the same frame, then the final one
    b.set(i, m);
  }
  assert.deepEqual(Array.from(b.cls), Array.from(a.cls));
  assert.deepEqual(Array.from(b.pos), Array.from(a.pos));
});

test('colours stay put while you wobble around a band edge', () => {
  const song = songOf([{ s: 0, e: 2, n: 60 }], 2);
  const tr = new DisplayTrace(song);
  for (let i = 0; i < song.n; i++) tr.set(i, 60 + (25 + 4 * Math.sin(i * 1.3)) / 100);
  let changes = 0;
  for (let i = 1; i < song.n; i++) if (tr.cls[i] !== tr.cls[i - 1]) changes++;
  assert.equal(changes, 0);
});

test('colours change within 50 ms when you clearly move to another band', () => {
  const song = songOf([{ s: 0, e: 2, n: 60 }], 2);
  const tr = new DisplayTrace(song);
  for (let i = 0; i < song.n; i++) tr.set(i, i < 100 ? 60.05 : 60.8);
  assert.equal(tr.cls[99], 0);
  assert.equal(tr.cls[105], 2);
});

test('needle: calm through a wobble, quick on a new note', () => {
  const nd = new NeedleCents();
  let lo = Infinity, hi = -Infinity, at = null;
  for (let k = 0; k < 400; k++) {
    const t = k * 0.008;  // about 120 screen frames a second
    const c = t < 2 ? 30 * Math.sin(2 * Math.PI * 5 * t) : 150;
    const y = nd.push(c, t);
    if (t > 1 && t < 2) { lo = Math.min(lo, y); hi = Math.max(hi, y); }
    if (t >= 2 && at === null && Math.abs(y - 150) < 20) at = t - 2;
  }
  assert.ok(hi - lo <= 24, `swing ${(hi - lo).toFixed(1)} cents (input 60)`);
  assert.ok(at !== null && at <= 0.04, `new note after ${at}`);
});

test('shown pitch starts afresh after a pause', () => {
  const sp = new ShownPitch();
  sp.push(60, 0); sp.push(60, 0.005);
  assert.equal(sp.push(NaN, 0.01), NaN);
  assert.equal(sp.push(67, 0.2), 67);
});

console.log('smoother');

const feed = (sm, seq, hint = () => NaN) => seq.map((m, k) => sm.push(m, 0.9, hint(k)));

test('vocal range: readings far below your lowest note are lifted an octave', () => {
  const sm = liveSmoother();
  sm.setRange({ low: 46, high: 71 });
  const out = feed(sm, Array(40).fill(37));
  assert.ok(Math.abs(out[39] - 49) < 0.01, `got ${out[39]}`);
  sm.setRange(null);
  const sm2 = liveSmoother();
  assert.ok(Math.abs(feed(sm2, Array(40).fill(37))[39] - 37) < 0.01);
});

test('a few readings an octave up inside a note are folded back', () => {
  const sm = liveSmoother();
  const seq = [...Array(60).fill(57), ...Array(4).fill(69), ...Array(40).fill(57)];
  const out = feed(sm, seq);
  assert.ok(out.every((v) => v !== v || Math.abs(v - 57) < 0.6), 'blip shown');
});

test('a slip onto a harmonic two octaves up is folded back', () => {
  const sm = liveSmoother();
  const seq = [...Array(60).fill(48), ...Array(30).fill(72), ...Array(20).fill(48)];
  const out = feed(sm, seq);
  assert.ok(out.slice(60, 90).every((v) => v !== v || Math.abs(v - 48) < 0.6), 'harmonic shown');
});

test('melody hint: low readings at a note start do not drag the rest of the note down', () => {
  // Real vocals often start a note with a few readings an octave low; the rest of the note is right.
  const sm = liveSmoother();
  const seq = [...Array(12).fill(45), ...Array(80).fill(57)];
  const out = feed(sm, seq, () => 57);
  const wrong = out.slice(20).filter((v) => v === v && Math.abs(v - 57) > 1).length;
  assert.ok(wrong <= 2, `${wrong} readings an octave low`);
});

test('melody hint follows the octave you sing in (a song sung an octave down)', () => {
  const sm = liveSmoother();
  // You sing 45 (melody 57) for a while; then a stretch of readings on the 2nd harmonic (57).
  const seq = [...Array(800).fill(45), ...Array(40).fill(57), ...Array(80).fill(45)];
  const out = feed(sm, seq, () => 57);
  const pulledUp = out.slice(800, 920).filter((v) => v === v && Math.abs(v - 57) < 1).length;
  assert.ok(pulledUp <= 8, `${pulledUp} readings pulled to the original octave`);
});

test('without a melody, an octave change that lasts is believed after about 150 ms', () => {
  const sm = new MedianSmoother(5, { framesPer10ms: 2, fastAccept: 3 });
  const seq = [...Array(10).fill(45), ...Array(100).fill(57)];
  const out = feed(sm, seq);
  const firstRight = out.findIndex((v, k) => k > 10 && Math.abs(v - 57) < 0.6);
  assert.ok(firstRight > 10 && firstRight <= 10 + 34, `after ${(firstRight - 10) * 5} ms`);
});

console.log(`${passed} passed${process.exitCode ? ', some FAILED' : ''}`);
