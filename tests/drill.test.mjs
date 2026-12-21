// Pure helpers for drilling a spot (web/js/drill.js) and how the plan links to them.
// node tests/drill.test.mjs

import assert from 'node:assert/strict';
import { focusResult, spanFor, speedSuggestion, spotLoop, tally, worstJump } from '../web/js/drill.js';
import { practiceTarget, stepText, suggestionText } from '../web/js/skills.js';

let passed = 0;
const test = (label, fn) => {
  try { fn(); passed++; console.log(`  ok  ${label}`); } catch (e) { console.error(`  FAIL ${label}\n       ${e.message}`); process.exitCode = 1; }
};
const len = (l) => l.b - l.a;
const HOP = 0.01;

test('loop around a jump is 1.5-4 s and starts before the note you jump from', () => {
  const l = spotLoop({ ps: 10, pe: 10.4, s: 10.45, e: 11.0 }, 200);
  assert.ok(len(l) >= 1.5 && len(l) <= 4, len(l));
  assert.ok(l.a <= 10 - 0.3 && l.b >= 11.3);
  assert.ok(l.lead > 0 && l.lead <= 1);
});
test('a short note gets padded to 1.5 s; a long one is capped at 4 s keeping its end', () => {
  const short = spotLoop({ s: 20, e: 20.2 }, 200);
  assert.ok(Math.abs(len(short) - 1.5) < 0.02 && short.a < 20 && short.b > 20.2);
  const long = spotLoop({ s: 20, e: 27 }, 200);
  assert.ok(Math.abs(len(long) - 4) < 0.02 && long.b >= 27.3);
});
test('loops stay inside the song', () => {
  const a = spotLoop({ s: 0.1, e: 0.3 }, 200);
  assert.equal(a.a, 0); assert.ok(len(a) >= 1.5);
  const b = spotLoop({ s: 99.5, e: 99.9 }, 100);
  assert.equal(b.b, 100); assert.ok(len(b) >= 1.5);
});

const errsWith = (n, from, to, cents) => { const e = new Float32Array(n).fill(NaN); e.fill(cents, from, to); return e; };
test('a pass lands when most of the note is within 50 cents', () => {
  const spot = { s: 1, e: 2 };
  assert.equal(focusResult(errsWith(300, 100, 200, 20), HOP, spot).landed, true);
  assert.equal(focusResult(errsWith(300, 100, 200, 145), HOP, spot).landed, false);
  const mixed = errsWith(300, 100, 200, 10); mixed.fill(140, 130, 200); // in tune only for the first ~30%
  assert.equal(focusResult(mixed, HOP, spot).landed, false);
});
test('the attack does not count against a pass', () => {
  const e = errsWith(300, 100, 200, 10); e.fill(180, 100, 108); // a slide in over the first 80 ms
  assert.equal(focusResult(e, HOP, { s: 1, e: 2 }).landed, true);
});
test('silence or a note barely sung is not judged', () => {
  assert.equal(focusResult(errsWith(300, 0, 0, 0), HOP, { s: 1, e: 2 }), null);
  assert.equal(focusResult(errsWith(300, 110, 125, 10), HOP, { s: 1, e: 2 }), null);
});

test('tally: "3 of the last 5 passes landed"', () => {
  assert.equal(tally([true, false, true, true, false, true]).text, '3 of the last 5 passes landed');
  assert.equal(tally([true]).text, '1 of 1 pass landed');
  assert.equal(tally([true, false, true]).text, '2 of 3 passes landed');
  assert.equal(tally([]).text, '');
});

test('speed-up suggestion: only once it lands consistently, one step at a time', () => {
  assert.equal(speedSuggestion([true, true, false], 0.8), null);
  assert.equal(speedSuggestion([true, true], 0.8), null);
  assert.equal(speedSuggestion([false, true, true, true], 0.7).speed, 0.8);
  assert.equal(speedSuggestion([true, true, true], 0.9).speed, 1);
  assert.equal(speedSuggestion([true, true, false, true, true], 0.8).speed, 0.9);
  const full = speedSuggestion([true, true, true], 1);
  assert.equal(full.speed, null); assert.match(full.text, /whole line/);
});

test('worst jump: the leap that lands furthest off (50-150 cents), named without lyrics', () => {
  const notes = [{ s: 1, e: 1.4, n: 60 }, { s: 1.45, e: 2, n: 53 }, { s: 3, e: 3.4, n: 55 }, { s: 3.45, e: 4, n: 62 }];
  const errs = new Float32Array(500).fill(NaN);
  errs.fill(145, 151, 200); errs.fill(70, 351, 400);
  const j = worstJump(notes, errs, HOP, null, (m) => `N${m}`);
  assert.equal(j.spot.label, 'jump down to N53');
  assert.equal(j.cents, 145); assert.equal(j.sharp, true);
  assert.equal(j.title, 'The jump down to N53 lands 145¢ sharp');
  assert.equal(j.spot.ps, 1);
  errs.fill(10, 151, 200);
  assert.equal(worstJump(notes, errs, HOP, null).spot.label, 'jump up to 62');
  errs.fill(10, 351, 400);
  assert.equal(worstJump(notes, errs, HOP), null);
  assert.equal(worstJump(notes, errs.fill(200, 151, 200), HOP), null); // a different note altogether
});

test('plan items with a spot open a span loop; without one they keep the line loop', () => {
  const spot = { kind: 'jump', ps: 40, pe: 40.4, s: 40.45, e: 41, midi: 53, label: 'jump down to E3' };
  const t = practiceTarget({ song_id: 'abc', line: 4, speed: '0.8', spot });
  const span = JSON.parse(t.session['pitchline.loopSpan']);
  assert.equal(t.hash, '#/sing/abc');
  assert.equal(span.speed, '0.8'); assert.equal(span.focus.s, 40.45); assert.equal(span.label, 'jump down to E3');
  assert.ok(span.b - span.a >= 1.5 && span.b - span.a <= 4);
  assert.equal(t.session['pitchline.loopLine'], undefined);
  const plain = practiceTarget({ song_id: 'abc', line: 4, speed: '0.8' });
  assert.equal(plain.session['pitchline.loopLine'], '4'); assert.equal(plain.session['pitchline.loopSpan'], undefined);
  assert.equal(spanFor(spot, '1').speed, undefined);
});
test('step and suggestion wording name the spot by time and line, never words', () => {
  const step = { reason: 'line', line: 15, t: 60, score: 55, speed: '0.9', spot: { kind: 'jump', ps: 62, s: 62.5, e: 63, label: 'jump down to E3' } };
  const x = stepText(step, '', (t) => `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, '0')}`);
  assert.equal(x.button, 'Drill this spot');
  assert.match(x.title, /jump down to E3/); assert.match(x.title, /1:02/); assert.match(x.detail, /line 16/);
  assert.match(suggestionText({ line: 15, speed: '0.9', spot: step.spot }).where, /line 16 at 90%/);
});

console.log(`${passed} passed`);
