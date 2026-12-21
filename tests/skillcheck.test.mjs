// The skill check (web/js/skillcheck.js): the test it builds, how each trial is measured from a pitch trace,
// the summary numbers, the placement against published norms, what to work on and the trend.
// node tests/skillcheck.test.mjs

import assert from 'node:assert/strict';
import { drillVoice, SAFE_TOP } from '../web/js/coach.js';
import {
  BANDS, NORMS, SAME, SIM_NOTES, buildCheck, checkRecord, holdLine, metricLine, overallText, place, placements,
  scoreTrial, simSegments, summarize, trend, trialText, voiceHarmonics, workOn,
} from '../web/js/skillcheck.js';

let passed = 0;
const test = (label, fn) => {
  try { fn(); passed++; console.log(`  ok  ${label}`); } catch (e) { console.error(`  FAIL ${label}\n       ${e.stack}`); process.exitCode = 1; }
};
const near = (a, b, tol, what = '') => assert.ok(Math.abs(a - b) <= tol, `${what} ${a} not within ${tol} of ${b}`);

// This singer's voice, as the Coach sees it (range 46–71, easy zone 47–64).
const PROFILE = { voice: { low: 46, high: 71, zone: { lo: 47, hi: 64 } }, registers: [{ name: 'high', lo: 63 }] };
const VOICE = drillVoice(PROFILE, {});
const PLAN = buildCheck(VOICE);

// A pitch trace for a rep from singing segments {t, d, from, to} (MIDI): a frame every 5 ms, NaN in between.
function trace(rep, segs, { octave = 0, hop = 0.005, jitter = 0 } = {}) {
  const frames = [];
  let k = 0;
  for (let t = 0; t < rep.dur; t += hop, k++) {
    const s = segs.find((q) => t >= q.t && t < q.t + q.d);
    const wob = jitter ? jitter * Math.sin(k * 1.7) : 0;
    frames.push(s ? { t, midi: s.from + (s.to - s.from) * ((t - s.t) / s.d) + 12 * octave + wob / 100, db: -20 } : { t, midi: NaN, db: -80 });
  }
  return frames;
}
const runAll = (plan, opts = {}, segFor = (rep) => simSegments(rep, VOICE)) =>
  plan.tasks.flatMap((task) => task.reps.map((rep) => scoreTrial(rep, trace(rep, segFor(rep), opts))));

test('the check is the same every time and fits the voice', () => {
  assert.deepEqual(buildCheck(VOICE), PLAN);
  assert.deepEqual(PLAN.tasks.map((t) => [t.key, t.reps.length]), [['notes', 10], ['intervals', 12], ['melody', 6], ['hold', 2], ['range', 2]]);
  for (const t of PLAN.tasks) for (const rep of t.reps) for (const n of rep.notes) {
    assert.ok(n.midi > VOICE.low && n.midi < SAFE_TOP + 1 && n.midi <= VOICE.top, `${t.key} note ${n.midi}`);
    if (n.guide) assert.equal(n.voice, true, 'targets use the voice-like timbre');
  }
  // Single notes: five targets an octave apart around the middle of the easy range, each twice, never back to back.
  const targets = PLAN.tasks[0].reps.map((r) => r.notes.find((n) => !n.guide).midi);
  assert.equal(new Set(targets).size, 5);
  assert.equal(Math.max(...targets) - Math.min(...targets), 12);
  for (let i = 1; i < targets.length; i++) assert.notEqual(targets[i], targets[i - 1]);
  for (const m of new Set(targets)) assert.equal(targets.filter((x) => x === m).length, 2);
  // Jumps: a 2nd to an octave, each size up and down.
  const ivs = PLAN.tasks[1].reps.map((r) => { const s = r.notes.filter((n) => !n.guide); return s[1].midi - s[0].midi; });
  assert.deepEqual([...new Set(ivs.map(Math.abs))].sort((a, b) => a - b), [2, 3, 5, 7, 9, 12]);
  for (const s of [2, 3, 5, 7, 9, 12]) assert.ok(ivs.includes(s) && ivs.includes(-s), `size ${s}`);
  // Melodies are 4–6 notes; the guide always plays before your turn.
  for (const rep of PLAN.tasks[2].reps) {
    const n = rep.notes.filter((x) => !x.guide).length;
    assert.ok(n >= 4 && n <= 6);
  }
  for (const t of PLAN.tasks) for (const rep of t.reps) {
    const g = rep.notes.filter((n) => n.guide), s = rep.notes.filter((n) => !n.guide);
    assert.ok(Math.max(...g.map((n) => n.t + n.d)) <= Math.min(...s.map((n) => n.t)) + 1e-9, `${t.key} guide first`);
  }
  // About five minutes of singing plus pauses.
  assert.ok(PLAN.dur > 240 && PLAN.dur < 390, `dur ${PLAN.dur}`);
});

test('a narrow voice still gets a full check inside its range', () => {
  const v = drillVoice({ voice: { low: 55, high: 67 } }, {});
  const plan = buildCheck(v);
  for (const t of plan.tasks) for (const rep of t.reps) for (const n of rep.notes) assert.ok(n.midi >= v.low && n.midi <= v.high, `${t.key} ${n.midi}`);
  const oct = plan.tasks[1].reps.map((r) => r.notes.filter((n) => !n.guide)).find((s) => s[1].midi - s[0].midi === 12);
  assert.deepEqual(oct.map((n) => n.midi), [v.low, v.high], 'an octave wider than the easy range uses the whole range');
});

test('the target timbre is a voice-like vowel, not a pure tone', () => {
  const a = voiceHarmonics(130);
  assert.ok(a.length > 20, 'many harmonics');
  const peak = a.indexOf(1) + 1;
  assert.ok(peak * 130 > 500 && peak * 130 < 1300, `strongest harmonic near the first formants (${peak * 130} Hz)`);
  assert.ok(a[0] < 1 && a[0] > 0.2, 'fundamental present but not dominant');
  assert.ok(a[a.length - 1] < 0.1, 'top falls away');
});

test('single notes: accuracy, tendency, precision and matched share from the trace', () => {
  const res = runAll(PLAN);
  const notes = res.filter((r) => r.task === 'notes');
  notes.forEach((r, i) => near(r.errs[0], SIM_NOTES[i], 1, `note ${i}`));
  const m = summarize(PLAN, res);
  near(m.note_err, 25.5, 1, 'mae');
  near(m.note_bias, 2.9, 1, 'bias');
  near(m.note_in50, 90, 0.01, 'in50');
  near(m.note_precision, 19.1, 1, 'precision'); // the spread of the two tries at each note, averaged
  assert.equal(trialText(notes[1]), '30¢ flat');
  assert.equal(trialText(notes[0]), '12¢ sharp');
});

test('octave-flexible: singing everything an octave down measures the same', () => {
  const a = summarize(PLAN, runAll(PLAN)), b = summarize(PLAN, runAll(PLAN, { octave: -1 }));
  for (const k of ['note_err', 'note_bias', 'note_precision', 'iv_err', 'iv_slope', 'mel_err', 'mel_contour', 'hold_change']) near(b[k], a[k], 1, k);
  near(b.range_low, a.range_low - 12, 0.1, 'range is absolute');
});

test('jumps: size error, squeeze (slope), direction and up against down', () => {
  const res = runAll(PLAN), iv = res.filter((r) => r.task === 'intervals');
  for (const r of iv) near(r.moves[0].err, -0.15 * r.moves[0].T, 2, `T ${r.moves[0].T}`);
  const m = summarize(PLAN, res);
  near(m.iv_slope, 0.85, 0.01, 'slope');
  near(m.iv_err, 95, 2, 'mean size error');
  assert.equal(m.iv_dir, 0);
  near(m.iv_up, m.iv_down, 2, 'both directions squeezed alike');
  assert.ok(m.iv_down < -60);
  assert.match(trialText(iv[0]), /^Up a 4th · 75¢ too small$/);
  // An octave sung as a unison is a missed octave, not a perfect note.
  const oct = PLAN.tasks[1].reps.find((r) => { const s = r.notes.filter((n) => !n.guide); return s[1].midi - s[0].midi === 12; });
  const s = oct.notes.filter((n) => !n.guide);
  const r = scoreTrial(oct, trace(oct, [{ t: s[0].t + 0.08, d: s[0].d - 0.1, from: s[0].midi, to: s[0].midi }, { t: s[1].t + 0.08, d: s[1].d - 0.1, from: s[0].midi, to: s[0].midi }]));
  near(r.errs[1], 0, 1, 'the note itself folds');
  near(r.moves[0].err, -1200, 1, 'but the jump is missing');
  // Going the wrong way is a direction error.
  const wrong = scoreTrial(oct, trace(oct, [{ t: s[0].t + 0.08, d: s[0].d - 0.1, from: s[0].midi, to: s[0].midi }, { t: s[1].t + 0.08, d: s[1].d - 0.1, from: s[0].midi - 3, to: s[0].midi - 3 }]));
  assert.equal(wrong.moves[0].dirOk, false);
  assert.match(trialText(wrong), /wrong way/);
});

test('new melodies: note accuracy and wrong turns (contour errors)', () => {
  const res = runAll(PLAN), mel = res.filter((r) => r.task === 'melody');
  assert.deepEqual(mel.map((r) => r.moves.filter((x) => !x.dirOk).length), [0, 0, 2, 0, 0, 0]);
  const m = summarize(PLAN, res);
  const moves = PLAN.tasks[2].reps.reduce((s, r) => s + r.notes.filter((n) => !n.guide).length - 1, 0);
  near(m.mel_contour, (100 * 2) / moves, 0.1, 'contour %');
  assert.equal(trialText(mel[2]), '4/5 in tune · 2 wrong turns'); // the wrong turn is also a wrong note
  assert.match(trialText(mel[0]), /shape ✓$/);
});

test('held note: drift, change and wobble; range edges from the holds', () => {
  const res = runAll(PLAN), m = summarize(PLAN, res);
  assert.ok(m.hold_change < -20 && m.hold_change > -32, `change ${m.hold_change}`);
  assert.ok(m.hold_drift < -5 && m.hold_drift > -9, `drift ${m.hold_drift} c/s`);
  assert.ok(m.hold_wobble < 12, 'a smooth sink is not a wobble');
  assert.match(trialText(res.find((r) => r.task === 'hold')), /sank \d+¢/);
  near(m.range_low, VOICE.low + 1, 0.05, 'low edge');
  near(m.range_high, VOICE.high - 3, 0.05, 'high edge');
  near(m.range_span, VOICE.high - 3 - VOICE.low - 1, 0.1, 'span');
  // A wobbly hold is caught.
  const hold = PLAN.tasks[3].reps[0], n = hold.notes.find((x) => !x.guide);
  const r = scoreTrial(hold, trace(hold, [{ t: n.t + 0.08, d: n.d - 0.1, from: n.midi, to: n.midi }], { jitter: 50 }));
  assert.ok(r.wobble > 25 && !r.ok && /wobbly/.test(trialText(r)), `wobble ${r.wobble}`);
});

test('silence and missed notes: nothing is invented', () => {
  const silent = runAll(PLAN, {}, () => []);
  assert.ok(silent.every((r) => !r.ok));
  const m = summarize(PLAN, silent);
  assert.ok(Object.values(m).every((v) => v == null));
  assert.equal(placements(m).overall, null);
  assert.match(overallText(null), /Not enough/);
  assert.equal(trialText(silent[0]), 'Didn’t hear you');
  // Missing half the single notes: that part doesn't count, the rest still does.
  const half = runAll(PLAN, {}, (rep) => (rep.task === 'notes' && rep.i % 2 ? [] : simSegments(rep, VOICE)));
  const mh = summarize(PLAN, half);
  assert.equal(mh.note_err, null);
  assert.equal(mh.matched, null);
  assert.ok(mh.iv_err != null && mh.mel_err != null);
});

test('placement against the norms', () => {
  assert.deepEqual([90, 80, 68, 58, 50].map((v) => place('matched', v)), ['top', 'above', 'typical', 'typical', 'below']);
  assert.deepEqual([25, 40, 66, 90, 120].map((v) => place('note_err', v)), ['top', 'above', 'typical', 'below', 'poor']);
  assert.deepEqual([40, 64, 90, 130].map((v) => place('note_precision', v)), ['above', 'typical', 'below', 'poor']);
  assert.deepEqual([25, 45, 80, 110].map((v) => place('iv_err', v)), ['top', 'above', 'typical', 'poor']);
  assert.deepEqual([1.0, 0.88, 0.78, 0.7, 1.3].map((v) => place('iv_slope', v)), ['above', 'typical', 'below', 'poor', 'poor']);
  assert.deepEqual([12, 18, 25].map((v) => place('range_span', v)), ['below', 'typical', 'above']);
  assert.equal(place('matched', null), null);
  for (const k of Object.keys(NORMS)) assert.ok(NORMS[k].refs.length && NORMS[k].typical != null, k);
  const p = placements({ matched: 74, note_err: 40, note_precision: 19, iv_err: 95, mel_err: 60, note_bias: -120 });
  assert.equal(p.overall, 'above');
  assert.equal(p.inaccurate, true);
  assert.equal(p.imprecise, false);
  assert.ok(BANDS.every((b) => overallText(b).length > 20));
});

test('the simulated singer reads as expected end to end', () => {
  const m = summarize(PLAN, runAll(PLAN));
  near(m.matched, (20 * 90 + 24 * m.mel_in50) / 44, 0.1, 'SSAP mix');
  const p = placements(m);
  assert.equal(p.note_err, 'top');
  assert.equal(p.iv_slope, 'typical');
  assert.match(metricLine('note_err', m), /26¢ off on average/);
  assert.match(metricLine('iv_slope', m), /85% of their real size/);
  assert.match(holdLine(m), /sank \d+¢/);
  const w = workOn(m);
  assert.ok(w.length >= 1 && w.length <= 3);
  assert.equal(w[0].drill, 'jumps', JSON.stringify(w));
  assert.ok(w.some((x) => x.drill === 'held'), 'the sinking note is on the list');
});

test('what to work on follows the numbers', () => {
  assert.deepEqual(workOn({}), []);
  const flatTop = workOn({ note_hi_bias: -45, note_hi_err: 50, note_lo_err: 15, note_precision: 30, iv_slope: 0.97, iv_down: -5, iv_up: 0 });
  assert.equal(flatTop[0].drill, 'edge');
  assert.match(flatTop[0].detail, /45¢ flat/);
  const loose = workOn({ note_precision: 110, iv_slope: 0.96 });
  assert.equal(loose[0].drill, 'onsets');
  const downs = workOn({ iv_slope: 0.8, iv_down: -60, iv_up: -10 });
  assert.match(downs[0].detail, /jumps down landed 60¢ short/);
  assert.match(downs[0].detail, /Jumps down are the weaker side/);
});

test('the saved record and the trend', () => {
  const res = runAll(PLAN), m = summarize(PLAN, res);
  const rec = checkRecord(PLAN, res, m, 1797600000, 301.4);
  assert.equal(rec.complete, true);
  assert.equal(rec.duration, 301);
  assert.equal(rec.trials.length, 32);
  assert.ok(JSON.stringify(rec).length < 64 * 1024, 'small enough to store');
  assert.deepEqual(rec.voice, PLAN.voice);
  assert.ok(Object.values(rec.metrics).every((v) => v === null || Number.isFinite(v)));
  const part = checkRecord(PLAN, res.filter((r) => r.task === 'notes'), m, 0, 10);
  assert.equal(part.complete, false);
  const t = trend([
    { id: 'b', created: 200, metrics: { matched: 74, note_err: 40, iv_err: 90, range_span: 20 } },
    { id: 'a', created: 100, metrics: { matched: 60, note_err: 44, iv_err: 120, range_span: 19 } },
  ]);
  assert.deepEqual(t.points.map((p) => p.id), ['a', 'b']);
  const v = Object.fromEntries(t.changes.map((c) => [c.key, c.verdict]));
  assert.deepEqual(v, { matched: 'better', note_err: 'same', iv_err: 'better', range_span: 'same' });
  assert.ok(SAME.matched > 0);
  assert.equal(trend([]).changes.length, 0);
});

console.log(`skillcheck: ${passed} passed`);
