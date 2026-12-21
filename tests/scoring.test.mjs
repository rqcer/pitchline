// Regression tests for the live pitch tracker + scoring engine.
//
//   python scripts/make_test_song.py .devdata/testsong   (once, creates the simulated singers)
//   node tests/scoring.test.mjs [.devdata/testsong]
//
// Each simulated take has a known flaw; the scorer must notice it (and only it).

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { buildSongModel, isAdlib } from '../web/js/analysis.js';
import { melodyProfile, suggestKey } from '../web/js/music.js';
import { UNSURE_WEIGHT, scoreTake, storedNoteAccuracy } from '../web/js/scoring.js';
import { trackTake } from './offline_score.mjs';

const dir = process.argv[2] || '.devdata/testsong';
if (!fs.existsSync(path.join(dir, 'test_truth.json'))) {
  console.error(`Missing ${dir}. Run: python scripts/make_test_song.py ${dir}`);
  process.exit(2);
}
const truth = JSON.parse(fs.readFileSync(path.join(dir, 'test_truth.json')));
const cents = truth.f0.map((v) => (v == null ? 0 : Math.round(v * 100)));
const analysis = {
  hop: 0.01, duration: cents.length * 0.01,
  ref: { cents, conf: cents.map((c) => (c ? 90 : 0)), rms: cents.map(() => -20) },
  notes: truth.notes.map((nt) => ({ s: nt.start, e: nt.end - 0.04, p: nt.midi, n: nt.midi })),
  lines: truth.lines.map((l, i) => ({ t: l.t, end: (truth.lines[i + 1]?.t ?? l.t + 4.8) - 0.2, text: l.text })),
  tuning_cents: 0, range: { low: 60, high: 72 }, key: { tonic: 9, mode: 'minor' }, beats: [],
};
const song = buildSongModel(analysis, 0);
const run = (name, opts = {}) => scoreTake(song, trackTake(path.join(dir, `${name}.wav`), song), { octaveFlexible: true, ...opts });
const titles = (r) => r.insights.map((i) => i.title.toLowerCase()).join(' | ');
let passed = 0;
const test = (label, fn) => {
  try { fn(); passed++; console.log(`  ok  ${label}`); } catch (e) { console.error(`  FAIL ${label}\n       ${e.message}`); process.exitCode = 1; }
};

const perfect = run('take_perfect');
test('perfect take scores very high', () => {
  assert.ok(perfect.overall >= 90, `overall ${perfect.overall}`);
  assert.ok(perfect.scores.pitch >= 97, `pitch ${perfect.scores.pitch}`);
  assert.ok(perfect.scores.timing >= 95, `timing ${perfect.scores.timing}`);
  assert.ok(Math.abs(perfect.stats.bias) < 6, `bias ${perfect.stats.bias}`);
});
test('perfect take gets no "fix this" tips about pitch or timing', () => {
  assert.ok(!/flat|sharp|late|early|scoop/.test(titles(perfect)), titles(perfect));
});

const flat = run('take_flat_high');
test('flat-on-high-notes take: lower pitch score, flat bias', () => {
  assert.ok(flat.scores.pitch < perfect.scores.pitch - 8, `pitch ${flat.scores.pitch}`);
  assert.ok(flat.stats.bias < -10, `bias ${flat.stats.bias}`);
});
test('flat-on-high-notes take: high register flagged', () => {
  const weak = [...flat.registers].sort((a, b) => a.inTune - b.inTune)[0];
  assert.equal(weak.name, 'high');
  assert.ok(/high notes/.test(titles(flat)), titles(flat));
});
test('flat-on-high-notes take: being flat is not called scooping', () => {
  assert.ok(!/scoop/.test(titles(flat)), titles(flat));
});

const late = run('take_late');
test('late take: ~150 ms late entrances detected', () => {
  assert.ok(late.stats.timingBias > 0.12 && late.stats.timingBias < 0.18, `timingBias ${late.stats.timingBias}`);
  assert.ok(/late/.test(titles(late)), titles(late));
});
test('late take: pitch is still judged correctly after alignment', () => {
  assert.ok(late.scores.pitch >= 95, `pitch ${late.scores.pitch}`);
});

const octave = run('take_octave_down');
test('octave-down take: octave detected, not penalised', () => {
  assert.equal(octave.octave, -1);
  assert.ok(octave.scores.pitch >= 95, `pitch ${octave.scores.pitch}`);
});
test('octave-down take: notes are named in the octave you sang', () => {
  const sung = octave.byNote.reduce((s, r) => s + r.midi * r.frames, 0) / octave.byNote.reduce((s, r) => s + r.frames, 0);
  const ref = perfect.byNote.reduce((s, r) => s + r.midi * r.frames, 0) / perfect.byNote.reduce((s, r) => s + r.frames, 0);
  assert.ok(Math.abs(sung - (ref - 12)) < 1, `octave-down notes centre on ${sung.toFixed(1)}, original ${ref.toFixed(1)}`);
  const high = octave.registers.find((g) => g.name === 'high');
  const perfHigh = perfect.registers.find((g) => g.name === 'high');
  assert.ok(high && perfHigh && high.to !== perfHigh.to, `high register ${high?.from}-${high?.to} vs ${perfHigh?.from}-${perfHigh?.to}`);
});
test('octave-down take: an older take gets the same note names back', () => {
  const tk = trackTake(path.join(dir, 'take_octave_down.wav'), song);
  const again = storedNoteAccuracy(song, tk, { lag: octave.lag, flexible: true, range: octave.range });
  assert.deepEqual(again.byNote.map((r) => r.name), octave.byNote.map((r) => r.name));
});
test('a stray reading an octave off does not rename a note', () => {
  const tk = trackTake(path.join(dir, 'take_perfect.wav'), song);
  for (const nt of song.notes) { // every 4th frame of each note read an octave high
    for (let i = Math.round(nt.s / 0.01) + 8; i < Math.round(nt.e / 0.01); i += 4) if (tk.midi[i] === tk.midi[i]) tk.midi[i] += 12;
  }
  const r = scoreTake(song, tk, { octaveFlexible: true });
  assert.deepEqual(r.byNote.map((x) => x.name), perfect.byNote.map((x) => x.name));
});
test('octave-down take: strict mode penalises it', () => {
  const strict = run('take_octave_down', { octaveFlexible: false });
  assert.ok(strict.scores.pitch == null || strict.scores.pitch < 20, `strict pitch ${strict.scores.pitch}`);
});

const sloppy = run('take_sloppy');
test('sloppy take: lower pitch, missing vibrato noticed', () => {
  assert.ok(sloppy.scores.pitch < perfect.scores.pitch - 8, `pitch ${sloppy.scores.pitch}`);
  assert.ok(sloppy.vibrato.userShare < 0.2, `vibrato share ${sloppy.vibrato.userShare}`);
  assert.ok(/vibrato/.test(titles(sloppy)), titles(sloppy));
});

// Entrances: only real starts from silence say anything about timing.
const synth = (fn) => {
  const take = { midi: new Float32Array(song.n).fill(NaN), rms: null, sung: new Uint8Array(song.n).fill(1) };
  for (let i = 0; i < song.n; i++) take.midi[i] = fn(i);
  return take;
};
// Phrases that restart on the note the last one ended on, after a 150 ms breath in the original.
const breathNotes = [];
for (let k = 0, t = 0.5; k < 6; k++) {
  for (const [n, d] of [[64, 0.5], [62, 0.5], [64, 0.6]]) { breathNotes.push({ s: t, e: t + d, p: n, n }); t += d; }
  t += 0.15;
}
const bn = Math.round((breathNotes.at(-1).e + 1) / 0.01);
const bCents = new Array(bn).fill(0);
for (const nt of breathNotes) for (let i = Math.round(nt.s / 0.01); i < Math.round(nt.e / 0.01); i++) bCents[i] = nt.n * 100;
const breathSong = buildSongModel({ hop: 0.01, duration: bn * 0.01, ref: { cents: bCents, conf: bCents.map((c) => (c ? 90 : 0)), rms: bCents.map(() => -20) },
  notes: breathNotes, lines: [], phrases: [], tuning_cents: 0, range: { low: 60, high: 66 }, key: { tonic: 4, mode: 'minor' }, beats: [] }, 0);
let held = NaN;
const legatoTake = { midi: new Float32Array(bn).fill(NaN), rms: null, sung: new Uint8Array(bn).fill(1) };
for (let i = 0; i < bn; i++) { const t = breathSong.target[i]; if (t === t) held = t; legatoTake.midi[i] = held; }
const legato = scoreTake(breathSong, legatoTake, { octaveFlexible: true });
test('singing smoothly through the original’s breaths is not "coming in early"', () => {
  assert.ok(!/early|late/.test(titles(legato)), titles(legato));
  assert.ok(Math.abs(legato.stats.timingBias) < 0.05, `timingBias ${legato.stats.timingBias}`);
  assert.ok(legato.scores.pitch >= 95, `pitch ${legato.scores.pitch}`);
});
const early = scoreTake(song, synth((i) => { const t = song.target[i + 20]; return t === t ? t : NaN; }), { octaveFlexible: true });
test('starting 200 ms early from silence is still caught', () => {
  assert.ok(early.stats.timingBias < -0.15 && early.stats.timingBias > -0.25, `timingBias ${early.stats.timingBias}`);
  assert.ok(/early/.test(titles(early)), titles(early));
  assert.ok(early.stats.onsetsTimed >= 2, `timed ${early.stats.onsetsTimed}`);
});

test('ranking: perfect > late/octave > flat/sloppy', () => {
  assert.ok(perfect.overall > flat.overall && perfect.overall > sloppy.overall);
});

test('loop-section scoring works on a sub-range', () => {
  const r = scoreTake(song, trackTake(path.join(dir, 'take_perfect.wav'), song), { range: [12, 17] });
  assert.ok(r.overall >= 85, `section overall ${r.overall}`);
  assert.ok(r.lines.every((l) => l.t >= 11.5 && l.t < 17), 'only lines inside the section');
});

// ---- Ad-libs: a line that is just "(Yeah)" isn't melody you're asked to sing.
test('ad-lib lines are recognised', () => {
  for (const t of ['(Yeah)', 'Yeah', 'Uh, hey', '[Chorus]', '(I want you, I want you)']) assert.ok(isAdlib(t), t);
  for (const t of ['Yeah, yeah, yeah', 'I love you (yeah)', 'Ooh', 'La la la', 'Hey Jude', '']) assert.ok(!isAdlib(t), t);
});
test('ad-lib line: not scored, and skipping it costs nothing', () => {
  const k = 2; // turn the third line into an ad-lib
  const withAdlib = buildSongModel({ ...analysis, lines: analysis.lines.map((l, i) => (i === k ? { ...l, text: '(Yeah)' } : l)) }, 0);
  const ln = withAdlib.lines[k];
  assert.ok(ln.adlib, 'line flagged');
  const tk = trackTake(path.join(dir, 'take_perfect.wav'), withAdlib);
  const end = Math.min(ln.end, ln.t + 2.1);
  for (let i = Math.round(ln.t / 0.01); i < Math.round(end / 0.01); i++) tk.midi[i] = NaN; // stay silent through it
  const r = scoreTake(withAdlib, tk, { octaveFlexible: true });
  assert.ok(!r.lines.some((l) => l.i === k), 'ad-lib line left out of line results');
  assert.ok(!r.insights.some((it) => /Yeah/.test(it.title)), 'not the hardest line');
  assert.ok(r.scores.coverage >= perfect.scores.coverage - 1, `coverage ${r.scores.coverage} vs ${perfect.scores.coverage}`);
  const plain = scoreTake(song, (() => { const t2 = trackTake(path.join(dir, 'take_perfect.wav'), song); for (let i = Math.round(ln.t / 0.01); i < Math.round(end / 0.01); i++) t2.midi[i] = NaN; return t2; })(), { octaveFlexible: true });
  assert.ok(plain.scores.coverage < r.scores.coverage, `same silence on a real line costs coverage (${plain.scores.coverage} vs ${r.scores.coverage})`);
});

// ---- Key suggestion: judged on where the melody sits, for a voice of Bb2-B4.
const voice = { low: 46, high: 71 };
const melodyOf = (pitches) => melodyProfile(pitches.map((p, i) => ({ s: i, e: i + 0.9, p })));
const highVoice = melodyOf([57, 59, 60, 62, 62, 62, 64, 64, 65, 66, 67, 69, 62, 60, 64, 65]); // A3-A4, mostly D4-F4
const lowVoice = melodyOf([54, 56, 57, 59, 59, 59, 61, 59, 57, 56, 59, 61, 54, 59, 57, 59]); // F#3-C#4
test('key: a melody that only touches your range at the top is not "fine as is"', () => {
  const g = suggestKey(highVoice, voice);
  assert.ok(!(g.shift === 0 && g.octave === 0), `suggested ${g.shift}/${g.octave}`);
  assert.equal(g.octave, -1);
  assert.ok(g.shift >= 2 && g.shift <= 5, `shift ${g.shift}`);
  assert.ok(g.p10 >= 47 && g.p90 <= 64, `sits ${g.p10}-${g.p90}`);
});
test('key: a melody already in your steady range stays as written', () => {
  const g = suggestKey(lowVoice, voice);
  assert.equal(g.shift, 0);
  assert.equal(g.octave, 0);
});
test('key: with strict octave scoring it only moves the key', () => {
  const g = suggestKey(highVoice, voice, { allowOctave: false });
  assert.equal(g.octave, 0);
  assert.ok(g.shift < 0, `shift ${g.shift}`);
});
test('key: the octave you sang last time wins a close call', () => {
  const close = melodyOf([57, 59, 60, 62, 62, 64, 64, 65, 62, 60, 59, 64, 65, 62, 60, 64]); // A3-F4: either way works
  const free = suggestKey(close, voice);
  const lower = suggestKey(close, voice, { preferOctave: -1 });
  assert.equal(free.octave, 0);
  assert.equal(lower.octave, -1);
  assert.ok(lower.outZone <= 0.05, `outside steady range ${lower.outZone}`);
});
test('key: but not when that octave clearly fits worse', () => {
  const g = suggestKey(lowVoice, voice, { preferOctave: -1 }); // F#3-C#4 is already right for you
  assert.equal(g.octave, 0);
  assert.equal(g.shift, 0);
});

// Notes marked unsure (u: 1) count half in pitch, coverage and the in-tune share (review4).
{
  const notes = [], uc = [];
  for (let k = 0, t = 0.5; k < 8; k++, t += 0.7) notes.push({ s: t, e: t + 0.6, p: 64 + (k % 3), n: 64 + (k % 3), ...(k === 5 || k === 6 ? { u: 1 } : {}) });
  const un = Math.round((notes.at(-1).e + 1) / 0.01);
  for (let i = 0; i < un; i++) uc[i] = 0;
  for (const nt of notes) for (let i = Math.round(nt.s / 0.01); i < Math.round(nt.e / 0.01); i++) uc[i] = nt.n * 100;
  const mk = (ns) => buildSongModel({ hop: 0.01, duration: un * 0.01, ref: { cents: uc, conf: uc.map((c) => (c ? 90 : 0)), rms: uc.map(() => -20) },
    notes: ns, lines: [], phrases: [], tuning_cents: 0, range: { low: 60, high: 70 }, key: { tonic: 4, mode: 'minor' }, beats: [] }, 0);
  const marked = mk(notes), plain = mk(notes.map(({ u, ...nt }) => nt));
  // In tune on the sure notes, 3 semitones off on the unsure ones; the unsure notes are left unsung in `gap`.
  const sing = (sm, skipUnsure) => {
    const tk = { midi: new Float32Array(sm.n).fill(NaN), rms: null, sung: new Uint8Array(sm.n).fill(1) };
    for (let i = 0; i < sm.n; i++) { const t = sm.target[i]; if (t !== t) continue; const u = sm.notes[sm.noteIdx[i]].unsure;
      if (!(u && skipUnsure)) tk.midi[i] = u ? t + 3 : t; }
    return tk;
  };
  const opt = { octaveFlexible: true, latencyCalibrated: true };
  const a = scoreTake(marked, sing(marked, false), opt), b = scoreTake(plain, sing(marked, false), opt);
  test('unsure notes count half: a wrong note there costs half as much', () => {
    assert.equal(UNSURE_WEIGHT, 0.5);
    // 6 sure notes in tune, 2 unsure ones off: in tune 6/7 of the weight (vs 6/8 when they count fully)
    assert.ok(Math.abs(a.stats.inTune - 100 * 6 / 7) < 2, `inTune ${a.stats.inTune}`);
    assert.ok(Math.abs(b.stats.inTune - 100 * 6 / 8) < 2, `inTune ${b.stats.inTune}`);
    assert.ok(a.scores.pitch > b.scores.pitch, `pitch ${a.scores.pitch} vs ${b.scores.pitch}`);
  });
  const c = scoreTake(marked, sing(marked, true), opt), d = scoreTake(plain, sing(marked, true), opt);
  test('unsure notes count half in coverage too', () => {
    assert.ok(Math.abs(c.scores.coverage - 100 * 6 / 7) < 2, `coverage ${c.scores.coverage}`);
    assert.ok(Math.abs(d.scores.coverage - 100 * 6 / 8) < 2, `coverage ${d.scores.coverage}`);
  });
}

console.log(`${passed} passed${process.exitCode ? ', some FAILED' : ''}`);
