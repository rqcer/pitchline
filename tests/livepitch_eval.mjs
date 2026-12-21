// Offline check of the live pitch line on the user's real takes.
//
// Runs the exact live code path over each take's saved mic recording: yin.js's PitchTracker at the
// app's 48 kHz AudioContext rate in 128-sample render quanta (the worklet), the engine's reading gate
// and live smoother with the melody hint and vocal range (engine.js), and the practice screen's writes
// to the 10 ms song grid (practice.js onPitch). The line is then compared with
//   * user_live: what the app's live tracker really produced while the user sang. The simulation is
//     faithful when the two agree closely (it has no bleed reference, the app had one);
//   * user_refined: the CREPE-full re-measure (voice.py), the best ground truth for the user's voice.
// Needs a data folder whose takes kept their recording (<take_id>.flac), and ffmpeg. Skips otherwise.
//
//   node tests/livepitch_eval.mjs [--data DIR] [--yin PATH/yin.js] [--base PATH/yin.js]
//                                 [--take ID,ID] [--json OUT.json] [--quiet]
// --data defaults to $PITCHLINE_EVAL_DATA, then ../data6 next to the repo. --base adds a second tracker
// (e.g. an older yin.js) to compare against; --yin defaults to this tree's web/js/audio/yin.js.

import { spawnSync } from 'node:child_process';
import { existsSync, readFileSync, readdirSync, writeFileSync, mkdirSync, statSync } from 'node:fs';
import { join, resolve, dirname } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { Worker, isMainThread, parentPort, workerData } from 'node:worker_threads';
import os from 'node:os';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
export const CTX_SR = 48000;  // the app's AudioContext rate (the Mac's audio devices run at 48 kHz)
const BLOCK = 128;            // AudioWorklet render quantum

// ---- simulation of the live path -----------------------------------------------------------------
const hzToMidi = (hz) => 69 + 12 * Math.log2(hz / 440);

export function songModel(buildSongModel, analysis, shift = 0) {
  const song = buildSongModel(analysis, shift);
  // engine.hintAt, as practice.js sets it: the melody note at that moment, else the reference pitch.
  song.hintAt = (t) => {
    const i = Math.round(t / song.hop);
    if (i < 0 || i >= song.n) return NaN;
    const tg = song.target[i];
    return tg === tg ? tg : song.refMidi[i];
  };
  return song;
}

// The live line (MIDI per song frame, NaN = unvoiced) a take's recording would have produced.
// `pcm`: the recording at CTX_SR; its first sample sits `audio.offset` s into the played buffer,
// which runs at `speed` x song time (voice.py analyze uses the same convention). The recording and
// the live frames were both placed with the latency already removed, so no latency is applied here.
// `pad`: samples of silence put before the recording (its timeline unchanged). The app's readings fall
// at an arbitrary phase against the 10 ms grid; the harness averages two phases half a reading apart.
export function simulate(yin, pcm, take, song, settings, pad = 0) {
  const audio = take.audio || {};
  const speed = audio.speed || take.speed || 1, offset = (audio.offset || 0) - pad / CTX_SR;
  if (pad > 0) { const p = new Float32Array(pcm.length + pad); p.set(pcm, pad); pcm = p; }
  const tracker = new yin.PitchTracker(CTX_SR, {});
  // The app's tracker runs from the moment the mic opens, so its memory of the room's quietest level
  // is warm when a take starts: prime it on the recording's first seconds, then start over.
  const warm = Math.min(pcm.length, 6 * CTX_SR);
  for (let s = 0; s < warm; s += BLOCK) {
    const b = pcm.subarray(s, Math.min(warm, s + BLOCK));
    tracker.push(b, b.length, -10 + s / CTX_SR, () => {});
  }
  const sm = yin.liveSmoother();
  sm.reset();
  sm.setRange(settings.vocal_range || null);
  const reading = yin.liveReading || ((fr) => (fr.f0 > 0 && fr.conf >= 0.5 ? hzToMidi(fr.f0) : NaN));
  const n = song.n, midi = new Float32Array(n).fill(NaN), sung = new Uint8Array(n);
  let lastIdx = -1;
  const onFrame = (fr) => {
    if (fr.type && fr.type !== 'pitch') return;
    // engine.js _onWorklet: the hint at the reading's own time; the smoothed reading placed shiftMs earlier.
    const m = sm.push(reading(fr), fr.conf, song.hintAt(fr.t * speed));
    const idx = Math.round(((fr.t - ((yin.LIVE && yin.LIVE.shiftMs) || 0) / 1000) * speed) / song.hop);
    if (idx < 0 || idx >= n) return;
    // practice.js onPitch: fill a short gap of skipped frames, then write this one (the last write wins).
    if (lastIdx >= 0 && idx > lastIdx + 1 && idx - lastIdx <= 4) for (let i = lastIdx + 1; i < idx; i++) { midi[i] = m; sung[i] = 1; }
    midi[idx] = m;
    sung[idx] = 1;
    lastIdx = idx;
  };
  const t0 = performance.now();
  for (let s = 0; s < pcm.length; s += BLOCK) {
    const b = pcm.subarray(s, Math.min(pcm.length, s + BLOCK));
    tracker.push(b, b.length, offset + s / CTX_SR, onFrame);
  }
  if (tracker.flush) tracker.flush(onFrame);
  return { midi, sung, ms: performance.now() - t0 };
}

// ---- metrics ---------------------------------------------------------------------------------------
const LAGS = 12;

// Counts for one take (summed over takes for the pooled figures). E, G: MIDI per frame (NaN =
// unvoiced) for the estimate and the ground truth; rms: the ground truth's frame level (dB);
// [lo, hi): frames the recording covers; gate: the take's voice gate (voice.py's rule).
export function counts(E, G, rms, lo, hi, gate) {
  const c = { frames: hi - lo, gtV: 0, both: 0, hit50: 0, hit25: 0, gross: 0, oct: 0, far: 0, fa: 0, quiet: 0, faQuiet: 0,
    errs: [], jit: 0, jitN: 0, onsets: [], steps: [], lagNum: new Float64Array(2 * LAGS + 1), lagDen: new Float64Array(2 * LAGS + 1) };
  const v = (x) => x === x;
  for (let i = lo; i < hi; i++) {
    const g = G[i], e = E[i];
    if (v(g)) {
      c.gtV++;
      if (v(e)) {
        c.both++;
        const err = (e - g) * 100, a = Math.abs(err);
        if (a < 50) c.hit50++;
        if (a < 25) c.hit25++;
        if (a > 100) c.gross++;
        const k = Math.round(err / 1200);
        if (k !== 0 && Math.abs(err - 1200 * k) < 50) c.oct++;
        c.errs.push(a);
      }
    } else {
      // Frames next to singing are ambiguous (where a note really starts and ends): judge false
      // alarms only 30 ms or more from any voiced ground-truth frame, and separately in the quiet.
      let near = false;
      for (let j = Math.max(lo, i - 3); j <= Math.min(hi - 1, i + 3) && !near; j++) near = v(G[j]);
      if (!near) { c.far++; if (v(e)) c.fa++; }
      if (rms[i] < gate) { c.quiet++; if (v(e)) c.faQuiet++; }
    }
  }
  // Jitter: the estimate's frame-to-frame movement where the voice holds a steady note.
  for (let i = lo + 5; i < hi - 5; i++) {
    let mn = Infinity, mx = -Infinity, ok = true;
    for (let j = i - 5; j <= i + 5 && ok; j++) { const g = G[j]; if (!v(g)) ok = false; else { mn = Math.min(mn, g); mx = Math.max(mx, g); } }
    if (!ok || mx - mn > 0.3) continue;
    if (!v(E[i]) || !v(E[i - 1])) continue;
    const d = Math.abs(E[i] - E[i - 1]) * 100;
    if (d > 100) continue;  // a slip, counted as a gross error instead
    c.jit += d;
    c.jitN++;
  }
  // Latency 1: the lag (frames) at which the estimate matches the ground truth best (voice.py align_lag).
  for (let L = -LAGS; L <= LAGS; L++) {
    let num = 0, den = 0;
    for (let i = Math.max(lo, lo - L); i < Math.min(hi, hi - L); i++) {
      const g = G[i], e = E[i + L], vg = v(g), ve = v(e);
      if (vg || ve) den++;
      if (vg !== ve) num++;
      else if (vg) { let d = Math.abs(e - g); d = Math.abs(d - 12 * Math.round(d / 12)); num += Math.min(d, 1); }
    }
    c.lagNum[L + LAGS] = num;
    c.lagDen[L + LAGS] = den;
  }
  const close = (e, g) => { if (!v(e)) return false; const d = Math.abs(e - g); return Math.abs(d - 12 * Math.round(d / 12)) < 0.5; };
  // Latency 2: from a sung onset (after 150 ms of silence, held 200 ms) to the line showing it (any octave).
  for (let i = lo + 15; i < hi - 30; i++) {
    if (!v(G[i])) continue;
    let ok = true;
    for (let j = i - 15; j < i && ok; j++) if (v(G[j])) ok = false;
    for (let j = i; j < i + 20 && ok; j++) if (!v(G[j])) ok = false;
    if (!ok) continue;
    let k = 0;
    while (k < 30 && !close(E[i + k], G[i + k])) k++;
    c.onsets.push(k);
  }
  // Latency 3: from a note change (steady 80 ms, a step of a semitone or more, steady again) to the
  // line reaching the new note.
  const med = (a) => { const s = a.slice().sort((x, y) => x - y); return s[s.length >> 1]; };
  for (let i = lo + 8; i < hi - 38; i++) {
    let ok = true;
    for (let j = i - 8; j < i + 8 && ok; j++) if (!v(G[j])) ok = false;
    if (!ok) continue;
    const before = Array.from(G.subarray(i - 8, i)), after = Array.from(G.subarray(i + 2, i + 8));
    const m1 = med(before), m2 = med(after);
    if (Math.abs(m2 - m1) < 1 || Math.abs(G[i - 1] - m1) > 0.5 || Math.abs(G[i] - m1) < 0.5) continue;
    if (Math.max(...before) - Math.min(...before) > 0.5 || Math.max(...after) - Math.min(...after) > 0.5) continue;
    let k = 0;
    const toNew = (e) => { const d1 = Math.abs(e - m1), d2 = Math.abs(e - m2); const f = (d) => Math.abs(d - 12 * Math.round(d / 12)); return f(d2) < f(d1); };
    while (k < 30 && !(close(E[i + k], G[i + k]) && toNew(E[i + k]))) k++;
    c.steps.push(k);
    i += 8;
  }
  return c;
}

export function merge(a, b) {
  if (!a) return { ...b, errs: b.errs.slice(), onsets: b.onsets.slice(), steps: b.steps.slice(), lagNum: b.lagNum.slice(), lagDen: b.lagDen.slice() };
  for (const k of ['frames', 'gtV', 'both', 'hit50', 'hit25', 'gross', 'oct', 'far', 'fa', 'quiet', 'faQuiet', 'jit', 'jitN']) a[k] += b[k];
  for (const k of ['errs', 'onsets', 'steps']) for (const x of b[k]) a[k].push(x);
  for (let i = 0; i < a.lagNum.length; i++) { a.lagNum[i] += b.lagNum[i]; a.lagDen[i] += b.lagDen[i]; }
  return a;
}

const pct = (a, b) => (b ? (100 * a) / b : NaN);
const quant = (arr, q) => { if (!arr.length) return NaN; const s = Float64Array.from(arr).sort(); return s[Math.min(s.length - 1, Math.floor(q * s.length))]; };

export function summary(c) {
  let best = 0;
  for (let i = 1; i < c.lagNum.length; i++) {
    const r = c.lagNum[i] / (c.lagDen[i] || 1), rb = c.lagNum[best] / (c.lagDen[best] || 1);
    if (r < rb - 1e-12 || (Math.abs(r - rb) <= 1e-12 && Math.abs(i - LAGS) < Math.abs(best - LAGS))) best = i;
  }
  // Sub-frame lag from a parabola through the costs around the best one.
  let lag = best - LAGS;
  if (best > 0 && best < c.lagNum.length - 1) {
    const f = (i) => c.lagNum[i] / (c.lagDen[i] || 1);
    const a = f(best - 1), b = f(best), d = f(best + 1), den = a - 2 * b + d;
    if (den > 0) lag += 0.5 * (a - d) / den;
  }
  return {
    rpa: pct(c.hit50, c.gtV),            // raw pitch accuracy: voiced truth frames shown within 50 c
    rpa25: pct(c.hit25, c.gtV),
    acc: pct(c.hit50, c.both),           // within 50 c where both are voiced
    gross: pct(c.gross, c.both),         // more than 100 c off, where both are voiced
    octave: pct(c.oct, c.both),          // an octave (or two) off
    recall: pct(c.both, c.gtV),          // voicing recall
    fa: pct(c.fa, c.far),                // false alarms 30 ms+ from any voiced truth frame
    faQuiet: pct(c.faQuiet, c.quiet),    // false alarms below the take's voice gate
    mae: quant(c.errs, 0.5),             // median absolute error, cents
    jitter: c.jitN ? c.jit / c.jitN : NaN,  // mean |frame-to-frame change| on steady notes, cents
    lag,                                 // frames the line trails the truth by (best match)
    onset50: quant(c.onsets, 0.5), onset80: quant(c.onsets, 0.8), onsetN: c.onsets.length,
    step50: quant(c.steps, 0.5), step80: quant(c.steps, 0.8), stepN: c.steps.length,
  };
}

// How closely the simulated line follows what the app really produced (user_live).
export function fidelity(S, U, lo, hi) {
  let n = 0, agreeV = 0, both = 0, w10 = 0, w50 = 0;
  for (let i = lo; i < hi; i++) {
    const s = S[i], u = U[i], vs = s === s, vu = u === u;
    n++;
    if (vs === vu) agreeV++;
    if (vs && vu) {
      both++;
      const d = Math.abs(s - u) * 100;
      if (d < 10) w10++;
      if (d < 50) w50++;
    }
  }
  return { voicing: pct(agreeV, n), within10: pct(w10, both), within50: pct(w50, both), both };
}

// ---- data ------------------------------------------------------------------------------------------
export function findFfmpeg() {
  for (const p of [process.env.FFMPEG, '/opt/homebrew/bin/ffmpeg', '/usr/local/bin/ffmpeg']) if (p && existsSync(p)) return p;
  const r = spawnSync('ffmpeg', ['-version']);
  return r.status === 0 ? 'ffmpeg' : null;
}

export function findData(arg) {
  for (const d of [arg, process.env.PITCHLINE_EVAL_DATA, join(ROOT, '..', 'data6')]) if (d && existsSync(join(d, 'takes'))) return d;
  return null;
}

export function listTakes(data, only) {
  const out = [];
  const td = join(data, 'takes');
  for (const sid of readdirSync(td).sort()) {
    let files;
    try { files = readdirSync(join(td, sid)); } catch { continue; }
    for (const f of files.sort()) {
      if (!f.endsWith('.flac')) continue;
      const id = f.slice(0, -5);
      if (only && !only.includes(id)) continue;
      const json = join(td, sid, id + '.json');
      if (!existsSync(json) || !existsSync(join(data, 'songs', sid, 'analysis.json'))) continue;
      out.push({ sid, id, flac: join(td, sid, f), json });
    }
  }
  return out;
}

export function decode(ffmpeg, flac) {
  const cache = process.env.PITCHLINE_EVAL_CACHE;
  let key = null;
  if (cache) {
    mkdirSync(cache, { recursive: true });
    const st = statSync(flac);
    key = join(cache, `${flac.split('/').pop()}.${st.size}.${CTX_SR}.f32`);
    if (existsSync(key)) { const b = readFileSync(key); return new Float32Array(b.buffer, b.byteOffset, b.byteLength >> 2); }
  }
  const r = spawnSync(ffmpeg, ['-v', 'error', '-i', flac, '-ac', '1', '-af', `aresample=${CTX_SR}:filter_size=64`, '-f', 'f32le', '-'],
    { maxBuffer: 2 ** 31 });
  if (r.status !== 0) throw new Error(`ffmpeg failed on ${flac}: ${String(r.stderr).slice(0, 200)}`);
  const buf = new Uint8Array(r.stdout.byteLength);
  buf.set(r.stdout);
  if (key) writeFileSync(key, buf);
  return new Float32Array(buf.buffer);
}

const cents2midi = (arr, start, n) => {
  const m = new Float32Array(n).fill(NaN);
  arr.forEach((c, k) => { const i = start + k; if (c > 0 && i >= 0 && i < n) m[i] = c / 100; });
  return m;
};

// Everything for one take: the simulated line for each tracker, and the counts against the truth.
export async function evalTake(t, yinPaths, ffmpeg) {
  const take = JSON.parse(readFileSync(t.json, 'utf8'));
  const analysis = JSON.parse(readFileSync(join(dirname(dirname(dirname(t.json))), 'songs', t.sid, 'analysis.json'), 'utf8'));
  const settingsPath = join(dirname(dirname(dirname(t.json))), 'settings.json');
  const settings = existsSync(settingsPath) ? JSON.parse(readFileSync(settingsPath, 'utf8')) : {};
  const { buildSongModel } = await import(pathToFileURL(join(ROOT, 'web/js/analysis.js')).href);
  const song = songModel(buildSongModel, analysis, take.shift || 0);
  const ref = take.user_refined, live = take.user_live || take.user;
  if (!ref || !live || !take.audio) return null;
  const n = song.n;
  const G = cents2midi(ref.cents, ref.start, n);
  const rms = new Float32Array(n).fill(-90);
  ref.rms.forEach((r, k) => { if (ref.start + k < n) rms[ref.start + k] = r; });
  const U = cents2midi(live.cents, live.start, n);
  // Frames the recording covers (song timeline).
  const speed = take.audio.speed || take.speed || 1, off = take.audio.offset || 0;
  const lo = Math.max(0, Math.ceil((off * speed) / song.hop) + 3);
  const hi = Math.min(n, Math.floor(((off + take.audio.duration) * speed) / song.hop) - 3);
  // voice.py's voice gate for this take: well above the room and within 35 dB of the loudest singing.
  const lv = Array.from(rms.subarray(lo, hi)).filter((x) => x > -90).sort((a, b) => a - b);
  const peak = lv.length ? lv[Math.floor(0.97 * (lv.length - 1))] : -20, floor = lv.length ? lv[Math.floor(0.1 * (lv.length - 1))] : -90;
  const gate = Math.max(peak - 35, floor + 8, -65);
  const pcm = decode(ffmpeg, t.flac);
  const res = { sid: t.sid, id: t.id, seconds: pcm.length / CTX_SR, lo, hi, app: counts(U, G, rms, lo, hi, gate), sims: [] };
  let h = 0;
  for (const ch of t.id) h = (h * 31 + ch.charCodeAt(0)) % 997;
  const half = Math.round((CTX_SR * 0.0025));  // half a reading (5 ms hop)
  for (const p of yinPaths) {
    const yin = await import(pathToFileURL(p).href);
    let cnt = null, fid = null, ms = 0, sim;
    for (const pad of [h % half, (h % half) + half]) {
      sim = simulate(yin, pcm, take, song, settings, pad);
      cnt = merge(cnt, counts(sim.midi, G, rms, lo, hi, gate));
      const fd = fidelity(sim.midi, U, lo, hi);
      fid = fid ? { voicing: (fid.voicing + fd.voicing) / 2, within10: (fid.within10 + fd.within10) / 2, within50: (fid.within50 + fd.within50) / 2, both: (fid.both + fd.both) / 2 } : fd;
      ms += sim.ms / 2;
    }
    res.sims.push({ path: p, counts: cnt, fid, ms });
    if (process.env.PITCHLINE_EVAL_DUMP) {
      mkdirSync(process.env.PITCHLINE_EVAL_DUMP, { recursive: true });
      const tag = p.replace(/[^a-z0-9]+/gi, '_').slice(-60);
      writeFileSync(join(process.env.PITCHLINE_EVAL_DUMP, `${t.id}.${tag}.f32`), Buffer.from(sim.midi.buffer));
    }
  }
  if (process.env.PITCHLINE_EVAL_DUMP) {
    writeFileSync(join(process.env.PITCHLINE_EVAL_DUMP, `${t.id}.truth.f32`), Buffer.from(G.buffer));
    writeFileSync(join(process.env.PITCHLINE_EVAL_DUMP, `${t.id}.app.f32`), Buffer.from(U.buffer));
    writeFileSync(join(process.env.PITCHLINE_EVAL_DUMP, `${t.id}.rms.f32`), Buffer.from(rms.buffer));
    writeFileSync(join(process.env.PITCHLINE_EVAL_DUMP, `${t.id}.meta.json`), JSON.stringify({ lo, hi, gate, n, sid: t.sid }));
  }
  return res;
}

// ---- report ----------------------------------------------------------------------------------------
const f1 = (x) => (Number.isFinite(x) ? x.toFixed(1) : '-');
const f2 = (x) => (Number.isFinite(x) ? x.toFixed(2) : '-');
export const COLS = [
  ['RPA', (s) => f1(s.rpa)], ['RPA25', (s) => f1(s.rpa25)], ['acc50', (s) => f1(s.acc)], ['gross', (s) => f2(s.gross)],
  ['octave', (s) => f2(s.octave)], ['recall', (s) => f1(s.recall)], ['FA', (s) => f2(s.fa)], ['FAquiet', (s) => f2(s.faQuiet)],
  ['MAE', (s) => f1(s.mae)], ['jitter', (s) => f2(s.jitter)], ['lag', (s) => f2(s.lag)],
  ['onset50/80', (s) => `${s.onset50}/${s.onset80}`], ['step50/80', (s) => `${s.step50}/${s.step80}`],
];

function row(label, s) {
  return `| ${label} | ${COLS.map(([, f]) => f(s)).join(' | ')} |`;
}

async function main() {
  const args = process.argv.slice(2);
  const opt = (k) => { const i = args.indexOf(k); return i >= 0 ? args[i + 1] : undefined; };
  const data = findData(opt('--data'));
  const ffmpeg = findFfmpeg();
  if (!data || !ffmpeg) {
    console.log(`livepitch_eval: skipped (${!data ? 'no data folder with takes; set PITCHLINE_EVAL_DATA or --data' : 'ffmpeg not found'})`);
    return;
  }
  const yinPaths = [];
  if (opt('--base')) yinPaths.push(resolve(opt('--base')));
  yinPaths.push(resolve(opt('--yin') || join(ROOT, 'web/js/audio/yin.js')));
  const takes = listTakes(data, opt('--take') ? opt('--take').split(',') : null);
  if (!takes.length) { console.log('livepitch_eval: skipped (no takes with a saved recording)'); return; }
  const quiet = args.includes('--quiet');
  const workers = Math.max(1, Math.min(takes.length, os.cpus().length - 2, Number(process.env.PITCHLINE_EVAL_JOBS) || 12));
  const results = new Array(takes.length);
  let next = 0;
  await Promise.all(Array.from({ length: workers }, () => new Promise((done, fail) => {
    const w = new Worker(new URL(import.meta.url), { workerData: { yinPaths, ffmpeg } });
    const give = () => { if (next >= takes.length) { w.terminate(); done(); return; } const k = next++; w.postMessage({ k, t: takes[k] }); };
    w.on('message', (m) => { if (m.error) { fail(new Error(m.error)); return; } results[m.k] = m.res; give(); });
    w.on('error', fail);
    give();
  })));
  const names = ['app (recorded live line)', ...yinPaths.map((p, i) => (yinPaths.length > 1 && i === 0 ? `base sim (${p.split('/').slice(-5, -3).join('/')})` : `sim (${p.split('/').slice(-5, -3).join('/')})`))];
  const head = `| take | ${COLS.map(([h]) => h).join(' | ')} |`;
  const sep = `|---|${COLS.map(() => '---').join('|')}|`;
  const pooled = names.map(() => null);
  const perTake = [];
  const fidPooled = yinPaths.map(() => ({ v: 0, w10: 0, w50: 0, n: 0, frames: 0 }));
  let secs = 0, cpu = yinPaths.map(() => 0);
  for (const r of results) {
    if (!r) continue;
    secs += r.seconds;
    const all = [r.app, ...r.sims.map((s) => s.counts)];
    all.forEach((c, i) => { pooled[i] = merge(pooled[i], c); });
    perTake.push({ id: r.id, sid: r.sid, summaries: all.map(summary), fid: r.sims.map((s) => s.fid) });
    r.sims.forEach((s, i) => {
      const fp = fidPooled[i], fr = r.hi - r.lo;
      fp.v += (s.fid.voicing * fr) / 100; fp.frames += fr;
      fp.w10 += (s.fid.within10 * s.fid.both) / 100; fp.w50 += (s.fid.within50 * s.fid.both) / 100; fp.n += s.fid.both;
      cpu[i] += s.ms;
    });
  }
  const sums = pooled.map(summary);
  if (!quiet) {
    names.forEach((nm, i) => {
      console.log(`\n### ${nm}\n${head}\n${sep}`);
      for (const p of perTake) console.log(row(p.id, p.summaries[i]));
      console.log(row('**all**', sums[i]));
    });
  }
  console.log(`\n### Overall (${perTake.length} takes, ${(secs / 60).toFixed(1)} min of singing)\n| line | ${COLS.map(([h]) => h).join(' | ')} |\n${sep}`);
  names.forEach((nm, i) => console.log(row(nm, sums[i])));
  console.log('\nSimulation fidelity against the app\'s recorded live line (same frames):');
  yinPaths.forEach((p, i) => {
    const fp = fidPooled[i];
    console.log(`  ${names[i + 1]}: voicing agrees ${f1(pct(fp.v, fp.frames))}%, pitch within 10 c ${f1(pct(fp.w10, fp.n))}%, within 50 c ${f1(pct(fp.w50, fp.n))}% (both voiced); tracker CPU ${(cpu[i] / secs).toFixed(1)} ms per s of audio`);
  });
  console.log('\nRPA: voiced truth frames shown within 50 c; acc50: within 50 c where both voiced; gross/octave: share of both-voiced frames');
  console.log('>100 c / an octave off; recall: voiced truth frames shown voiced; FA: voiced 30 ms+ from any voiced truth frame;');
  console.log('FAquiet: voiced below the take\'s voice gate; MAE: median |error| (c); jitter: mean |change| per 10 ms on steady notes (c);');
  console.log('lag: frames the line trails the truth by; onset/step: frames (10 ms) from a sung onset / note change to the line showing it.');
  if (opt('--json')) writeFileSync(opt('--json'), JSON.stringify({ names, overall: sums, perTake, fidelity: fidPooled }, null, 1));
}

if (!isMainThread) {
  parentPort.on('message', async ({ k, t }) => {
    try {
      const res = await evalTake(t, workerData.yinPaths, workerData.ffmpeg);
      parentPort.postMessage({ k, res });
    } catch (e) {
      parentPort.postMessage({ k, error: String(e && e.stack || e) });
    }
  });
} else if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch((e) => { console.error(e); process.exit(1); });
}
