// Your jumps: the Profile's jump map words and colours (web/js/jumps.js), the jump ladder (web/js/drill.js)
// and the coverage ratio in the Coach's Land the jump (web/js/coach.js).
// node tests/jumps.test.mjs

import assert from 'node:assert/strict';
import {
  NEUTRAL, binName, cellColor, cellMain, cellSub, cellTone, coachLine, cueFor, focusBin, jumpHeadline, reachText,
  slopeLine, spotText, trendText,
} from '../web/js/jumps.js';
import { LADDER, LADDER_PASSES, ladderAfterPass, ladderSpan, ladderView, phraseLoop, spotLoop } from '../web/js/drill.js';
import { COVER_OK, buildRep, drillVoice, jumpCovers, repText, scoreRep, whyFor } from '../web/js/coach.js';

let passed = 0;
const test = (label, fn) => {
  try { fn(); passed++; console.log(`  ok  ${label}`); } catch (e) { console.error(`  FAIL ${label}\n       ${e.stack}`); process.exitCode = 1; }
};

// Bins shaped like GET /api/profile's jumps.bins.
const bin = (dir, size, n, reach, ratio = null, extra = {}) => ({ dir, size, lo: [1, 3, 5, 8][size], hi: [2, 4, 7, 12][size], n,
  reach, err: reach == null ? null : dir === 'up' ? reach : -reach, ratio, landed: 50, trend: null, worst: [], ...extra });
const spot = { kind: 'jump', ps: 41.2, pe: 41.6, s: 41.65, e: 42.3, midi: 55, semis: -7, label: 'jump down to G3' };
const JUMPS = {
  bins: [
    bin('up', 0, 300, -15), bin('up', 1, 80, -23, 0.92), bin('up', 2, 40, 0, 1.0), bin('up', 3, 14, -40, 0.96),
    bin('down', 0, 450, -10), bin('down', 1, 180, -11, 0.97), bin('down', 2, 82, -22, 0.96),
    bin('down', 3, 20, -110, 0.85, { trend: { recent: -60, older: -120, n_recent: 8, n_older: 12, change: 'better' },
      worst: [{ song_id: 's1', take: 't1', t: 41.65, semis: -9, err: 160, reach: -160, ratio: 0.82, takes: 2, spot }] }),
  ],
  slope: { up: { value: 0.96, n: 131 }, down: { value: 0.94, n: 268 } },
};

// ---- the map ----------------------------------------------------------------------------------------
test('cells are neutral within 25 cents and coloured by sign beyond', () => {
  assert.equal(NEUTRAL, 25);
  assert.equal(cellTone(bin('down', 2, 30, -24, 0.97)).kind, 'ok');
  assert.equal(cellTone(bin('down', 2, 30, -40, 0.94)).kind, 'short');
  assert.equal(cellTone(bin('up', 2, 30, 40, 1.06)).kind, 'past');
  assert.equal(cellTone(bin('up', 2, 3, -90, 0.8)).kind, 'none', 'too few jumps to say');
  assert.match(cellColor(bin('down', 2, 30, -40)), /251,191,36/);
  assert.match(cellColor(bin('up', 2, 30, 40)), /96,165,250/);
  assert.notEqual(cellColor(bin('down', 2, 30, -10)), cellColor(bin('down', 2, 30, -40)));
  const weak = cellTone(bin('down', 3, 30, -30)).strength, strong = cellTone(bin('down', 3, 30, -120)).strength;
  assert.ok(strong > weak && strong <= 1 && weak > 0);
});
test('cell text: coverage for jumps of 3+, cents for steps, short or past', () => {
  assert.equal(cellMain(bin('down', 3, 20, -110, 0.85)), '85%');
  assert.equal(cellMain(bin('up', 0, 300, -15)), '−15¢');
  assert.equal(cellMain(bin('up', 0, 2, -15)), '–');
  assert.equal(cellSub(bin('down', 3, 20, -110, 0.85)), '110¢ short');
  assert.equal(cellSub(bin('up', 1, 20, 31, 1.08)), '31¢ past');
  assert.equal(cellSub(bin('up', 1, 20, 12, 1.03)), 'right distance');
  assert.equal(cellSub(bin('up', 1, 2, 12)), '2 so far');
  assert.equal(reachText(-8), 'right on');
  assert.equal(binName(bin('down', 3, 20, -110)), 'Big jumps down');
});
test('headline names the box with the biggest well-supported miss, with the cue in its direction', () => {
  const hd = jumpHeadline(JUMPS);
  assert.equal(hd.bin.dir, 'down'); assert.equal(hd.bin.size, 3);
  assert.equal(hd.text, 'Big jumps down (8–12 semitones, a sixth to an octave): you cover about 85% of the distance.');
  assert.equal(hd.cue, 'Aim all the way down.');
  // A big miss on a handful of jumps doesn't outshout a solid medium one.
  const few = { bins: [bin('down', 3, 5, -60, 0.93), bin('down', 2, 90, -40, 0.94)] };
  assert.equal(focusBin(few).size, 2);
  assert.equal(cueFor(bin('up', 2, 30, -40, 0.94)), 'Reach all the way up.');
  assert.equal(cueFor(bin('up', 2, 30, 40, 1.06)), 'Aim a touch short of where it feels.');
  assert.match(jumpHeadline({ bins: [bin('up', 2, 30, 45, 1.07)] }).text, /go about 7% too far/);
  assert.match(jumpHeadline({ bins: [bin('down', 0, 30, -30)] }).text, /land about 30¢ short/);
});
test('headline when everything lands, and before there is enough singing', () => {
  const ok = jumpHeadline({ bins: [bin('down', 2, 40, -12, 0.98), bin('up', 2, 40, 5, 1.0)] });
  assert.equal(ok.bin, null); assert.match(ok.text, /right distance/);
  const none = jumpHeadline({ bins: [bin('down', 2, 2, -80, 0.9)] });
  assert.equal(none.bin, null); assert.match(none.text, /Sing a few more songs/);
  assert.equal(jumpHeadline(null).bin, null);
});
test('slope, trend and coach lines', () => {
  assert.equal(slopeLine(JUMPS), 'Across jumps of 3 or more semitones you cover 96% of the distance going up and 94% going down.');
  assert.equal(slopeLine({ slope: {} }), '');
  assert.equal(trendText(JUMPS.bins[7]), 'Getting better: 60¢ short in your latest takes, 120¢ short before.');
  assert.equal(trendText(bin('up', 1, 9, -20)), '');
  assert.equal(coachLine(JUMPS), 'On big jumps down in your songs you cover about 85% of the distance.');
  assert.equal(coachLine({ bins: [bin('up', 2, 40, 40, 1.06)] }), '');
});
test('a worst spot reads as time, jump and miss (no lyrics)', () => {
  const t = spotText(JUMPS.bins[7].worst[0]);
  assert.equal(t, '0:41 · jump down to G3 · 160¢ short, 82% of the jump · 2 takes');
});

// ---- the ladder ---------------------------------------------------------------------------------------
test('the ladder opens the spot at 70% with the listening step first', () => {
  const s = ladderSpan(spot, 200);
  assert.equal(s.ladder, 0); assert.equal(s.speed, '0.7');
  assert.deepEqual(s.focus, { s: spot.s, e: spot.e, midi: 55, ps: spot.ps, pe: spot.pe });
  assert.deepEqual(LADDER.map((x) => x.key), ['listen', 'slow', 'full', 'phrase']);
  assert.deepEqual(LADDER.map((x) => x.speed), [0.7, 0.7, 1, 1]);
  assert.equal(LADDER_PASSES, 2);
});
test('each step passes on two landed passes in a row; a miss starts the run again', () => {
  let st = { step: 0, hist: [], done: false };
  st = ladderAfterPass(st, true);
  assert.equal(st.step, 0, 'a sung pass during the listening step waits for the listening pass');
  st = ladderAfterPass(st, null);
  assert.equal(st.step, 1);
  st = ladderAfterPass(st, true); st = ladderAfterPass(st, false); st = ladderAfterPass(st, true);
  assert.equal(st.step, 1, 'landed, missed, landed is not two in a row');
  assert.equal(ladderView(st).run, '1 of 2 in a row');
  st = ladderAfterPass(st, null);
  assert.equal(st.step, 1, 'a pass with too little singing changes nothing');
  st = ladderAfterPass(st, true);
  assert.equal(st.step, 2); assert.deepEqual(st.hist, []);
  st = ladderAfterPass(ladderAfterPass(st, true), true);
  assert.equal(st.step, 3);
  st = ladderAfterPass(ladderAfterPass(st, true), true);
  assert.ok(st.done);
  assert.ok(ladderAfterPass(st, false).done, 'done stays done');
});
test('the ladder panel: steps done / now / next and the instruction', () => {
  const v = ladderView({ step: 2, hist: [false], done: false });
  assert.deepEqual(v.steps.map((s) => s.state), ['done', 'done', 'now', 'next']);
  assert.match(v.text, /^Step 3 of 4: Now at full speed/);
  assert.equal(v.run, 'Missed: go again');
  assert.equal(ladderView({ step: 0, hist: [], done: false }).run, '');
  const done = ladderView({ step: 3, hist: [true, true], done: true });
  assert.ok(done.steps.every((s) => s.state === 'done')); assert.match(done.text, /every step/);
});
test('the phrase step loops the line holding the jump, never less than the spot', () => {
  const lines = [{ t: 30, end: 35 }, { t: 40.8, end: 44.5 }, { t: 45, end: 50 }];
  const ph = phraseLoop(spot, lines, 200), own = spotLoop(spot, 200);
  assert.ok(ph.a <= own.a && ph.b >= own.b);
  assert.equal(ph.a, 40.65); assert.equal(ph.b, 44.85);
  const none = phraseLoop(spot, [], 200);
  assert.ok(none.a <= spot.ps - 2 && none.b >= spot.e + 2, 'no line: a few seconds either side');
  const long = phraseLoop(spot, [{ t: 20, end: 60 }], 200);
  assert.ok(long.b - long.a <= 12.01 && long.a <= spot.ps && long.b >= spot.e, 'a very long line is cut to 12 s around the jump');
  const end = phraseLoop({ ...spot, ps: 197, pe: 197.5, s: 197.6, e: 198.5 }, [{ t: 196, end: 205 }], 199);
  assert.ok(end.b <= 199);
  const tight = phraseLoop(spot, [{ t: 41.0, end: 42.4 }], 200);
  assert.ok(tight.b - tight.a >= 3.99 && tight.a <= spot.ps && tight.b >= spot.e, 'a line little longer than the jump still gives 4 s');
});

// ---- the Coach: how much of the jump you covered ------------------------------------------------------
const VOICE = drillVoice({ voice: { low: 46, high: 71, zone: { lo: 47, hi: 64 } }, registers: [{ name: 'high', lo: 63 }] }, {});
function sing(rep, err = () => 0, hop = 0.005, late = 0.05) {
  const sung = rep.notes.filter((n) => !n.guide);
  const frames = [];
  for (let t = 0; t < rep.dur; t += hop) {
    const i = sung.findIndex((q) => t >= q.t + late && t < q.t + late + q.d);
    frames.push(i >= 0 ? { t, midi: sung[i].midi + err(i) / 100, db: -20 } : { t, midi: NaN, db: -80 });
  }
  return frames;
}
test('coverage: the share of the jump you sang, sharp or flat on both notes cancelling out', () => {
  const rep = buildRep('jumps', 1, VOICE, 0); // 5-1 down, 7 semitones
  const s = scoreRep(rep, sing(rep, (i) => (i === 1 ? 49 : 0)));
  assert.equal(s.cover, 93); // (−7 + 0.49) / −7
  const shifted = scoreRep(rep, sing(rep, () => 40));
  assert.equal(shifted.cover, 100);
  const sung = rep.notes.filter((n) => !n.guide);
  assert.equal(jumpCovers(sung, [{ sung: true, err: 0 }, { sung: false }])[0].cover, null);
});
test('a rep needs 90% of the distance as well as landing both notes', () => {
  assert.equal(COVER_OK, 0.9);
  const rep = buildRep('jumps', 1, VOICE, 0);
  // Both notes land within 50 cents, but the jump shrinks by 80 cents: 89%, so it doesn't count.
  const shrunk = scoreRep(rep, sing(rep, (i) => (i === 0 ? -40 : 40)));
  assert.ok(!shrunk.ok && shrunk.landed === shrunk.of && shrunk.cover === 89, JSON.stringify(shrunk));
  const fine = scoreRep(rep, sing(rep, (i) => (i === 0 ? 0 : 30)));
  assert.ok(fine.ok);
});
test('after a short rep down: "you covered 89% of the jump: aim all the way down"', () => {
  const rep = buildRep('jumps', 1, VOICE, 0);
  const s = scoreRep(rep, sing(rep, (i) => (i === 0 ? -40 : 40)));
  assert.match(repText('jumps', s), /you covered 89% of the last big jump: aim all the way down$/);
  const dead = scoreRep(rep, sing(rep));
  assert.match(repText('jumps', dead), /you covered 100% of the last big jump$/);
  assert.equal(rep.sing, 'Your turn: aim all the way down');
  assert.equal(buildRep('jumps', 3, VOICE, 0).sing, 'Your turn: aim all the way down'); // 1-5-1 ends going down
});
test('the Coach\'s why line adds your coverage from the jump map', () => {
  const p = { intervals: { classes: [{ cls: 'leap', dir: 'down', n: 300, inTune: 43 }] }, tendencies: { contexts: [{ key: 'after_down', bias: 21 }] }, jumps: JUMPS };
  assert.equal(whyFor('jumps', p), 'After a jump down you land in tune 43% of the time, usually 21¢ short of the note. On big jumps down in your songs you cover about 85% of the distance.');
});

console.log(`${passed} passed`);
