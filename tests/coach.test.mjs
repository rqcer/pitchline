// The Coach's drills (web/js/coach.js): generation, scoring and progression.
// node tests/coach.test.mjs

import assert from 'node:assert/strict';
import {
  SAFE_TOP, adapt, buildRep, centsOff, drillForSkill, drillForWarmup, drillVoice, edgeStop, maxLevel, noteResult,
  planRoutine, progressLine, repText, scoreRep, sessionRecord, sessionStep, startLevel, whyFor,
} from '../web/js/coach.js';

let passed = 0;
const test = (label, fn) => {
  try { fn(); passed++; console.log(`  ok  ${label}`); } catch (e) { console.error(`  FAIL ${label}\n       ${e.stack}`); process.exitCode = 1; }
};

// A profile shaped like GET /api/profile, with this singer's kind of numbers.
const PROFILE = {
  voice: { low: 46, high: 71, zone: { lo: 47, hi: 64 } },
  skills: [
    { key: 'pitch', score: 42 }, { key: 'steady', label: 'Long notes', score: 59 }, { key: 'timing', score: 64 },
    { key: 'attack', label: 'Clean starts', score: 31 }, { key: 'leaps', label: 'Jumps', score: 30 },
    { key: 'edges', label: 'Range edges', score: 36 }, { key: 'expression', score: 66 },
  ],
  intervals: { classes: [
    { cls: 'step', dir: 'down', n: 2000, inTune: 58 }, { cls: 'skip', dir: 'down', n: 800, inTune: 50 },
    { cls: 'leap', dir: 'down', n: 300, inTune: 43 }, { cls: 'wide', dir: 'down', n: 20, inTune: 15 },
  ] },
  tendencies: { contexts: [{ key: 'after_down', bias: 21.2 }], drift: { median: -6 } },
  attack: { n: 1400, clean: 49.9, scoops: 17.7 },
  sustain: { n: 2600, steady: 65.5, wobble: 17, drift: -6 },
  registers: [{ name: 'high', lo: 63, hi: 71, from: 'D#4', to: 'B4', inTune: 33, bias: -19.3 }],
};
const VOICE = drillVoice(PROFILE, {});

// Pitch frames for a rep's sung notes: err(note, t since its start) in cents; NaN between notes.
function sing(rep, { err = () => 0, octave = 0, late = 0.05, db = () => -20, hop = 0.005, skip = () => false } = {}) {
  const sung = rep.notes.filter((n) => !n.guide);
  const frames = [];
  for (let t = 0; t < rep.dur; t += hop) {
    const n = sung.find((q, i) => !skip(i) && t >= q.t + late && t < q.t + late + q.d);
    frames.push(n ? { t, midi: n.midi + 12 * octave + err(n, t - n.t - late) / 100, db: db(n, t - n.t - late) } : { t, midi: NaN, db: -80 });
  }
  return frames;
}

test('voice: the range, comfortable zone, weak top and a safe top below MIDI 71', () => {
  assert.deepEqual([VOICE.low, VOICE.high, VOICE.top, VOICE.zoneLo, VOICE.zoneHi, VOICE.weakTop], [46, 71, 70, 47, 64, 63]);
  const none = drillVoice(null, { vocal_range: { low: 50, high: 66 } });
  assert.equal(none.top, 65);
  assert.ok(none.zoneLo >= 50 && none.zoneHi <= 65);
});

test('every rep of every level stays in the voice, never at MIDI 71 or above, guide before your turn', () => {
  for (const key of ['siren', 'jumps', 'onsets', 'held', 'edge']) {
    for (let level = 0; level <= maxLevel(key, VOICE); level++) {
      for (let k = 0; k < 10; k++) {
        const rep = buildRep(key, level, VOICE, k);
        const ms = rep.notes.flatMap((n) => [n.midi, n.to ?? n.midi]);
        assert.ok(Math.max(...ms) <= Math.min(SAFE_TOP, VOICE.top), `${key} L${level} k${k} top ${Math.max(...ms)}`);
        assert.ok(Math.min(...ms) >= VOICE.low, `${key} L${level} k${k} low ${Math.min(...ms)}`);
        const lastGuide = Math.max(...rep.notes.filter((n) => n.guide).map((n) => n.t + n.d));
        for (const n of rep.notes.filter((q) => !q.guide)) assert.ok(n.t >= lastGuide, `${key}: you sing after the guide`);
        assert.ok(rep.dur >= Math.max(...rep.notes.map((n) => n.t + n.d)));
      }
    }
  }
});

test('jump reps: the pattern after a silent beat, the start note walking up by semitones', () => {
  const r0 = buildRep('jumps', 4, VOICE, 0), r1 = buildRep('jumps', 4, VOICE, 1);
  const sung = r0.notes.filter((n) => !n.guide).map((n) => n.midi - r0.root);
  assert.deepEqual(sung, [12, 7, 0]); // 8-5-1
  assert.equal(r1.root, r0.root + 1);
  const g = r0.notes.filter((n) => n.guide), s = r0.notes.filter((n) => !n.guide);
  assert.ok(s[0].t - (g[2].t) > 60 / 66 * 2); // the last guide note is long, then a silent beat
});

test('edge reps climb a semitone a rep toward the weak top and stop below 71', () => {
  const tops = [...Array(12).keys()].map((k) => buildRep('edge', 0, VOICE, k).top);
  assert.equal(tops[0], VOICE.weakTop - 3);
  assert.equal(tops[1], tops[0] + 1);
  assert.equal(Math.max(...tops), 70);
  assert.equal(buildRep('edge', 0, VOICE, 9, { stopAt: 64 }).top, 64);
});

test('centsOff folds octaves: singing a note an octave down is still on it', () => {
  assert.equal(Math.round(centsOff(48.3, 60)), 30);
  assert.equal(Math.round(centsOff(59.8, 60)), -20);
});

test('noteResult: dead on, a little sharp, way flat, an octave down, nothing sung', () => {
  const rep = buildRep('held', 0, VOICE, 0);
  const n = rep.notes[1];
  const on = noteResult(sing(rep), n);
  assert.ok(on.sung && on.landed && on.bullseye && Math.abs(on.err) < 1 && on.settle === 0);
  const sharp = noteResult(sing(rep, { err: () => 35 }), n);
  assert.ok(sharp.landed && !sharp.bullseye && Math.round(sharp.err) === 35);
  assert.ok(!noteResult(sing(rep, { err: () => -70 }), n).landed);
  assert.ok(noteResult(sing(rep, { octave: -1 }), n).bullseye);
  assert.equal(noteResult(sing(rep, { skip: () => true }), n).sung, false);
});

test('noteResult: a scoop from below, how long it takes to settle, and a held note that sinks', () => {
  const rep = buildRep('held', 0, VOICE, 0), n = rep.notes[1];
  const scoop = noteResult(sing(rep, { err: (_, t) => (t < 0.2 ? -120 + 600 * t : 0) }), n);
  assert.ok(scoop.scoop && scoop.settle > 0.1 && scoop.settle < 0.2, JSON.stringify(scoop));
  const sinks = noteResult(sing(rep, { err: (_, t) => -10 * t }), n); // 40 cents lower after 4 s
  assert.ok(sinks.drift < -20 && sinks.landed, sinks.drift);
  const steady = noteResult(sing(rep, { err: (_, t) => 8 * Math.sin(t * 30) }), n);
  assert.ok(Math.abs(steady.drift) < 5);
});

test('jumps score the landing: short vs past depends on the direction', () => {
  const rep = buildRep('jumps', 1, VOICE, 0); // 5-1 down
  const last = rep.notes[rep.notes.length - 1];
  const short = scoreRep(rep, sing(rep, { err: (q) => (q === last ? 30 : 0) }));
  assert.equal(short.reach, -30);
  assert.ok(short.ok && !short.great);
  assert.match(repText('jumps', short), /30¢ short/);
  const past = scoreRep(rep, sing(rep, { err: (q) => (q === last ? -20 : 0) }));
  assert.equal(past.reach, 20);
  assert.match(repText('jumps', past), /20¢ past/);
  const missed = scoreRep(rep, sing(rep, { err: (q) => (q === last ? 80 : 0) }));
  assert.ok(!missed.ok);
  const up = buildRep('jumps', 3, VOICE, 0); // 1-5-1: the 5 is a jump up, sharp there is past it
  const s = scoreRep(up, sing(up, { err: () => 10 }));
  assert.equal(s.of, 2);
});

test('onsets: clean starts counted, scoops caught, one slip still counts as landed', () => {
  const rep = buildRep('onsets', 1, VOICE, 0);
  const sung = rep.notes.filter((n) => !n.guide);
  const scoopOn = (set) => (q, t) => (set.has(sung.indexOf(q)) && t < 0.15 ? -110 + 700 * t : 0);
  const clean = scoreRep(rep, sing(rep));
  assert.equal(clean.clean, 5);
  assert.ok(clean.ok && clean.great);
  const one = scoreRep(rep, sing(rep, { err: scoopOn(new Set([2])) }));
  assert.equal(one.scoops, 1);
  assert.ok(one.ok && !one.great);
  const two = scoreRep(rep, sing(rep, { err: scoopOn(new Set([0, 3])) }));
  assert.ok(!two.ok);
  assert.match(repText('onsets', two), /3\/5 clean · 2 scooped/);
});

test('held: sinking fails the rep, messa di voce also needs a real swell', () => {
  const rep = buildRep('held', 1, VOICE, 0);
  assert.ok(scoreRep(rep, sing(rep)).ok);
  const sank = scoreRep(rep, sing(rep, { err: (_, t) => -9 * t }));
  assert.ok(!sank.ok && sank.sink);
  assert.match(repText('held', sank), /sank/);
  const messa = buildRep('held', 5, VOICE, 0);
  assert.ok(messa.messa);
  const flat = scoreRep(messa, sing(messa));
  assert.ok(!flat.ok, 'no swell, no pass');
  const swell = (q, t) => -30 + 20 * Math.sin(Math.PI * Math.min(1, t / q.d));
  const good = scoreRep(messa, sing(messa, { db: swell }));
  assert.ok(good.ok && good.swell >= 10, JSON.stringify(good));
});

test('edge: the top note matters, two misses there end the climb', () => {
  const rep = buildRep('edge', 0, VOICE, 2);
  const topFlat = scoreRep(rep, sing(rep, { err: (q) => (q.midi === rep.top ? -80 : 0) }));
  assert.ok(topFlat.ok && !topFlat.topOk && topFlat.topCents === -80);
  assert.equal(edgeStop([{ topOk: true, top: 62 }, { topOk: false, top: 63 }, { topOk: false, top: 63 }]), 62);
  assert.equal(edgeStop([{ topOk: false, top: 62 }, { topOk: true, top: 63 }]), Infinity);
});

test('siren is unscored: done when you were heard', () => {
  const rep = buildRep('siren', 0, VOICE, 0);
  const heard = rep.notes.map((n) => n); // follow the guide glide
  const frames = [];
  for (let t = 0; t < rep.dur; t += 0.005) frames.push({ t, midi: t > 0.5 && t < 5.5 ? 55 : NaN });
  assert.ok(heard.length === 2 && scoreRep(rep, frames).ok && scoreRep(rep, frames).unscored);
  assert.ok(!scoreRep(rep, frames.map((f) => ({ ...f, midi: NaN }))).ok);
});

test('progression: up after 4 of 5 landed, down after 3 of 4 missed, capped', () => {
  assert.equal(adapt([true, true, true, true], 2, 5), 0);
  assert.equal(adapt([true, false, true, true, true], 2, 5), 1);
  assert.equal(adapt([true, true, true, true, true], 5, 5), 0);
  assert.equal(adapt([false, true, false, false], 2, 5), -1);
  assert.equal(adapt([false, false, false, false], 0, 5), 0);
  assert.equal(adapt([true, false, true, false, true], 2, 5), 0);
  assert.equal(sessionStep([true, true, true, true, false], 3, 9), 4);
  assert.equal(sessionStep([false, false, true, false], 3, 9), 2);
  assert.equal(sessionStep([true, false], 3, 9), 3);
});

test('levels carry over between sessions; progress line', () => {
  const sessions = [
    { drill: 'jumps', created: 1, level_end: 2, reps: 8, landed: 5 },
    { drill: 'jumps', created: 2, level_end: 3, reps: 8, landed: 7 },
    { drill: 'siren', created: 3, level_end: 0, reps: 5, landed: 5 },
  ];
  assert.equal(startLevel('jumps', sessions, VOICE), 3);
  assert.equal(startLevel('held', sessions, VOICE), 0);
  assert.equal(startLevel('jumps', [{ drill: 'jumps', created: 1, level_end: 99 }], VOICE), maxLevel('jumps', VOICE));
  assert.equal(progressLine('jumps', sessions, VOICE), 'Last: 7/8 landed · now at 1–5–1 · best 88% · 2 sessions');
  assert.equal(progressLine('siren', sessions, VOICE), 'Done 1 time');
  assert.equal(progressLine('edge', sessions, VOICE), 'New for you');
});

test('why lines come from your own numbers', () => {
  assert.equal(whyFor('jumps', PROFILE), 'After a jump down you land in tune 48% of the time, usually 21¢ short of the note.');
  assert.equal(whyFor('onsets', PROFILE), 'You start 50% of long notes cleanly; on 18% you scoop up from below.');
  assert.equal(whyFor('held', PROFILE), 'You hold 66% of long notes steady; held notes sag about 6¢ a second.');
  assert.match(whyFor('edge', PROFILE), /^Your top notes \(D#4–B4\) are 33% in tune, usually 19¢ flat/);
  assert.equal(whyFor('jumps', {}), null);
});

test('routine: warm-up first, then the weakest skills first, about 10 minutes', () => {
  const r = planRoutine(PROFILE, [], {});
  assert.deepEqual(r.drills.map((d) => d.key), ['siren', 'jumps', 'onsets', 'edge', 'held']);
  assert.ok(r.minutes >= 8 && r.minutes <= 12, r.minutes);
  for (const d of r.drills) assert.ok(d.cues.length >= 2 && d.cues.length <= 3 && d.why && d.progress);
  const empty = planRoutine(null, [], {});
  assert.equal(empty.drills[0].key, 'siren');
  assert.equal(empty.drills.length, 5);
});

test('hook-ins: warm-up titles and skills map to drills; the saved record', () => {
  assert.equal(drillForWarmup('Warm up: interval jumps'), 'jumps');
  assert.equal(drillForWarmup('Warm up: on-pitch starts'), 'onsets');
  assert.equal(drillForWarmup('Warm up: easy low notes'), '');
  assert.equal(drillForSkill('leaps'), 'jumps');
  assert.equal(drillForSkill('timing'), null);
  const rec = sessionRecord('jumps', 2, 3, [{ ok: true, great: true }, { ok: false }, { ok: true }], 100, 61.4);
  assert.deepEqual([rec.drill, rec.level_start, rec.level_end, rec.reps, rec.landed, rec.great, rec.duration], ['jumps', 2, 3, 3, 2, 1, 61]);
});

console.log(`${passed} passed`);
