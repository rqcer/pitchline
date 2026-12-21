// Word-by-word lyrics (web/js/karaoke.js): word times, what lights up when, and the panel's DOM work.
//   node tests/karaoke.test.mjs [songs dir]   (optional: checks every analysis.json found there too)

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { buildSongModel } from '../web/js/analysis.js';
import { LEAD, LINGER, LyricsView, PRE, lyricsAt, lyricsPlan, syllables, tokenize, wordAt, wordTimes } from '../web/js/karaoke.js';

let passed = 0;
const test = (label, fn) => {
  try { fn(); passed++; console.log(`  ok  ${label}`); } catch (e) { console.error(`  FAIL ${label}\n       ${e.message}`); process.exitCode = 1; }
};
const near = (a, b, tol = 1e-6, msg = '') => assert.ok(Math.abs(a - b) <= tol, `${msg} ${a} vs ${b}`);
const monotonic = (ws) => {
  for (let k = 0; k < ws.length; k++) {
    assert.ok(Number.isFinite(ws[k].t) && Number.isFinite(ws[k].e), `word ${k} not finite`);
    assert.ok(ws[k].e >= ws[k].t, `word ${k} ends before it starts`);
    if (k) assert.ok(ws[k].t >= ws[k - 1].t, `word ${k} starts before word ${k - 1}`);
    if (k) assert.ok(ws[k - 1].e <= ws[k].t + 1e-9, `word ${k - 1} runs into word ${k}`);
  }
};
const notesOver = (spans) => spans.map(([s, e]) => ({ s, e, p: 60, n: 60 }));

console.log('karaoke');

test('syllables: common words', () => {
  const want = { love: 1, time: 1, beautiful: 3, going: 2, tonight: 2, everything: 3, little: 2, places: 2,
    wanted: 2, loved: 1, the: 1, yeah: 1, lion: 2, nation: 2, baby: 2, together: 3, 'don’t': 1, 'oh-oh-oh': 3 };
  for (const [w, n] of Object.entries(want)) assert.equal(syllables(w), n, w);
  assert.equal(syllables('—'), 0);
});

test('tokens: one per whitespace-separated piece, brackets and punctuation flagged', () => {
  const toks = tokenize('  one, two (three four) - five!  ');
  assert.deepEqual(toks.map((x) => x.text), ['one,', 'two', '(three', 'four)', '-', 'five!']);
  assert.deepEqual(toks.map((x) => x.br), [false, false, true, true, false, false]);
  assert.deepEqual(toks.map((x) => x.word), [true, true, true, true, false, true]);
  assert.equal(tokenize('[la la] la')[2].br, false);
});

test('estimate without notes: spread over the line by syllables, last word held', () => {
  const ws = wordTimes({ t: 10, end: 13, text: 'one two three four' }, [], 20);
  assert.equal(ws.length, 4);
  monotonic(ws);
  near(ws[0].t, 10);
  near(ws[3].e, 13, 1e-6, 'last word ends with the line');
  assert.ok(ws.every((w) => w.est && w.soft));
  // equal one-syllable words, the last held one syllable more: 1 : 1 : 1 : 2
  near(ws[1].t - ws[0].t, 0.6, 1e-6);
  near(ws[3].e - ws[3].t, 1.2, 1e-6);
});

test('estimate without notes: a line whose end ran on is cut to a speaking pace', () => {
  const ws = wordTimes({ t: 0, end: 12, text: 'one two' }, [], 12.1);
  assert.ok(ws[1].e <= 0 + 1.2 + 0.6 * 2 + 1e-9, `ends at ${ws[1].e}`);
});

test('estimate with notes: words stay inside the melody of the line', () => {
  // Line timed 10..16 (end not heard), but the singing stops at 12.
  const notes = notesOver([[9, 9.6], [10.05, 10.5], [10.6, 11.2], [11.3, 12.0], [17, 18]]);
  const ws = wordTimes({ t: 10, end: 16, text: 'one two three four' }, notes, 16.1);
  monotonic(ws);
  near(ws[0].t, 10);
  near(ws[3].e, 12.25, 1e-6, 'last word ends just after the last note');
});

test('estimate: punctuation takes no time, bracketed backing words take half', () => {
  const ws = wordTimes({ t: 0, end: 4, text: 'one , two (three) four' }, [], 10);
  assert.equal(ws.length, 5);
  monotonic(ws);
  near(ws[1].e - ws[1].t, 0, 1e-9, 'comma');
  near((ws[3].e - ws[3].t) * 2, ws[0].e - ws[0].t, 1e-6, 'bracketed word');
});

test('one-token lines and empty lines', () => {
  const ws = wordTimes({ t: 5, end: 6, text: 'Hey' }, [], 9);
  assert.equal(ws.length, 1);
  near(ws[0].t, 5);
  near(ws[0].e, 6);
  assert.deepEqual(wordTimes({ t: 5, end: 6, text: '   ' }, [], 9), []);
  assert.deepEqual(wordAt([], 5), { i: -1, frac: 0 });
});

test('given word times are used as given (ends trimmed to the next start)', () => {
  const words = [{ t: 10.1, e: 10.5, c: 0.9 }, { t: 10.4, e: 11, c: 0.3 }, { t: 11.5, e: 12.2 }];
  const ws = wordTimes({ t: 10, end: 12.5, text: 'one two three', words }, [], 14);
  assert.deepEqual(ws.map((w) => [w.t, w.e]), [[10.1, 10.4], [10.4, 11], [11.5, 12.2]]);
  assert.deepEqual(ws.map((w) => !!w.est), [false, false, false]);
  assert.deepEqual(ws.map((w) => w.soft), [false, true, false]);
});

test('given word times: bad entries are estimated between good neighbours', () => {
  const words = [
    { t: 20.0, e: 20.4 },
    { t: NaN, e: 21 },          // not a number
    { t: 21.0, e: 20.5 },       // ends before it starts
    { t: 21.2, e: 21.6 },
    { t: 95, e: 96 },           // far outside the line
    { t: 21.9, e: 22.3 },
    null,                       // missing
    { t: 21.8, e: 22.6 },       // goes backwards
    { t: 23.0, e: 23.5 },
  ];
  const ws = wordTimes({ t: 20, end: 24, text: 'a b c d e f g h i', words }, [], 26);
  assert.equal(ws.length, 9);
  monotonic(ws);
  for (const k of [0, 3, 5, 8]) near(ws[k].t, words[k].t, 1e-9, `kept word ${k}`);
  for (const k of [1, 2, 4, 6, 7]) assert.ok(ws[k].est, `word ${k} estimated`);
  assert.ok(ws[1].t >= 20.4 - 1e-9 && ws[2].e <= 21.2 + 1e-9, 'words 1-2 sit between words 0 and 3');
  assert.ok(ws[4].t >= 21.6 - 1e-9 && ws[4].e <= 21.9 + 1e-9, 'word 4 sits between words 3 and 5');
  assert.ok(ws[6].t >= 22.3 - 1e-9 && ws[7].e <= 23 + 1e-9, 'words 6-7 sit between words 5 and 8');
});

test('given word times slightly outside the line are kept; far outside are not', () => {
  const words = [{ t: 9.6, e: 10.2 }, { t: 10.3, e: 11 }, { t: 12.8, e: 13.4 }];
  const ws = wordTimes({ t: 10, end: 12.5, text: 'one two three', words }, [], 30);
  assert.deepEqual(ws.map((w) => w.t), [9.6, 10.3, 12.8]);
  const far = wordTimes({ t: 10, end: 12.5, text: 'one two three', words: [{ t: 2, e: 3 }, ...words.slice(1)] }, [], 30);
  assert.ok(far[0].est && far[0].t <= far[1].t, 'a word 8 s early is estimated');
});

test('given word times of the wrong count are ignored', () => {
  const ws = wordTimes({ t: 0, end: 3, text: 'one two three', words: [{ t: 0, e: 1 }, { t: 1, e: 2 }] }, [], 5);
  assert.ok(ws.every((w) => w.est));
  monotonic(ws);
});

test('a word that is the only given one anchors the estimate around it', () => {
  const words = [null, null, { t: 12, e: 12.5 }, null];
  const ws = wordTimes({ t: 10, end: 14, text: 'one two three four', words }, [], 20);
  monotonic(ws);
  near(ws[2].t, 12);
  assert.ok(ws[0].t >= 10 - 1e-9 && ws[1].e <= 12 + 1e-9 && ws[3].t >= 12.5 - 1e-9);
});

test('word state: current word and fill, any order of times (seeking back)', () => {
  const ws = [{ t: 1, e: 1.5 }, { t: 1.5, e: 2 }, { t: 2.5, e: 3.5 }];
  const at = (t) => wordAt(ws, t);
  const seq = [0.5, 1.25, 1.5, 1.99, 2.2, 3, 4, 3, 1.25, 0.2, 2.75];
  const states = seq.map(at);
  assert.deepEqual(states[0], { i: -1, frac: 0 });
  assert.deepEqual(states[1], { i: 0, frac: 0.5 });
  assert.equal(states[2].i, 1);
  near(states[2].frac, 0);
  assert.equal(states[4].i, 1, 'in the rest after word 1, word 1 stays current');
  near(states[4].frac, 1);
  near(states[5].frac, 0.5);
  assert.deepEqual(states[6], { i: 2, frac: 1 });
  assert.deepEqual(states[7], states[5], 'seeking back gives the same state as getting there forwards');
  assert.deepEqual(states[8], states[1]);
  assert.deepEqual(states[9], { i: -1, frac: 0 });
  assert.equal(states[10].i, 2);
});

test('word state: zero-length words (punctuation) count as sung at once', () => {
  const ws = [{ t: 1, e: 2 }, { t: 2, e: 2 }, { t: 2, e: 3 }];
  assert.equal(wordAt(ws, 2).i, 2);
  assert.deepEqual(wordAt([{ t: 1, e: 1 }], 1), { i: 0, frac: 1 });
});

// Three lines: 10..12, then 12.3..14 right after, then a long rest until 30..31.
const LINES = [
  { t: 10, end: 12, text: 'one two three' },
  { t: 12.3, end: 14, text: 'four five' },
  { t: 30, end: 31, text: 'six' },
];
const timesOf = (lines) => lines.map((ln, k) => wordTimes(ln, [], lines[k + 1]?.t ?? Infinity));

test('panel plan: lines show ahead of their first word, never before the last one is done', () => {
  const times = timesOf(LINES);
  const plan = lyricsPlan(LINES, times);
  near(plan[0].show, 10 - LEAD);
  near(plan[1].show, 12.3 - PRE, 1e-9, 'a line right after another takes over just before it starts');
  near(plan[2].show, 30 - LEAD);
  near(plan[1].hide, 14 + LINGER, 1e-9, 'a finished line clears before a long rest');
  for (let k = 1; k < plan.length; k++) assert.ok(plan[k].show >= plan[k - 1].show);
});

test('panel state over time, and the same states when seeking back', () => {
  const times = timesOf(LINES);
  const plan = lyricsPlan(LINES, times);
  const at = (t) => lyricsAt(plan, times, t);
  const s0 = at(3);
  assert.equal(s0.cur, -1);
  assert.equal(s0.next, 0, 'the first line previews during the intro');
  assert.ok(s0.wait > 0 && s0.wait < 1, 'with a countdown');
  const s1 = at(8);
  assert.equal(s1.cur, 0, 'shown unlit before it starts');
  assert.equal(s1.word.i, -1);
  assert.equal(s1.next, 1);
  const s2 = at(10.3); // words at 10, 10.5 and 11 (the last held)
  assert.equal(s2.cur, 0);
  assert.equal(s2.word.i, 0);
  assert.equal(at(10.5).word.i, 1);
  assert.equal(at(12.25).cur, 1);
  const s3 = at(15);
  assert.equal(s3.cur, 1, 'stays lit a moment after its last word');
  assert.deepEqual(s3.word, { i: 1, frac: 1 });
  const s4 = at(20);
  assert.equal(s4.cur, -1);
  assert.equal(s4.next, 2);
  assert.ok(s4.wait > 0 && s4.wait < 1);
  assert.equal(at(29).cur, 2);
  assert.deepEqual(at(40), { cur: -1, next: -1, word: null, wait: null }, 'nothing after the last line');
  const ts = [3, 8, 10.3, 10.5, 12.25, 15, 20, 29, 40];
  const fwd = ts.map(at), back = [...ts].reverse().map(at).reverse();
  assert.deepEqual(back, fwd);
});

test('panel plan: a pause too short to count down keeps the finished line up (no blank flash)', () => {
  const lines = [{ t: 10, end: 12, text: 'one two three' }, { t: 17.6, end: 19, text: 'four' }];
  const times = timesOf(lines);
  const plan = lyricsPlan(lines, times);
  near(plan[1].show, 17.6 - LEAD);
  near(plan[0].hide, plan[1].show, 1e-9);
  assert.equal(lyricsAt(plan, times, 14.5).cur, 0);
  assert.equal(lyricsAt(plan, times, 15.2).cur, 1);
});

test('real word times decide when a line shows and finishes', () => {
  const lines = [{ t: 10, end: 12, text: 'one two', words: [{ t: 9.7, e: 10.4 }, { t: 10.4, e: 11.1 }] },
    { t: 11.5, end: 13, text: 'three', words: [{ t: 11.6, e: 12.4 }] }];
  const times = timesOf(lines);
  const plan = lyricsPlan(lines, times);
  near(plan[0].start, 9.7);
  near(plan[0].done, 11.1);
  assert.equal(lyricsAt(plan, times, 9.8).word.i, 0, 'a word sung just before the line time still lights');
});

// ---------- the panel's DOM work, on a tiny fake DOM ----------

let styleWrites = 0, created = 0;
class FakeClassList {
  constructor() { this.s = new Set(); }
  add(...c) { c.forEach((x) => this.s.add(x)); }
  remove(...c) { c.forEach((x) => this.s.delete(x)); }
  toggle(c, force) { const on = force ?? !this.s.has(c); if (on) this.s.add(c); else this.s.delete(c); return on; }
  contains(c) { return this.s.has(c); }
  replace(a, b) { if (!this.s.has(a)) return false; this.s.delete(a); this.s.add(b); return true; }
}
class FakeEl {
  constructor(tag) {
    created++;
    this.tag = tag;
    this.children = [];
    this.classList = new FakeClassList();
    const props = {};
    this.style = { props, setProperty: (k, v) => { props[k] = v; styleWrites++; } };
    this.height = 30;
  }
  set className(v) { this.classList.s = new Set(String(v).split(/\s+/).filter(Boolean)); }
  get className() { return [...this.classList.s].join(' '); }
  append(...xs) { this.children.push(...xs); }
  replaceChildren(...xs) { this.children = xs; }
  set textContent(v) { this.children = [String(v)]; }
  get textContent() { return this.children.map((c) => (typeof c === 'string' ? c : c.textContent)).join(''); }
  setAttribute() {}
  get offsetHeight() { return this.height; }
  get clientHeight() { return 56; }
}
globalThis.document = { createElement: (tag) => new FakeEl(tag) };

function fakeSong(lines) {
  const analysis = { hop: 0.01, duration: 40, ref: { cents: new Array(4000).fill(0), conf: [], rms: [] }, notes: [], lines };
  return buildSongModel(analysis, 0);
}
const spans = (cur) => cur.children[0]?.children?.filter((c) => typeof c !== 'string') || [];
const fills = (cur) => spans(cur).map((s) => Number(s.style.props['--wp'] ?? 0));

test('panel: spans built once per line; a frame writes at most the current word', () => {
  const cur = new FakeEl('div'), next = new FakeEl('div');
  const view = new LyricsView(cur, next);
  const song = fakeSong(LINES);
  view.render(song, 10.4);
  assert.equal(cur.textContent, 'one two three');
  assert.equal(next.textContent, 'four five');
  assert.ok(cur.classList.contains('karaoke'));
  const builds = created;
  let maxWrites = 0;
  for (let t = 10.4; t < 11.9; t += 1 / 60) {
    styleWrites = 0;
    view.render(song, t);
    maxWrites = Math.max(maxWrites, styleWrites);
  }
  assert.equal(created, builds, 'no DOM built while the line plays');
  assert.ok(maxWrites <= 2, `up to ${maxWrites} style writes in a frame`);
  styleWrites = 0;
  view.render(song, 11.0);
  view.render(song, 11.0);
  assert.ok(styleWrites <= 1, 'a paused frame writes nothing new');
});

test('panel: sung words lit, current word part-filled, words to come dim; seeking back resets', () => {
  const cur = new FakeEl('div'), next = new FakeEl('div');
  const view = new LyricsView(cur, next);
  const song = fakeSong(LINES);
  view.render(song, 10);
  const ws = view.times[0];
  const mid = (ws[1].t + ws[1].e) / 2 - 0.03; // the view lights words a frame early
  view.render(song, ws[2].t + 0.05);
  view.render(song, mid);
  const f = fills(cur);
  assert.equal(f[0], 1);
  assert.ok(f[1] > 0.3 && f[1] < 0.7, `fill ${f[1]}`);
  assert.equal(f[2], 0, 'the word after the current one is dim again after seeking back');
  assert.ok(spans(cur)[1].classList.contains('now'));
  assert.ok(!spans(cur)[2].classList.contains('now'));
  view.render(song, 5);
  assert.equal(cur.textContent, '', 'intro: no line yet');
  assert.equal(cur.children[0].className, 'kl-dots');
});

test('panel: ad-libs and bracketed words never light up', () => {
  const cur = new FakeEl('div'), next = new FakeEl('div');
  const view = new LyricsView(cur, next);
  const song = fakeSong([{ t: 10, end: 12, text: 'one (two) three' }, { t: 13, end: 14, text: '(Yeah)' }]);
  view.render(song, 11.99);
  assert.deepEqual(fills(cur).map((v) => v > 0), [true, false, true]);
  assert.ok(spans(cur)[1].classList.contains('kw-bg'));
  view.render(song, 13.5);
  assert.ok(cur.classList.contains('adlib'));
  assert.deepEqual(fills(cur), [0]);
  assert.ok(!spans(cur)[0].classList.contains('now'));
});

test('panel: a new song model (key change, edited lyrics) is picked up; no lyrics shows a hint', () => {
  const cur = new FakeEl('div'), next = new FakeEl('div');
  const view = new LyricsView(cur, next);
  const song = fakeSong(LINES);
  view.render(song, 10.5);
  const edited = fakeSong([{ ...LINES[0], text: 'uno dos tres' }, ...LINES.slice(1)]);
  view.render(edited, 10.5);
  assert.equal(cur.textContent, 'uno dos tres');
  const none = fakeSong([]);
  view.render(none, 1);
  assert.equal(cur.textContent, '');
  assert.match(next.textContent, /No synced lyrics/);
});

test('panel: a line too tall for the box gets smaller type', () => {
  const cur = new FakeEl('div'), next = new FakeEl('div');
  const view = new LyricsView(cur, next);
  const realCreate = globalThis.document.createElement;
  globalThis.document.createElement = (tag) => { const el = realCreate(tag); if (tag === 'div') el.height = 120; return el; };
  try {
    view.render(fakeSong(LINES), 10.5);
  } finally {
    globalThis.document.createElement = realCreate;
  }
  assert.ok(cur.classList.contains('kl-longer'));
});

// ---------- the real songs' analyses, when given ----------

const songsDir = process.argv[2];
if (songsDir && fs.existsSync(songsDir)) {
  test(`every line of the songs in ${songsDir}: word times finite, in order and near their line`, () => {
    let lines = 0, words = 0;
    for (const id of fs.readdirSync(songsDir)) {
      const file = path.join(songsDir, id, 'analysis.json');
      if (!fs.existsSync(file)) continue;
      const song = buildSongModel(JSON.parse(fs.readFileSync(file, 'utf8')), 0);
      if (!song.hasLyrics) continue;
      const times = song.lines.map((ln, k) => wordTimes(ln, song.notes, song.lines[k + 1]?.t ?? Infinity));
      times.forEach((ws, k) => {
        const ln = song.lines[k];
        assert.equal(ws.length, tokenize(ln.text).length, `${id} line ${k}`);
        monotonic(ws);
        assert.ok(ws[0].t >= ln.t - 1.01 && ws.at(-1).e <= Math.max(ln.end ?? 0, song.lines[k + 1]?.t ?? ln.t + 30) + 1.01, `${id} line ${k} span`);
        lines++;
        words += ws.length;
      });
      const plan = lyricsPlan(song.lines, times);
      for (let t = 0; t < song.duration; t += 0.05) {
        const st = lyricsAt(plan, times, t);
        if (st.cur >= 0) assert.ok(st.word.i < times[st.cur].length);
      }
    }
    assert.ok(lines > 0, 'no songs found');
    console.log(`       (${lines} lines, ${words} words)`);
  });
}

console.log(`${passed} passed`);
