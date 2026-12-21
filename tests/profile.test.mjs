// Pure helpers of the singing profile screen (web/js/skills.js).
// node tests/profile.test.mjs

import assert from 'node:assert/strict';
import { levelOf, practiceTarget, radarPoints, rolling, signedCents, trackFraction } from '../web/js/skills.js';

let passed = 0;
const test = (label, fn) => {
  try { fn(); passed++; console.log(`  ok  ${label}`); } catch (e) { console.error(`  FAIL ${label}\n       ${e.message}`); process.exitCode = 1; }
};

test('levels: boundaries and progress', () => {
  assert.equal(levelOf(0.4).name, 'Beginner');
  assert.equal(levelOf(1).name, 'Developing');
  assert.equal(levelOf(1.71).next, 'Intermediate');
  assert.ok(Math.abs(levelOf(1.71).progress - 0.71) < 1e-9);
  assert.equal(levelOf(3.6).name, 'Advanced');
  assert.equal(levelOf(3.6).progress, 1);
  assert.equal(levelOf(null), null);
});
test('track fraction stays on the track', () => {
  assert.equal(trackFraction(2), 0.5);
  assert.equal(trackFraction(9), 1);
  assert.equal(trackFraction(-1), 0);
});
test('radar: first axis points up, full scale reaches the radius', () => {
  const pts = radarPoints([4, 2, null, 4], 100, 100, 80);
  assert.ok(Math.abs(pts[0].x - 100) < 1e-9 && Math.abs(pts[0].y - 20) < 1e-9);
  assert.ok(Math.abs(pts[1].x - 140) < 1e-9);
  assert.ok(Math.abs(pts[2].y - 100) < 1e-9); // null sits at the centre
});
test('rolling mean', () => assert.deepEqual(rolling([2, 4, 6, 8], 2), [2, 3, 5, 7]));
test('practice links loop a line at a practice-screen speed', () => {
  assert.deepEqual(practiceTarget({ song_id: 'yt_x', line: 12, speed: '0.9' }), { hash: '#/sing/yt_x', session: { 'pitchline.loopLine': '12', 'pitchline.loopSpeed': '0.9' } });
  assert.deepEqual(practiceTarget({ song_id: 'yt_x' }), { hash: '#/sing/yt_x', session: {} });
  assert.deepEqual(practiceTarget({ song_id: 'yt_x', line: 3, speed: '0.85' }).session, { 'pitchline.loopLine': '3' });
  assert.equal(practiceTarget({}), null);
});
test('cents wording', () => {
  assert.equal(signedCents(12.4), '12¢ sharp');
  assert.equal(signedCents(-30), '30¢ flat');
  assert.equal(signedCents(1), 'centred');
});
console.log(`${passed} passed`);

// Opening practice in a key (the plan's key step) and recovering an interrupted precise pass.
{
  const { needsRecovery } = await import('../web/js/refine.js');
  assert.deepEqual(practiceTarget({ song_id: 'a', shift: 3 }).session, { 'pitchline.shift': '3' });
  assert.deepEqual(practiceTarget({ song_id: 'a', shift: 0 }).session, {});
  assert.deepEqual(practiceTarget({ song_id: 'a', shift: 9 }).session, {});
  assert.equal(needsRecovery({ pitch_source: 'live' }, { status: 'done', refined: { cents: [100] } }), true);
  assert.equal(needsRecovery({ pitch_source: 'refined' }, { status: 'done', refined: { cents: [100] } }), false);
  assert.equal(needsRecovery({}, { status: 'running' }), false);
  assert.equal(needsRecovery({}, { status: 'none' }), false);
  // polish8: a refined line that disagrees with the live one is never swapped in
  assert.equal(needsRecovery({ pitch_source: 'live' }, { status: 'done', refined: { cents: [100], agreement: 0.04 } }), false);
  assert.equal(needsRecovery({ pitch_source: 'live' }, { status: 'done', refined: { cents: [100], agreement: 0.99 } }), true);
}

// ---- progress after a take / next-up strip ----
import { levelSummary, nextUp, skillValueText, stepText, suggestionText } from '../web/js/skills.js';
const prog = (o) => ({ counts: true, latest: true, level: { index: 1.71 }, before: { index: 1.69 }, delta: 2, ...o });
test('level summary: change, no change, level up, loops, older take, first take', () => {
  assert.equal(levelSummary(prog()).change, '+2');
  assert.equal(levelSummary(prog({ delta: 0 })).change, 'no change');
  assert.equal(levelSummary(prog({ delta: -3 })).change, '−3');
  assert.equal(levelSummary(prog()).pct, 71);
  assert.match(levelSummary(prog({ level: { index: 2.02 }, before: { index: 1.98 }, delta: 4 })).note, /moved up to Intermediate/);
  assert.match(levelSummary(prog({ counts: false })).note, /whole song/);
  assert.match(levelSummary(prog({ latest: false })).note, /older take/);
  assert.match(levelSummary(prog({ before: null })).note, /starting level/);
  assert.equal(levelSummary({ level: null }), null);
});
test('step text names lines by number and time, never words', () => {
  const t = stepText({ reason: 'line', line: 11, t: 75, score: 41, speed: '0.8' }, '', (x) => `${Math.floor(x / 60)}:${String(x % 60).padStart(2, '0')}`);
  assert.equal(t.title, 'Loop line 12 (1:15) at 80% speed');
  assert.equal(t.button, 'Loop it');
  assert.equal(stepText(null), null);
  assert.equal(stepText({ reason: 'key', shift: 2, title: 'Sing it at key +2' }).button, 'Try this key');
});
test('skill and suggestion wording', () => {
  assert.equal(skillValueText({ key: 'steady', value: 77.6 }), '78% steady');
  assert.equal(skillValueText({ key: 'expression', value: 61.2 }), '61/100');
  assert.deepEqual(suggestionText({ kind: 'loop', line: 4, speed: '0.9', why: 'Weakest recent line' }), { what: 'Weakest recent line', where: 'line 5 at 90%' });
  assert.equal(suggestionText({ kind: 'song', shift: 2, key: 'key +2', why: 'x' }).where, 'key +2');
});
test('next up: one per song, skips the warm-up and songs not ready, at most three', () => {
  const plan = [{ kind: 'warmup' }, { song_id: 'a' }, { song_id: 'a', line: 3 }, { song_id: 'b' }, { song_id: 'c' }, { song_id: 'd' }];
  assert.deepEqual(nextUp(plan).map((x) => x.song_id), ['a', 'b', 'c']);
  assert.deepEqual(nextUp(plan, 3, (id) => id !== 'a').map((x) => x.song_id), ['b', 'c', 'd']);
});
