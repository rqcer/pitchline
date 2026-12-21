// Feedback fading helpers (web/js/feedback.js): the mode cycle, the loop schedule, the clean-streak rule.
// node tests/feedback.test.mjs

import assert from 'node:assert/strict';
import { BANDS, CLEAN_SCORE, bandScale, fadeMode, flashRgb, hasCleanRun, lineEndedBetween, moreShown, nextBand, nextMode, normBand, normMode, passIsClean } from '../web/js/feedback.js';

const test = (label, fn) => {
  try { fn(); console.log(`  ok  ${label}`); } catch (e) { console.error(`  FAIL ${label}\n       ${e.message}`); process.exitCode = 1; }
};

test('mode cycle: full -> notes -> blind -> full, junk reads as full', () => {
  assert.equal(nextMode('full'), 'notes');
  assert.equal(nextMode('notes'), 'blind');
  assert.equal(nextMode('blind'), 'full');
  assert.equal(normMode('whatever'), 'full');
  assert.equal(normMode(null), 'full');
  assert.equal(nextMode(undefined), 'notes');
});

test('most shown wins when you peek', () => {
  assert.equal(moreShown('blind', 'full'), 'full');
  assert.equal(moreShown('full', 'blind'), 'full');
  assert.equal(moreShown('blind', 'notes'), 'notes');
  assert.equal(moreShown('blind', 'blind'), 'blind');
});

test('clean pass: 70+ in a line loop, landed in a spot drill, null when unjudged', () => {
  assert.equal(passIsClean({ overall: CLEAN_SCORE }), true);
  assert.equal(passIsClean({ overall: CLEAN_SCORE - 1 }), false);
  assert.equal(passIsClean({ overall: null }), null);
  assert.equal(passIsClean({ spot: true, landed: true, overall: 40 }), true);
  assert.equal(passIsClean({ spot: true, landed: false, overall: 95 }), false);
  assert.equal(passIsClean({ spot: true, landed: null, overall: 95 }), null);
});

test('clean run: three in a row, anywhere in the history', () => {
  assert.equal(hasCleanRun([]), false);
  assert.equal(hasCleanRun([true, true]), false);
  assert.equal(hasCleanRun([true, true, false, true, true]), false);
  assert.equal(hasCleanRun([true, true, true]), true);
  assert.equal(hasCleanRun([false, true, true, true]), true);
  assert.equal(hasCleanRun([true, true, true, false, false]), true); // earned: stays hidden
});

test('fade schedule: two with the line, one blind, repeating', () => {
  const seq = [0, 1, 2, 3, 4, 5].map((n) => fadeMode(n, []));
  assert.deepEqual(seq, ['full', 'full', 'blind', 'full', 'full', 'blind']);
});

test('fade schedule: three clean passes in a row hide the line for the rest of the loop', () => {
  const hist = [true, true, true];
  assert.equal(fadeMode(3, hist), 'blind'); // would have been 'full' (pass 4)
  assert.equal(fadeMode(4, [...hist, false]), 'blind');
  assert.equal(fadeMode(5, [...hist, false, false]), 'blind');
  // the first two clean passes alone change nothing
  assert.equal(fadeMode(2, [true, true]), 'blind'); // pass 3 is blind by the schedule anyway
  assert.equal(fadeMode(3, [true, true, false]), 'full');
});

test('strictness bands: learning is today\'s colours', () => {
  assert.equal(bandScale('learning'), 1);
  assert.equal(bandScale('standard'), BANDS.standard / 50);
  assert.equal(bandScale('tight'), 0.4);
  assert.equal(normBand('x'), 'learning');
  assert.equal(nextBand('learning'), 'standard');
  assert.equal(nextBand('tight'), 'learning');
});

test('flash colours follow the song-strip tiers', () => {
  assert.equal(flashRgb(null), null);
  assert.equal(flashRgb(90), '52,211,153');
  assert.equal(flashRgb(85), '52,211,153');
  assert.equal(flashRgb(72), '163,230,53');
  assert.equal(flashRgb(60), '251,191,36');
  assert.equal(flashRgb(20), '248,113,113');
});

test('a line flashes once as playback crosses its end; seeks and loop wraps do not', () => {
  const lines = [{ t: 1, end: 3 }, { t: 4, end: 6 }];
  assert.equal(lineEndedBetween(lines, 2.98, 3.01), 0);
  assert.equal(lineEndedBetween(lines, 3.01, 3.03), -1);
  assert.equal(lineEndedBetween(lines, 5.9, 6.1), 1);
  assert.equal(lineEndedBetween(lines, 2, 8), -1);    // a seek forward
  assert.equal(lineEndedBetween(lines, 6.2, 1.0), -1); // a loop wrap
  assert.equal(lineEndedBetween([{ t: 1 }], 4.9, 5.1), 0); // no end: t + 4
});
