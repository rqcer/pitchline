// The high-note plan's words and geometry (web/js/highnotes.js). node tests/highnotes.test.mjs
import assert from 'node:assert/strict';
import { edgeLine, ladderOffer, ladderRow, ladderRows, offerChipText, passaggioLine, shiftLine, spareChip, stripBars } from '../web/js/highnotes.js';

let passed = 0;
const test = (label, fn) => {
  try { fn(); passed++; console.log(`  ok  ${label}`); } catch (e) { console.error(`  FAIL ${label}\n       ${e.stack}`); process.exitCode = 1; }
};

const row = (midi, name, inTune, extra = {}) => ({ midi, name, frames: 500, notes: 20, inTune, steady: null, held: 0, meets: inTune >= 60, zone: 'comfort', ...extra });

test('strip bars: height is the in-tune share, thin rows are faint', () => {
  const bars = stripBars([row(58, 'A#3', 5, { zone: 'thin', frames: 8, notes: 1 }), row(60, 'C4', 72), row(61, 'C#4', 50, { zone: 'thin', frames: 10, notes: 1 }), row(62, 'D4', 41, { zone: 'edge' }),
    { midi: 63, name: 'D#4', zone: 'none', inTune: null, frames: 0, notes: 0 }, row(64, 'E4', 30, { zone: 'edge' }), row(70, 'A#4', 10, { zone: 'thin', frames: 20, notes: 1 })]);
  assert.deepEqual(bars.map((b) => b.label), ['C4', 'C#4', 'D4', 'D#4', 'E4']);  // stray ends trimmed, the middle kept
  assert.equal(bars[0].height, 72);
  assert.equal(bars[2].zone, 'edge');
  assert.ok(bars[1].faint && bars[3].faint);
  assert.equal(bars[3].height, 0);
  assert.match(bars[0].title, /C4: in tune 72%/);
  assert.match(bars[1].title, /Too little singing/);
  assert.match(bars[3].title, /not sung yet/);
  assert.deepEqual(stripBars([row(60, 'C4', 5, { zone: 'thin' })]), []);
  assert.deepEqual(stripBars(null), []);
});

test('steadiness appears in the tooltip only when measured', () => {
  assert.doesNotMatch(stripBars([row(60, 'C4', 70)])[0].title, /steady/);
  assert.match(stripBars([row(60, 'C4', 70, { steady: 64, held: 12 })])[0].title, /steady 64% \(12\)/);
});

test('edge line names the comfortable run, or asks for more singing', () => {
  assert.match(edgeLine({ strip: { comfort: [45, 61] } }), /A2 up to C#4/);
  assert.match(edgeLine({ strip: { comfort: null } }), /more songs/);
  assert.match(edgeLine(null), /more songs/);
});

test('shift line is the engine text, or nothing', () => {
  assert.equal(shiftLine({ shift: { text: 'hello' } }), 'hello');
  assert.equal(shiftLine({ shift: null }), null);
  assert.equal(shiftLine(undefined), null);
});

test('spare chip: to spare, right at, and over', () => {
  assert.equal(spareChip({ spare: 3, topNote: 'G3' }).text, '3 semitones to spare');
  assert.equal(spareChip({ spare: 1 }).text, '1 semitone to spare');
  assert.equal(spareChip({ spare: 0 }).kind, 'tight');
  assert.equal(spareChip({ spare: -2 }).text, '2 semitones over');
  assert.equal(spareChip({ spare: -2 }).kind, 'over');
  assert.equal(spareChip({ spare: null }), null);
  assert.equal(spareChip(null), null);
});

test('the offer shows only on the rung it is for', () => {
  const l = { status: 'offer', current: 3, offer: { shift: 4, from: 3, step: 1 } };
  assert.deepEqual(ladderOffer(l, 3), l.offer);
  assert.equal(ladderOffer(l, 4), null);   // already took it
  assert.equal(ladderOffer(l, 0), null);   // singing it somewhere else
  assert.equal(ladderOffer({ ...l, status: 'wait' }, 3), null);
  assert.equal(ladderOffer(null, 3), null);
  assert.match(offerChipText(l.offer), /Ready for \+4\?/);
  assert.match(offerChipText({ shift: -2 }), /Ready for -2\?/);
});

test('ladder rows: offers, waits, capped, building; quiet otherwise', () => {
  assert.equal(ladderRow({ status: 'offer', offer: { shift: 3 }, text: 't' }, 'S').text, 'Ready to step to +3');
  assert.equal(ladderRow({ status: 'wait', text: 't' }, 'S').kind, 'wait');
  assert.equal(ladderRow({ status: 'capped', text: 't' }, 'S').kind, 'capped');
  assert.equal(ladderRow({ status: 'not-yet', text: 't' }, 'S').kind, 'not-yet');
  assert.equal(ladderRow({ status: 'need-takes' }, 'S'), null);
  assert.equal(ladderRow({ status: 'original' }, 'S'), null);
  assert.equal(ladderRow(null, 'S'), null);
});

test('shift bar is marked; ladder rows sorted and capped', () => {
  const bars = stripBars([row(60, 'C4', 72), row(62, 'D4', 41, { zone: 'edge' }), row(63, 'D#4', 30, { zone: 'edge' })], 62);
  assert.deepEqual(bars.map((b) => b.shift), [false, true, false]);
  const ls = { a: { song_id: 'a', status: 'not-yet', text: 't' }, b: { song_id: 'b', status: 'offer', offer: { shift: 2 }, text: 't' },
    c: { song_id: 'c', status: 'need-takes' }, d: { song_id: 'd', status: 'wait', text: 't' } };
  assert.deepEqual(ladderRows(ls, (id) => id.toUpperCase()).map((r) => r.title), ['B', 'D', 'A']);
  assert.equal(ladderRows(ls, (id) => id, 1).length, 1);
  assert.deepEqual(ladderRows(null, (id) => id), []);
});

test('passaggio line', () => {
  const t = passaggioLine({ title: 'A Song', shift: 3, octave: -1, notes: 9 });
  assert.match(t, /A Song in \+3, an octave lower: 9 notes cross E4–F♯4/);
  assert.match(passaggioLine({ title: 'X', shift: 0, octave: 0, notes: 1 }), /X in the original key: one note crosses/);
  assert.equal(passaggioLine(null), null);
});

console.log(`${passed} passed`);
