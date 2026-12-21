import assert from 'node:assert/strict';
import { ratioAgrees, cellMain } from '../web/js/jumps.js';
import { normBand } from '../web/js/feedback.js';
assert.equal(ratioAgrees({ ratio: 0.86, reach: -116 }), true);
assert.equal(ratioAgrees({ ratio: 1.01, reach: -40 }), false);   // skewed bin: medians disagree
assert.equal(ratioAgrees({ ratio: null, reach: -40 }), false);
assert.equal(normBand('toString'), 'learning');
assert.equal(normBand('learning'), 'learning');
console.log('polish5 ok');
