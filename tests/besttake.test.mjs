// "Your best version" card wording (web/js/besttake.js).
import assert from 'node:assert/strict';
import { describe, lineList } from '../web/js/besttake.js';

assert.equal(lineList([]), '');
assert.equal(lineList([2]), 'line 3');
assert.equal(lineList([2, 3]), 'lines 3, 4');
assert.equal(lineList([2, 6, 11]), 'lines 3, 7 and 12');
assert.equal(lineList([1, 2, 3, 4, 8]), 'lines 2-5 and 9');
assert.equal(lineList([11, 2, 6]), 'lines 3, 7 and 12');                    // any order
assert.equal(lineList([0, 2, 4, 6, 8, 10, 12, 14, 16, 18], 3), 'lines 1, 3, 5 and 7 more');

const v = { lines_total: 10, lines_sung: 7, contributors: [{ take: 'a' }, { take: 'b' }], unsung: [2, 3, 9], status: 'ready' };
assert.equal(describe(v).summary, '7 of 10 lines, from 2 takes');
assert.equal(describe(v).unsung, 'Not sung yet: lines 3, 4 and 10');
assert.equal(describe(v).action, 'play');
assert.equal(describe({ ...v, unsung: [], contributors: [{}] }).unsung, null);
assert.equal(describe({ ...v, contributors: [{}] }).summary, '7 of 10 lines, from 1 take');
assert.equal(describe({ ...v, status: 'none' }).action, 'build');
assert.equal(describe({ ...v, status: 'stale' }).action, 'update');
assert.equal(describe({ ...v, status: 'none', job: { status: 'building' } }).action, 'building');
assert.match(describe({ ...v, status: 'none', job: { status: 'error', error: 'boom' } }).note, /boom/);
console.log('besttake.test.mjs ok');
