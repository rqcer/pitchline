// The deck's client side: the 3-in-a-row rule, the voice-load tracker and the practice hook.
// node tests/spots.test.mjs
import assert from 'node:assert/strict';
import { BREAK_AFTER_S, LoadTracker, sharedTracker, boxText, deckTarget, loadNote, minutesText, outcome, spotSession } from '../web/js/spots.js';

let n = 0;
const ok = async (name, fn) => { await fn(); n++; console.log('  ok ', name); };

await ok('3 landed in a row is a pass; a miss needs a fair try', () => {
  assert.equal(outcome([true, true]), null);
  assert.equal(outcome([true, true, true]), 'pass');
  assert.equal(outcome([false, true, true, true]), 'pass');
  assert.equal(outcome([true, true, false, true, true]), null);
  assert.equal(outcome([true, true, false, true, true], true), 'miss');
  assert.equal(outcome([false, false], true), null, 'two passes is not a fair try');
  assert.equal(outcome([], true), null);
});

// a frame every 10 ms of voiced singing from t0 for `sec` seconds; returns whether it ever asked for a break
function sing(tr, t0, sec, { voiced = true, loop = false } = {}) {
  let asked = 0;
  for (let t = t0; t < t0 + sec; t += 0.01) if (tr.feed(t, voiced, loop)) asked++;
  return asked;
}

await ok('a break is suggested once, after about 20 minutes of near-continuous singing', () => {
  const tr = new LoadTracker();
  assert.equal(sing(tr, 0, BREAK_AFTER_S - 30), 0);
  assert.equal(sing(tr, BREAK_AFTER_S - 30, 120), 1);
  assert.equal(sing(tr, BREAK_AFTER_S + 100, 600), 0, 'only once per visit');
});

await ok('short gaps are fine; a pause over 30 s starts a new stretch', () => {
  const tr = new LoadTracker();
  let t = 0, asked = 0;
  for (let i = 0; i < 30; i++) { asked += sing(tr, t, 50); t += 50 + 10; }   // 50 s sung, 10 s rest, for 30 minutes
  assert.equal(asked, 1);
  const rested = new LoadTracker();
  t = 0; asked = 0;
  for (let i = 0; i < 12; i++) { asked += sing(rested, t, 150); t += 150 + 45; }  // 45 s rests: never 20 minutes in one stretch
  assert.equal(asked, 0);
});

await ok('silence and unvoiced frames never count', () => {
  const tr = new LoadTracker();
  assert.equal(sing(tr, 0, 3000, { voiced: false }), 0);
  assert.equal(tr.takeLoopSeconds(), 0);
});

await ok('loop singing is counted for the log and handed over once', () => {
  const tr = new LoadTracker();
  sing(tr, 0, 30, { loop: true });
  sing(tr, 100, 30, { loop: false });
  const s = tr.takeLoopSeconds();
  assert.ok(s > 29 && s < 31, s);
  assert.equal(tr.takeLoopSeconds(), 0);
});

await ok('the practice hook: pass after 3 in a row, miss when you leave after a fair try', async () => {
  const calls = [], toasts = [];
  const api = { spotResult: (id, p) => { calls.push([id, p]); return Promise.resolve(); }, logVoice: (src, s) => { calls.push([src, s]); return Promise.resolve(); } };
  const focus = { s: 1, e: 2 };
  let ses = spotSession(api, (m) => toasts.push(m));
  ses.attach('abc123abc123', focus);
  ses.pass(true, focus); ses.pass(false, focus); ses.pass(true, focus); ses.pass(true, focus);
  assert.deepEqual(calls, []);
  ses.pass(true, focus);
  assert.deepEqual(calls, [['abc123abc123', true]]);
  ses.pass(true, focus); ses.end();
  await Promise.resolve(); await Promise.resolve();   // the success toast waits for the POST
  assert.equal(calls.length, 1, 'recorded once');
  assert.equal(toasts.length, 1);
  assert.match(toasts[0], /moves up a box/);

  // a failed POST must not claim the box moved
  const bad = []; let f = spotSession({ spotResult: () => Promise.reject(new Error('x')), logVoice: () => Promise.resolve() }, (m) => bad.push(m));
  f.attach('abc123abc123', focus); f.pass(true, focus); f.pass(true, focus); f.pass(true, focus);
  await new Promise((r) => setTimeout(r, 5));
  assert.equal(bad.length, 1); assert.doesNotMatch(bad[0], /moves up a box/); assert.match(bad[0], /couldn’t be saved/);

  calls.length = 0;
  ses = spotSession(api, () => {});
  ses.attach('abc123abc123', focus);
  ses.pass(true, focus); ses.pass(false, focus); ses.pass(true, focus);
  ses.pass(true, { s: 9, e: 10 });   // another loop's passes don't count
  ses.end();
  assert.deepEqual(calls, [['abc123abc123', false]]);

  calls.length = 0;
  ses = spotSession(api, () => {});          // no deck spot: nothing is ever recorded
  ses.pass(true, focus); ses.pass(true, focus); ses.pass(true, focus); ses.end();
  ses.attach('abc123abc123', focus); ses.pass(true, focus); ses.end();
  assert.deepEqual(calls, [], 'fewer than 3 passes: not a fair try, spot stays due');
});

await ok('the break clock survives moving between songs (shared tracker)', () => {
  const api = { spotResult: () => Promise.resolve(), logVoice: () => Promise.resolve() };
  const toasts = [];
  sharedTracker.reset();
  let t = 0;
  const visit = (secs) => { const ses = spotSession(api, (m) => toasts.push(m)); for (const end = t + secs; t < end; t += 0.01) ses.pitch({ t, midi: 60 }, false); ses.end(); };
  visit(BREAK_AFTER_S / 2 + 1);        // song 1: half the time
  assert.equal(toasts.length, 0);
  visit(BREAK_AFTER_S / 2 + 10);       // song 2: a new screen, same stretch of singing
  assert.equal(toasts.length, 1, 'the reminder fires across songs');
  sharedTracker.reset();
});

await ok('the hook asks for a break and logs loop seconds', () => {
  const calls = [], toasts = [];
  const api = { spotResult: () => Promise.resolve(), logVoice: (src, s) => { calls.push([src, s]); return Promise.resolve(); } };
  const ses = spotSession(api, (m, kind) => toasts.push([m, kind]));
  for (let t = 0; t < BREAK_AFTER_S + 10; t += 0.01) ses.pitch({ t, midi: 60 }, true);
  assert.equal(toasts.length, 1);
  assert.match(toasts[0][0], /20 minutes/);
  assert.ok(calls.length > 5 && calls.every((c) => c[0] === 'drill' && c[1] >= 60));
  ses.end();
});

await ok('a deck spot opens the existing drill flow with its id', () => {
  const jump = { id: 'a'.repeat(12), song_id: 's1', shift: -2, spot: { kind: 'jump', ps: 9, pe: 9.5, s: 12, e: 12.6, midi: 52, semis: -5, label: 'jump down to E3' } };
  let tg = deckTarget(jump, 200);
  assert.equal(tg.hash, '#/sing/s1');
  const span = JSON.parse(tg.session['pitchline.loopSpan']);
  assert.equal(span.deck, jump.id);
  assert.equal(span.focus.s, 12); assert.equal(span.focus.ps, 9); assert.ok(span.b > span.a);
  assert.equal(tg.session['pitchline.shift'], '-2');
  const line = { id: 'b'.repeat(12), song_id: 's1', shift: 0, spot: { kind: 'line', s: 20, e: 23.8, label: 'line 4' } };
  const ls = JSON.parse(deckTarget(line, 200).session['pitchline.loopSpan']);
  assert.ok(ls.a <= 19.9 && ls.b >= 24 && ls.b - ls.a <= 4.5, 'the whole short line, not trimmed');
  assert.equal(deckTarget({ id: 'x', spot: jump.spot }), null, 'no song, no target');
});

await ok('wording', () => {
  assert.equal(minutesText(0), '0 min'); assert.equal(minutesText(7.25), '7.3 min'); assert.equal(minutesText(34.4), '34 min');
  assert.match(boxText(1), /next day/); assert.match(boxText(5), /16 days/);
  assert.equal(loadNote({ today_min: 5, week_min: 20, last_week_min: 0 }), '');
  assert.match(loadNote({ today_min: 70, week_min: 70, last_week_min: 0 }), /Rest/);
  assert.match(loadNote({ today_min: 20, week_min: 100, last_week_min: 40 }), /last week/);
});

console.log(`spots tests passed (${n})`);
