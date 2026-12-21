// Today's session: the plan (weekday pairing, light days, no spots, no songs) and the runner's state machine.
// node tests/session.test.mjs
import assert from 'node:assert/strict';
import { WEEK, advance, buildPlan, currentStep, endSession, heavyLoad, loadSession, localDate, newSession, record, resume, saveSession, skip, stepTarget, summarize } from '../web/js/session.js';

let n = 0;
const ok = (name, fn) => { fn(); n++; console.log('  ok ', name); };

// 2026-12-21 is a Monday; the 19th a Saturday, the 20th a Sunday, the 23rd a Wednesday.
const day = (d) => new Date(2026, 11, d, 10, 0, 0);
const songs = [
  { id: 'a', title: 'Song A', status: 'ready', duration: 200, last_practiced: 5 },
  { id: 'b', title: 'Song B', status: 'ready', duration: 180, last_practiced: 9 },
  { id: 'c', title: 'Song C', status: 'analysing' },
];
const spot = (id, sid, extra = {}) => ({ id, song_id: sid, title: 'x', what: 'jump down to E3', text: 'LYRIC', kind: 'jump', shift: 0, box: 1,
  spot: { kind: 'jump', s: 10, e: 10.5, ps: 9.5, pe: 10, midi: 52, semis: -5 }, ...extra });
const profile = {
  skills: [{ key: 'pitch', score: 43 }, { key: 'leaps', score: 31 }, { key: 'attack', score: 35 }, { key: 'steady', score: 59 }, { key: 'edges', score: 36 }],
  plan: [
    { kind: 'warmup', minutes: 2, title: 'w' },
    { kind: 'song', song_id: 'c', shift: 2 }, // not ready: never picked
    { kind: 'loop', song_id: 'a', line: 3, text: 'LYRIC', speed: '0.9', spot: { kind: 'jump', s: 20, e: 20.6, ps: 19.6, pe: 20, midi: 50, semis: -4 } },
  ],
};
const calm = { today_min: 0, week_min: 20, last_week_min: 40 };
const base = { profile, sessions: [], settings: { vocal_range: { low: 46, high: 71 } }, songs, voiceload: calm,
  spots: [spot('s1', 'b'), spot('s2', 'a'), spot('s3', 'b'), spot('s4', 'a'), spot('s5', 'c')], high: { songs: { a: { current: 3, status: 'offer' } } } };
const kinds = (p) => p.steps.map((s) => s.kind === 'drill' ? s.drill : s.kind);

ok('weekday pairing: Monday is Land the jump + Clean starts, Wednesday jump + long note', () => {
  const mon = buildPlan({ ...base, date: day(21) });
  assert.equal(mon.day, 'Monday');
  assert.deepEqual(kinds(mon), ['siren', 'jumps', 'onsets', 'spot', 'spot', 'spot', 'song', 'blind', 'summary']);
  assert.deepEqual(kinds(buildPlan({ ...base, date: day(23) })).slice(0, 3), ['siren', 'jumps', 'held']);
  assert.ok(mon.steps.filter((s) => s.kind !== 'summary').every((s) => s.block === (['drill'].includes(s.kind) ? 'A' : 'B')));
  assert.equal(mon.minutes, mon.minutesA + mon.minutesB);
});

ok('the song step loops the plan’s spot with Fade the line, at the song’s key-ladder rung; never lyrics', () => {
  const p = buildPlan({ ...base, date: day(21) });
  const song = p.steps.find((s) => s.kind === 'song'), blind = p.steps.find((s) => s.kind === 'blind');
  assert.equal(song.song_id, 'a'); assert.equal(song.shift, 3); assert.equal(blind.shift, 3);
  assert.equal(blind.minutes, 3);
  assert.ok(!JSON.stringify(p).includes('LYRIC'), 'no lyric snippet kept in the plan');
  const tg = stepTarget(song, songs);
  assert.equal(tg.hash, '#/sing/a');
  assert.equal(tg.session['pitchline.view'], 'fade');
  assert.equal(tg.session['pitchline.shift'], '3');
  assert.ok(JSON.parse(tg.session['pitchline.loopSpan']).focus);
  const bt = stepTarget(blind, songs);
  assert.equal(bt.session['pitchline.view'], 'blind');
  assert.equal(bt.session['pitchline.loopSpan'], undefined, 'a full run, no loop');
  const st = stepTarget(p.steps.find((s) => s.kind === 'spot'), songs);
  assert.ok(JSON.parse(st.session['pitchline.loopSpan']).deck, 'deck spots report their result');
  assert.deepEqual(stepTarget(p.steps[1]), { hash: '#/coach/jumps', session: { 'pitchline.coachStart': 'jumps' } });
});

ok('spots of songs that aren’t ready are left out; at most 3', () => {
  const p = buildPlan({ ...base, date: day(21) });
  assert.deepEqual(p.steps.filter((s) => s.kind === 'spot').map((s) => s.spot.id), ['s1', 's2', 's3']);
});

ok('a heavy week makes a lighter plan: one drill, one spot, no full run', () => {
  assert.equal(heavyLoad({ today_min: 0, week_min: 100, last_week_min: 40 }), true);
  assert.equal(heavyLoad({ today_min: 45, week_min: 45, last_week_min: 100 }), true);
  assert.equal(heavyLoad(calm), false);
  const p = buildPlan({ ...base, voiceload: { today_min: 0, week_min: 100, last_week_min: 40 }, date: day(21) });
  assert.equal(p.light, true);
  assert.deepEqual(kinds(p), ['siren', 'jumps', 'spot', 'song', 'summary']);
  assert.ok(p.minutes < buildPlan({ ...base, date: day(21) }).minutes);
});

ok('no spots due: the song still comes from the plan', () => {
  const p = buildPlan({ ...base, spots: [], date: day(21) });
  assert.deepEqual(kinds(p), ['siren', 'jumps', 'onsets', 'song', 'blind', 'summary']);
});

ok('no songs: Block A only, then the summary', () => {
  const p = buildPlan({ ...base, songs: [], profile: { ...profile, plan: [] }, date: day(21) });
  assert.deepEqual(kinds(p), ['siren', 'jumps', 'onsets', 'summary']);
  assert.equal(p.minutesB, 1);
});

ok('no profile at all: still a warm-up and two drills', () => {
  const p = buildPlan({ songs: [], date: day(22) });
  assert.deepEqual(kinds(p), ['siren', 'held', 'edge', 'summary']);
});

ok('Saturday: warm-up, yesterday’s spot cold, two blind runs; Sunday: rest', () => {
  const sat = buildPlan({ ...base, spots: [spot('s1', 'b'), spot('s2', 'a', { yesterday: true })], date: day(19) });
  assert.deepEqual(kinds(sat), ['siren', 'spot', 'blind', 'blind', 'summary']);
  assert.equal(sat.steps[1].spot.id, 's2');
  const sun = buildPlan({ ...base, date: day(20) });
  assert.equal(sun.rest, true);
  assert.deepEqual(kinds(sun), ['siren', 'summary']);
});

ok('a song without a loop in the plan uses its worst deck spot', () => {
  const p = buildPlan({ ...base, profile: { ...profile, plan: [{ kind: 'song', song_id: 'b' }] }, date: day(21) });
  const song = p.steps.find((s) => s.kind === 'song');
  assert.equal(song.song_id, 'b'); assert.equal(song.spot.s, 10); assert.equal(song.shift, 0);
});

// ---- the state machine ----
const mon = buildPlan({ ...base, date: day(21) });

ok('advance and skip walk the steps; a whole session breaks between the parts', () => {
  let st = newSession(mon, { date: '2026-12-21', startMin: 3 });
  assert.equal(st.status, 'running'); assert.equal(currentStep(st).drill, 'siren');
  st = advance(st, { done: true });
  st = skip(st);
  assert.equal(st.out[1].skipped, true);
  st = advance(st);
  assert.equal(st.status, 'break', 'after the last Block A step');
  assert.equal(currentStep(st), null);
  st = resume(st);
  assert.equal(currentStep(st).kind, 'spot');
  for (let i = 0; i < 5; i++) st = advance(st);
  assert.equal(st.status, 'done');
  assert.equal(st.steps[st.idx].kind, 'summary');
  assert.equal(advance(st), st, 'nothing moves once done');
});

ok('outcomes: a drill save advances; a passed spot advances; a missed spot is kept without moving', () => {
  let st = newSession(mon, { date: '2026-12-21' });
  st = record(st, { kind: 'drill', drill: 'siren', landed: 0, reps: 5 });
  assert.equal(st.idx, 1);
  assert.equal(record(st, { kind: 'drill', drill: 'held', landed: 3, reps: 5 }), st, 'not this step: ignored');
  st = record(st, { kind: 'drill', drill: 'jumps', landed: 6, reps: 8 });
  st = record(st, { kind: 'drill', drill: 'onsets', landed: 4, reps: 6 });
  assert.equal(st.status, 'break');
  st = resume(st);
  const s1 = currentStep(st).spot.id;
  const missed = record(st, { kind: 'spot', id: s1, passed: false });
  assert.equal(missed.idx, st.idx); assert.equal(missed.out[st.idx].passed, false);
  st = advance(missed); // you pressed Next
  st = record(st, { kind: 'spot', id: currentStep(st).spot.id, passed: true });
  assert.equal(st.out[4].passed, true);
  st = skip(st);
  // a loop take of the song finishes the Fade step; a later loop take doesn't count as the blind run
  st = record(st, { kind: 'take', song_id: 'a', mode: 'loop', overall: 61 });
  assert.equal(currentStep(st).kind, 'blind');
  assert.equal(record(st, { kind: 'take', song_id: 'a', mode: 'loop', overall: 50 }).idx, st.idx);
  st = record(st, { kind: 'take', song_id: 'a', mode: 'full', overall: 66, feedback: 'blind', id: 't9' });
  assert.equal(st.status, 'done');
  const sum = summarize(st, { voiceMin: 17.6, seen: 70, tomorrow: WEEK[2] });
  assert.equal(sum.landed, 10); assert.equal(sum.reps, 14); assert.equal(sum.drills, 2, 'the warm-up isn’t a scored drill');
  assert.equal(sum.spots, 2); assert.equal(sum.passed, 1);
  assert.equal(sum.blind, 66); assert.equal(sum.seen, 70);
  assert.match(sum.lines[0], /18 minutes/);
  assert.match(sum.next, /spot that didn’t land/);
  assert.ok(!/LYRIC/.test(JSON.stringify(sum)));
});

ok('summary: a blind run well below the seen score suggests Fade the line again; otherwise tomorrow’s pairing', () => {
  let st = newSession(mon, { date: '2026-12-21', part: 'B' });
  assert.equal(currentStep(st).kind, 'spot');
  assert.ok(st.steps.every((s) => s.block === 'B'));
  while (currentStep(st)?.kind !== 'blind') st = skip(st);
  st = record(st, { kind: 'take', song_id: 'a', mode: 'full', overall: 52, feedback: 'blind' });
  assert.match(summarize(st, { seen: 70 }).next, /Fade the line/);
  const good = summarize(st, { seen: 50, tomorrow: WEEK[2] });
  assert.match(good.next, /Tuesday: Steady long note and Top of your range/);
  assert.match(good.lines.join(' '), /52, against 50/);
  assert.match(summarize(st, { tomorrow: WEEK[0] }).next, /rest day/);
});

ok('part 1 alone ends at the summary without a break', () => {
  let st = newSession(mon, { date: '2026-12-21', part: 'A' });
  assert.deepEqual(st.steps.map((s) => s.kind), ['drill', 'drill', 'drill', 'summary']);
  st = advance(advance(advance(st)));
  assert.equal(st.status, 'done');
});

ok('end stops early; the summary still adds up what was done', () => {
  let st = newSession(mon, { date: '2026-12-21' });
  st = record(st, { kind: 'drill', drill: 'siren', landed: 0, reps: 5 });
  st = endSession(st, 123);
  assert.equal(st.status, 'ended'); assert.equal(st.ended, 123);
  assert.equal(record(st, { kind: 'drill', drill: 'jumps', landed: 1, reps: 2 }), st, 'nothing records after the end');
  assert.match(summarize(st, {}).lines[0], /Nothing was sung/);
  assert.match(summarize(st, { voiceMin: 0.2 }).lines[0], /less than a minute/);
});

// a tiny localStorage
function store() {
  const m = new Map();
  return { get length() { return m.size; }, key: (i) => [...m.keys()][i] ?? null, getItem: (k) => m.has(k) ? m.get(k) : null,
    setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k), m };
}

ok('resume after a reload: the state comes back from storage for the same date', () => {
  const ls = store();
  let st = advance(newSession(mon, { date: '2026-12-21' }), { done: true });
  saveSession(ls, st);
  const back = loadSession(ls, '2026-12-21');
  assert.deepEqual(back, JSON.parse(JSON.stringify(st)));
  assert.equal(currentStep(back).drill, 'jumps');
});

ok('date rollover: yesterday’s session is cleared and today starts fresh', () => {
  const ls = store();
  saveSession(ls, newSession(mon, { date: '2026-12-21' }));
  ls.setItem('pitchline.other', 'keep');
  assert.equal(loadSession(ls, '2026-12-22'), null);
  assert.equal(ls.getItem('pitchline.session.2026-12-21'), null, 'pruned');
  assert.equal(ls.getItem('pitchline.other'), 'keep');
  ls.setItem('pitchline.session.2026-12-22', '{not json');
  assert.equal(loadSession(ls, '2026-12-22'), null, 'a broken entry is ignored');
  assert.match(localDate(day(5)), /^2026-12-05$/);
});

console.log(`session: ${n} passed`);
