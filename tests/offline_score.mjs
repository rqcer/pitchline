// Offline end-to-end check of the live pitch tracker + scoring engine using simulated takes.
// usage: node tests/offline_score.mjs <analysis.json> <testsong_dir> [--truth]
import fs from 'node:fs';
import path from 'node:path';
import { PitchTracker, liveSmoother } from '../web/js/audio/yin.js';
import { buildSongModel } from '../web/js/analysis.js';
import { scoreTake } from '../web/js/scoring.js';
import { hzToMidi } from '../web/js/music.js';

function readWav(file) {
  const b = fs.readFileSync(file);
  let off = 12, fmt = null, data = null;
  while (off < b.length) {
    const id = b.toString('ascii', off, off + 4), size = b.readUInt32LE(off + 4);
    if (id === 'fmt ') fmt = { ch: b.readUInt16LE(off + 10), sr: b.readUInt32LE(off + 12), bits: b.readUInt16LE(off + 22) };
    if (id === 'data') data = b.subarray(off + 8, off + 8 + size);
    off += 8 + size + (size % 2);
  }
  const n = data.length / 2 / fmt.ch;
  const out = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    let s = 0;
    for (let c = 0; c < fmt.ch; c++) s += data.readInt16LE((i * fmt.ch + c) * 2);
    out[i] = s / fmt.ch / 32768;
  }
  return { sr: fmt.sr, x: out };
}

// Tracks a take the way the practice screen does, including the melody hint that settles octave
// doubts (pass { hint: false } for the plain tuner behaviour).
export function trackTake(wavPath, song, latency = 0, { hint = true } = {}) {
  const { sr, x } = readWav(wavPath);
  const tr = new PitchTracker(sr);
  const med = liveSmoother();
  const midi = new Float32Array(song.n).fill(NaN);
  const rms = new Float32Array(song.n).fill(-90);
  const sung = new Uint8Array(song.n).fill(1);
  for (let b = 0; b + 128 <= x.length; b += 128) {
    tr.push(x.subarray(b, b + 128), 128, b / sr, (fr) => {
      const idx = Math.round((fr.t - latency) / song.hop);
      if (idx < 0 || idx >= song.n) return;
      const tg = song.target[idx];
      const h = !hint ? NaN : tg === tg ? tg : song.refMidi[idx];
      const m = fr.f0 > 0 && fr.conf > 0.5 ? med.push(hzToMidi(fr.f0), fr.conf, h) : med.push(NaN);
      midi[idx] = m;
      rms[idx] = fr.db;
    });
  }
  return { midi, rms, sung };
}

function truthAnalysis(dir, base) {
  const t = JSON.parse(fs.readFileSync(path.join(dir, 'test_truth.json')));
  const cents = t.f0.map((v) => (v == null ? 0 : Math.round(v * 100)));
  const notes = t.notes.map((nt) => ({ s: nt.start, e: nt.end - 0.04, p: nt.midi, n: nt.midi }));
  return { ...base, ref: { cents, conf: cents.map((c) => (c ? 90 : 0)), rms: base.ref.rms.slice(0, cents.length) },
    notes, tuning_cents: 0, range: { low: 60, high: 72 } };
}

import { pathToFileURL } from 'node:url';
if (import.meta.url === pathToFileURL(process.argv[1]).href) main();

function main() {
const [anaPath, dir, flag] = process.argv.slice(2);
let analysis = JSON.parse(fs.readFileSync(anaPath));
if (flag === '--truth') analysis = truthAnalysis(dir, analysis);
const song = buildSongModel(analysis, 0);
for (const name of ['take_perfect', 'take_flat_high', 'take_late', 'take_octave_down', 'take_sloppy']) {
  const take = trackTake(path.join(dir, `${name}.wav`), song);
  const r = scoreTake(song, take, { octaveFlexible: true });
  const s = r.scores;
  console.log(`${name.padEnd(17)} overall=${String(r.overall).padStart(3)}  pitch=${s.pitch} timing=${s.timing} stab=${s.stability} cov=${s.coverage} expr=${s.expression} | inTune=${r.stats.inTune.toFixed(0)}% bias=${r.stats.bias.toFixed(0)}c lag=${r.stats.lagMs.toFixed(0)}ms tbias=${(r.stats.timingBias*1000).toFixed(0)}ms oct=${r.octave} land=${r.stats.landTime == null ? '-' : (r.stats.landTime*1000).toFixed(0)}ms vib=${r.vibrato.userShare?.toFixed(2)}/${r.vibrato.refShare?.toFixed(2)}`);
  console.log('    ' + r.insights.map((i) => i.title).join(' | '));
}
}
