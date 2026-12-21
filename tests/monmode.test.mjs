import assert from 'node:assert/strict';
import { forgetOutput, normMonMode, rememberOutput, startFailure, takeOutput, watchStep, ON_MAC, PREV_OUT_KEY, SPEAKERS_MSG } from '../web/js/monmode.js';

assert.equal(typeof ON_MAC, 'boolean');
assert.equal(normMonMode('app', true), 'mac');
assert.equal(normMonMode('mac', true), 'mac');
assert.equal(normMonMode('jack', true), 'jack');
assert.equal(normMonMode(undefined, true), 'jack');
// Off a Mac (Windows) there's no native monitor: every saved choice means the mic's own jack.
assert.equal(normMonMode('mac', false), 'jack');
assert.equal(normMonMode('app', false), 'jack');
assert.equal(normMonMode('native', false), 'jack');
assert.equal(normMonMode('jack', false), 'jack');
assert.equal(startFailure({ status: 409, state: { code: 'speakers' }, message: 'x' }), SPEAKERS_MSG);
assert.equal(startFailure({ message: 'boom' }), 'boom');

const run = (states, step = 2000) => {
  let mem = null, r = null, t = 1000;
  for (const s of states) { r = watchStep(mem, s, t); mem = r.mem; t += step; }
  return r;
};
const ok = (peak, under, frames = 32) => ({ running: true, status: { input_peak_db: peak, underruns: under }, settings: { frames } });
assert.equal(run([ok(-30, 0), ok(-30, 0), ok(-30, 0)]).silent, false);
assert.equal(run([ok(-95, 0), ok(-95, 0)]).silent, false); // 2 s: not yet
assert.equal(run([ok(-95, 0), ok(-95, 0), ok(-95, 0), ok(-95, 0)]).silent, true); // 6 s
assert.equal(run([ok(-95, 0), ok(-95, 0), ok(-40, 0), ok(-95, 0)]).silent, false); // signal resets it
assert.equal(run([ok(-30, 0), ok(-30, 3), ok(-30, 9), ok(-30, 20)]).struggling, true);
assert.equal(run([ok(-30, 0), ok(-30, 3), ok(-30, 9), ok(-30, 20)].map((s) => ({ ...s, settings: { frames: 64 } }))).struggling, false);
assert.equal(run([ok(-30, 5), ok(-30, 5), ok(-30, 5), ok(-30, 5)]).struggling, false);
// isolated clicks with quiet polls between them are not a struggling buffer
assert.equal(run([ok(-30, 0), ok(-30, 1), ok(-30, 1), ok(-30, 2), ok(-30, 2), ok(-30, 3)]).struggling, false);
assert.equal(run([ok(-30, 0), { running: false, code: 'device_lost', error: 'x' }]).lost, true);
// The output Mac's jack mode moved the music away from survives leaving the practice screen (review3: it lived in
// the screen only, so after any visit away, switching to the mic's jack left the music on the Mac's jack).
const store = () => { const m = new Map(); return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k), m }; };
const st = store();
assert.equal(takeOutput(st), null);
rememberOutput(st, { id: 'dev-display', label: 'M27UP (DisplayPort)' });
assert.deepEqual(takeOutput(st), { id: 'dev-display', label: 'M27UP (DisplayPort)' }); // a later visit still finds it
assert.equal(takeOutput(st), null); // read once
rememberOutput(st, { id: null, label: null }); // it was the Mac's default output: restore to the default
assert.deepEqual(takeOutput(st), { id: null, label: null });
rememberOutput(st, { id: 'x', label: 'y' });
forgetOutput(st); // you picked an output yourself
assert.equal(takeOutput(st), null);
st.setItem(PREV_OUT_KEY, '{not json');
assert.equal(takeOutput(st), null);
assert.equal(st.m.has(PREV_OUT_KEY), false); // a broken entry is ignored and cleared
st.setItem(PREV_OUT_KEY, JSON.stringify({ id: 5, label: ['z'] }));
assert.deepEqual(takeOutput(st), { id: null, label: null });
const broken = { getItem() { throw new Error('denied'); }, setItem() { throw new Error('denied'); }, removeItem() { throw new Error('denied'); } };
rememberOutput(broken, { id: 'a' }); forgetOutput(broken);
assert.equal(takeOutput(broken), null);
console.log('monmode ok');
