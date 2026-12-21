// How quickly live pitch tracking reacts: synthetic voice through the real tracker + smoother.
// Run: node tests/latency.mjs
import { pathToFileURL } from 'node:url';
import { PitchTracker, MedianSmoother } from '../web/js/audio/yin.js';

const SR = 48000, BLOCK = 128;
const hz = (m) => 440 * 2 ** ((m - 69) / 12);
const toMidi = (f) => 69 + 12 * Math.log2(f / 440);

function voice(segments, dur) {
  // segments: [{t, midi|null}] -> harmonic-rich tone, null = silence
  const n = Math.round(dur * SR), x = new Float32Array(n);
  let ph = 0;
  for (let i = 0; i < n; i++) {
    const t = i / SR;
    let m = null;
    for (const s of segments) if (t >= s.t) m = s.midi;
    if (m == null) { ph = 0; continue; }
    ph += 2 * Math.PI * hz(m) / SR;
    x[i] = 0.25 * (Math.sin(ph) + 0.6 * Math.sin(2 * ph) + 0.4 * Math.sin(3 * ph) + 0.25 * Math.sin(4 * ph) + 0.15 * Math.sin(5 * ph));
  }
  return x;
}

function run(x, opts, smootherArgs) {
  const tr = new PitchTracker(SR, opts);
  const sm = new MedianSmoother(...smootherArgs);
  const out = [];
  for (let b = 0; b + BLOCK <= x.length; b += BLOCK) {
    const blk = x.subarray(b, b + BLOCK);
    tr.push(blk, BLOCK, b / SR, (fr) => {
      const raw = fr.f0 > 0 && fr.conf >= 0.5 ? toMidi(fr.f0) : NaN;
      out.push({ emit: (b + BLOCK) / SR, midi: sm.push(raw, fr.conf) });
    });
  }
  return out;
}

function reaction(out, tStep, target) {
  const f = out.find((o) => o.emit >= tStep && Math.abs(o.midi - target) < 0.5);
  return f ? (f.emit - tStep) * 1000 : NaN;
}

export function measure(opts, smootherArgs) {
  const change = run(voice([{ t: 0, midi: 57 }, { t: 1.0, midi: 64 }], 2), opts, smootherArgs);
  const onset = run(voice([{ t: 0, midi: null }, { t: 1.0, midi: 60 }], 2), opts, smootherArgs);
  const fps = change.length / 2;
  return { fps, noteChangeMs: reaction(change, 1.0, 64), onsetMs: reaction(onset, 1.0, 60) };
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  const cfgs = process.argv[2] ? JSON.parse(process.argv[2]) : [{ name: 'current', opts: {}, sm: [5] }];
  for (const c of cfgs) {
    const r = measure(c.opts, c.sm);
    console.log(`${c.name.padEnd(28)} ${r.fps.toFixed(0)} readings/s  note change ${r.noteChangeMs.toFixed(0)} ms  new note from silence ${r.onsetMs.toFixed(0)} ms`);
  }
}
