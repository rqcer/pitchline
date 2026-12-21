// Tiny synthetic singer for node tests: harmonics with a glottal tilt and two vowel formants,
// optional weak fundamental, vibrato and breath noise at a chosen harmonics-to-noise ratio.
// voice({ notes: [{s, e, midi}], dur, h1Db, h2Db, hnrDb, vibCents, seed }) -> Float32Array at 48 kHz
export function voice({ notes, dur, sr = 48000, h1Db = 0, h2Db = 0, hnrDb = 30, vibCents = 0, vibHz = 5.5, tiltDb = -12, level = 0.1, seed = 1 }) {
  const n = Math.round(dur * sr), x = new Float32Array(n), noise = new Float32Array(n);
  let s = seed >>> 0;
  const rnd = () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 2 ** 32; };
  const gauss = () => Math.sqrt(-2 * Math.log(rnd() + 1e-12)) * Math.cos(2 * Math.PI * rnd());
  const formant = (f) => { let g = 1; for (const [F, B] of [[600, 90], [1200, 110], [2500, 160]]) g *= F * F / Math.sqrt((F * F - f * f) ** 2 + (B * f) ** 2); return g; };
  let phase = 0, lp = 0;
  for (const nt of notes) {
    const i0 = Math.round(nt.s * sr), i1 = Math.min(n, Math.round(nt.e * sr));
    const f0 = 440 * 2 ** ((nt.midi - 69) / 12);
    const K = Math.floor(8000 / f0), amps = [];
    for (let k = 1; k <= K; k++) amps.push(10 ** ((tiltDb * Math.log2(k) + (k === 1 ? h1Db : k === 2 ? h2Db : 0)) / 20) * formant(k * f0));
    for (let i = i0; i < i1; i++) {
      const t = (i - i0) / sr;
      const f = f0 * 2 ** (vibCents * Math.sin(2 * Math.PI * vibHz * t) / 1200);
      phase += 2 * Math.PI * f / sr;
      const env = Math.min(1, t / 0.03, (nt.e - nt.s - t) / 0.05);
      let v = 0;
      for (let k = 1; k <= K; k++) v += amps[k - 1] * Math.sin(k * phase);
      x[i] = v * env;
      lp += 0.3 * (gauss() - lp);  // breath noise: soft low-passed noise, pulsed with the glottal cycle
      noise[i] = lp * env * (1 + 0.6 * Math.cos(phase));
    }
  }
  let pv = 0, pn = 0;
  for (let i = 0; i < n; i++) { pv += x[i] * x[i]; pn += noise[i] * noise[i]; }
  const gn = pn > 0 ? Math.sqrt(pv / pn / 10 ** (hnrDb / 10)) : 0;
  let peak = 0;
  for (let i = 0; i < n; i++) { x[i] += gn * noise[i]; peak = Math.max(peak, Math.abs(x[i])); }
  for (let i = 0; i < n; i++) x[i] = x[i] / peak * level + 0.0008 * gauss();  // room noise ~-62 dBFS
  return x;
}

// Raw tracker readings for a signal: [{t, midi (NaN = unvoiced)}], gated like engine.js.
export function readings(Y, x, sr = 48000) {
  const tr = new Y.PitchTracker(sr), out = [];
  for (let b = 0; b + 128 <= x.length; b += 128) {
    tr.push(x.subarray(b, b + 128), 128, b / sr, (fr) => out.push({ t: fr.t, midi: fr.f0 > 0 && fr.conf >= 0.5 ? 69 + 12 * Math.log2(fr.f0 / 440) : NaN }));
  }
  return out;
}
