import assert from 'node:assert/strict';
import { previewWord, previewShift, auditionSpan } from '../web/js/wordfix.js';

const W = () => [0, 1, 2, 3].map((k) => ({ t: 10 + k * 0.5, e: 10.4 + k * 0.5, c: 0.5 }));
const ordered = (w) => w.every((x, i) => x.e > x.t && (i === 0 || x.t > w[i - 1].t) && (i === w.length - 1 || x.e <= w[i + 1].t + 1e-9));

let w = previewWord(W(), 1, 10.7);
assert.equal(w[1].t, 10.7); assert.equal(w[1].c, 1); assert.equal(w[1].f, 1); assert.ok(ordered(w));
w = previewWord(W(), 1, 12);
assert.ok(ordered(w) && w[2].t > 12 && w[3].t > w[2].t, 'later words pushed along');
w = previewWord(W(), 2, 9);
assert.ok(ordered(w) && w[0].t >= 0 && w[1].t < 9, 'earlier words pulled back');
w = previewWord(W(), 0, -3);
assert.equal(w[0].t, 0);
const orig = W(); previewWord(orig, 1, 11); assert.deepEqual(orig, W(), 'input not mutated');
w = previewShift(W(), 0.25); assert.ok(Math.abs(w[0].t - 10.25) < 1e-9 && Math.abs(w[3].e - 11.9 - 0.25 + 0.0) < 1e-9 + 1e-3);
w = previewShift(W(), -50); assert.equal(w[0].t, 0);
let s = auditionSpan(W(), 2, 10, 12);
assert.equal(s.from, 9); assert.ok(s.to > 11.9);
s = auditionSpan(W(), -1, 1, 5); assert.equal(s.from, 0);
console.log('wordfix.test ok');
