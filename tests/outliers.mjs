// Find frames where the live tracker disagrees with the truth by > 5 semitones (octave blips etc).
import fs from 'node:fs';
import { PitchTracker, liveSmoother } from '../web/js/audio/yin.js';
import { hzToMidi } from '../web/js/music.js';
const dir = process.argv[2], name = process.argv[3] || 'take_flat_high';
const truth = JSON.parse(fs.readFileSync(`${dir}/test_truth.json`));
const b = fs.readFileSync(`${dir}/${name}.wav`);
const data = b.subarray(44); const sr = 44100; const n = data.length / 2;
const x = new Float32Array(n); for (let i = 0; i < n; i++) x[i] = data.readInt16LE(i * 2) / 32768;
const tr = new PitchTracker(sr); const med = liveSmoother();
// Like the practice screen, the melody note at each moment is the hint that settles octave doubts
// (add --no-hint as a 4th argument for the plain tuner behaviour).
const useHint = process.argv[4] !== '--no-hint';
const melodyAt = (t) => { const nt = truth.notes.find((m) => t >= m.start && t < m.end); return nt ? nt.midi : NaN; };
const out = [];
for (let s = 0; s + 128 <= n; s += 128) tr.push(x.subarray(s, s + 128), 128, s / sr, (fr) => {
  const raw = fr.f0 > 0 && fr.conf > 0.5 ? hzToMidi(fr.f0) : NaN;
  out.push({ t: fr.t, raw, sm: med.push(raw, fr.conf, useHint ? melodyAt(fr.t) : NaN), db: fr.db, conf: fr.conf });
});
let bad = 0, voiced = 0, unvoicedTruthVoicedUser = 0;
const shift = name === 'take_octave_down' ? -12 : 0;
const lagS = name === 'take_late' ? 0.15 : 0;
for (const f of out) {
  const i = Math.round((f.t - lagS) / 0.01); const tv = truth.f0[i];
  if (f.sm !== f.sm) continue;
  voiced++;
  if (tv == null) { unvoicedTruthVoicedUser++; if (unvoicedTruthVoicedUser < 6) console.log('voiced where truth silent', f.t.toFixed(2), f.sm.toFixed(2), f.db.toFixed(1), f.conf.toFixed(2)); continue; }
  if (Math.abs(f.sm - (tv + shift)) > 5) { bad++; if (bad < 12) console.log('outlier', f.t.toFixed(2), 'user', f.sm.toFixed(2), 'truth', tv, 'db', f.db.toFixed(1), 'conf', f.conf.toFixed(2)); }
}
console.log({ frames: out.length, voiced, outliers: bad, voicedWhereTruthSilent: unvoicedTruthVoicedUser });
