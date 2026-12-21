// Headphone-bleed gate in the live pitch tracker (web/js/audio/yin.js): the app feeds the tracker what
// it plays, and readings that are only the music leaking into the mic are dropped.
// node tests/bleedgate.test.mjs

import assert from 'node:assert/strict';
import * as Y from '../web/js/audio/yin.js';
import { voice } from './synth_voice.mjs';

let passed = 0;
const test = (label, fn) => {
  try { fn(); passed++; console.log(`  ok  ${label}`); } catch (e) { console.error(`  FAIL ${label}\n       ${e.message}`); process.exitCode = 1; }
};
const SR = 48000, DUR = 12;
// The music: a pitched "lead" (the guide vocal) over a bass line, at playback level.
const melody = [55, 59, 62, 57, 60, 64, 59, 62, 55, 60, 57, 62].map((m, i) => ({ s: i * 1.0, e: i * 1.0 + 0.9, midi: m }));
const bass = [43, 47, 45, 41, 43, 47].map((m, i) => ({ s: i * 2.0, e: i * 2.0 + 1.9, midi: m }));
const lead = voice({ notes: melody, dur: DUR, level: 0.25, seed: 3 });
const low = voice({ notes: bass, dur: DUR, level: 0.3, tiltDb: -18, seed: 4 });
const played = new Float32Array(lead.length);
for (let i = 0; i < played.length; i++) played[i] = lead[i] + low[i];
// Closed-back leak: resonant low-pass at 450 Hz plus a faint broadband path, `latMs` late, at about -48 dBFS.
function leak(x, latMs = 40, gain = 0.02) {
  const w0 = 2 * Math.PI * 450 / SR, al = Math.sin(w0) / 1.8, c = Math.cos(w0), a0 = 1 + al;
  const b0 = (1 - c) / 2 / a0, b1 = (1 - c) / a0, a1 = -2 * c / a0, a2 = (1 - al) / a0;
  const y = new Float32Array(x.length), L = Math.round(latMs / 1000 * SR);
  let x1 = 0, x2 = 0, y1 = 0, y2 = 0;
  for (let i = 0; i < x.length; i++) {
    const v = b0 * x[i] + b1 * x1 + b0 * x2 - a1 * y1 - a2 * y2;
    x2 = x1; x1 = x[i]; y2 = y1; y1 = v;
    if (i + L < x.length) y[i + L] = gain * (v + 0.04 * x[i]);
  }
  return y;
}
const add = (...xs) => { const y = new Float32Array(xs[0].length); for (const x of xs) for (let i = 0; i < y.length; i++) y[i] += x[i]; return y; };
// Readings gated like engine.js; `ref` = what the app played (or null), `lat` = the engine's latency.
function run(mic, ref, lat = 0.04, opts = {}) {
  const tr = new Y.PitchTracker(SR, { refLatency: lat, ...opts }), out = [];
  for (let b = 0; b + 128 <= mic.length; b += 128) {
    tr.push(mic.subarray(b, b + 128), 128, b / SR, (fr) => out.push({ t: fr.t, midi: fr.f0 > 0 && fr.conf >= 0.5 ? 69 + 12 * Math.log2(fr.f0 / 440) : NaN }), ref ? ref.subarray(b, b + 128) : undefined);
  }
  return out;
}
let seed = 9;
const silence = new Float32Array(played.length).map(() => { seed = (seed * 1664525 + 1013904223) >>> 0; return (seed / 2 ** 32 - 0.5) * 0.0028; });  // room noise, ~-62 dBFS
const voicedShare = (rd, from = 2) => { const r = rd.filter((x) => x.t >= from); return r.filter((x) => x.midi === x.midi).length / r.length; };
// You, singing your own line (with rests, so the leak can be learned) over the leak.
const mine = [50, 53, 57, 52, 55, 50, 53, 57].map((m, i) => ({ s: 1.2 + i * 1.3, e: 1.2 + i * 1.3 + 0.9, midi: m }));
const me = voice({ notes: mine, dur: DUR, level: 0.08, seed: 5 });
function inNotes(rd, notes) {
  let tot = 0, v = 0, ok = 0;
  for (const r of rd) {
    const nt = notes.find((n) => r.t >= n.s + 0.08 && r.t <= n.e - 0.06);
    if (!nt) continue;
    tot++;
    if (r.midi === r.midi) { v++; if (Math.abs(r.midi - nt.midi) <= 0.5) ok++; }
  }
  return { voiced: v / tot, within: ok / tot };
}

test('silent singer: leaking music is read as singing without the gate, not with it', () => {
  const mic = add(silence, leak(played));
  const off = voicedShare(run(mic, null)), on = voicedShare(run(mic, played));
  assert.ok(off > 0.2, `setup: leak alone should fool the bare tracker (${(off * 100).toFixed(1)}%)`);
  assert.ok(on < 0.02, `gate on: ${(on * 100).toFixed(1)}% of readings voiced (was ${(off * 100).toFixed(1)}%)`);
});

test('latency misjudged by 8 ms: the leak is still dropped', () => {
  const mic = add(silence, leak(played, 48));
  const on = voicedShare(run(mic, played, 0.04));
  assert.ok(on < 0.04, `${(on * 100).toFixed(1)}% voiced`);
});

test('singing over the leak: your notes are kept', () => {
  const mic = add(me, leak(played));
  const off = inNotes(run(mic, null), mine), on = inNotes(run(mic, played), mine);
  assert.ok(on.voiced >= off.voiced - 0.02, `voiced ${(on.voiced * 100).toFixed(1)}% vs ${(off.voiced * 100).toFixed(1)}% without the gate`);
  assert.ok(on.within >= off.within - 0.02, `within 50 c ${(on.within * 100).toFixed(1)}% vs ${(off.within * 100).toFixed(1)}%`);
});

test('singing along with the guide vocal (same pitches, louder than the leak): kept', () => {
  const along = voice({ notes: melody.map((n) => ({ ...n, s: n.s + 0.05 })), dur: DUR, level: 0.08, seed: 6 });
  const mic = add(along, leak(played));
  const notes = melody.map((n) => ({ ...n, s: n.s + 0.05 })).filter((n) => n.s > 2);
  const off = inNotes(run(mic, null), notes), on = inNotes(run(mic, played), notes);
  assert.ok(on.voiced >= off.voiced - 0.02, `voiced ${(on.voiced * 100).toFixed(1)}% vs ${(off.voiced * 100).toFixed(1)}%`);
});

test('what was learned survives a long pause: the leak is dropped as soon as the music restarts', () => {
  const tr = new Y.PitchTracker(SR, { refLatency: 0.04 });
  const feed = (mic, ref) => { const out = []; for (let b = 0; b + 128 <= mic.length; b += 128) tr.push(mic.subarray(b, b + 128), 128, b / SR, (fr) => out.push(fr.f0 > 0 && fr.conf >= 0.5), ref ? ref.subarray(b, b + 128) : undefined); return out; };
  const mic = add(silence, leak(played));
  feed(mic, played);                                                        // learn while playing
  for (let k = 0; k < 5; k++) feed(silence, new Float32Array(silence.length));  // 60 s paused
  const back = feed(mic.subarray(0, SR * 3), played.subarray(0, SR * 3));   // first 3 s after resuming
  const share = back.slice(20).filter(Boolean).length / (back.length - 20);
  assert.ok(share < 0.03, `${(share * 100).toFixed(1)}% voiced right after resuming`);
});

test('nothing playing (silent reference) or no reference: identical readings', () => {
  const zeros = new Float32Array(me.length);
  const a = run(me, null), b = run(me, zeros);
  assert.equal(a.length, b.length);
  for (let i = 0; i < a.length; i++) assert.ok(a[i].midi === b[i].midi || (a[i].midi !== a[i].midi && b[i].midi !== b[i].midi), `reading ${i} differs`);
});

console.log(`${passed} passed`);
