// Word-by-word lyrics: when each word of a line is sung, and what to light up at a given moment.
//
// A lyric line from the analysis is {t, end, text, words?: [{t, e, c?}]}, with one `words` entry per
// whitespace-separated token of `text`. Lines without word times (songs analysed before word
// timing, or words the aligner couldn't place) get an estimate from the melody instead: a note
// start is roughly a syllable start, so the line's syllables are laid onto its notes.

// ---------- tokens and syllables ----------

const LETTER = /[\p{L}\p{N}]/u;
const CJK = /[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]/gu;
// Common lyric words the rules below get wrong.
const SYLLABLES = { every: 2, maybe: 2, quiet: 2, create: 2, idea: 3, poem: 2, being: 2, real: 1, fire: 1, hour: 1, our: 1 };

/** Syllables in a word, by a small English heuristic (one per CJK character / Hangul block). */
export function syllables(word) {
  const raw = String(word || '');
  const cjk = (raw.match(CJK) || []).length;
  let w = raw.toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f]/g, '').replace(/[^a-z0-9]/g, '');
  const digits = (w.match(/[0-9]/g) || []).length;
  w = w.replace(/[0-9]/g, '');
  const n = cjk + Math.min(3, digits);
  if (!w) return n;
  return n + syllablesEn(w);
}

function syllablesEn(w) {
  if (SYLLABLES[w]) return SYLLABLES[w];
  if (w.length > 5 && w.startsWith('every')) return 2 + syllablesEn(w.slice(5)); // every-thing
  if (w.length > 5 && w.startsWith('some')) return 1 + syllablesEn(w.slice(4));  // some-one
  if (w.length <= 3) return 1;
  w = w.replace(/^y/, '');                                // y- is a consonant: you, yeah, young
  if (/[^aeiouy]ed$/.test(w) && !/[td]ed$/.test(w)) w = w.slice(0, -2);           // loved
  else if (/[^aeiouy]es$/.test(w) && !/(?:[sxzcg]|ch|sh)es$/.test(w)) w = w.slice(0, -2); // times
  else if (/[^aeiouyl]e$/.test(w) || /[aeiouy]le$/.test(w)) w = w.slice(0, -1);  // love (not table)
  let s = (w.match(/[aeiouy]+/g) || []).length;
  s += (w.match(/(?<![tscgx]|ll)i[aou](?!u)/g) || []).length; // li-on, pi-a-no (not na-tion, mil-lion)
  if (/[aeiouy]ing$/.test(w)) s++;                           // go-ing, cry-ing
  return Math.max(1, s);
}

/**
 * The whitespace-separated tokens of a line, as rendered: text, syllables, and whether the token is
 * in brackets (a backing vocal or ad-lib inside the line: shown, never asked of you).
 */
export function tokenize(text) {
  const out = [];
  let depth = 0;
  for (const raw of String(text || '').trim().split(/\s+/)) {
    if (!raw) continue;
    let br = null;
    for (const ch of raw) {
      if (ch === '(' || ch === '[') depth++;
      else if (ch === ')' || ch === ']') depth = Math.max(0, depth - 1);
      else if (br === null && LETTER.test(ch)) br = depth > 0;
    }
    const word = br !== null;
    out.push({ text: raw, syl: word ? syllables(raw) : 0, br: word ? br : depth > 0, word });
  }
  return out;
}

// ---------- when each word is sung ----------

const SLACK = 1.0; // how far outside its line a given word time may sit before we distrust it

/**
 * When each token of a lyric line is sung: [{t, e, est?, soft?}], one per whitespace-separated
 * token of `line.text`, with starts that never go backwards. Valid entries of `line.words` are used
 * as given; the rest are estimated from the line's span, its syllables and the melody `notes`.
 * `est` marks an estimate; `soft` a time to show with a softer edge (an estimate, or c < 0.5).
 */
export function wordTimes(line, notes = [], nextLineT = Infinity) {
  const toks = tokenize(line?.text);
  if (!toks.length) return [];
  const [t0, t1] = lineSpan(line, notes, nextLineT, toks);
  const given = checkWords(line.words, toks.length, line.t, Math.max(line.end ?? -Infinity,
    Number.isFinite(nextLineT) ? nextLineT : line.t + 30));
  const out = new Array(toks.length);
  let q = 0;
  while (q < toks.length) {
    if (given[q]) { out[q] = given[q]; q++; continue; }
    // A run of words without times: spread them between their neighbours.
    let r = q;
    while (r + 1 < toks.length && !given[r + 1]) r++;
    const prev = q > 0 ? out[q - 1] : null, next = given[r + 1] || null;
    let b = next ? next.t : t1;
    let a = prev ? prev.e : Math.min(t0, b);
    if (!next) b = Math.max(b, a + 0.15 * (r - q + 1));
    a = Math.max(prev ? prev.t : -Infinity, Math.min(a, b));
    estimate(toks, q, r, a, b, r === toks.length - 1).forEach((w, k) => { out[q + k] = w; });
    q = r + 1;
  }
  // A word ends by the time the next one starts, so its fill completes before the next begins.
  for (let k = 0; k < out.length - 1; k++) out[k].e = Math.max(out[k].t, Math.min(out[k].e, out[k + 1].t));
  return out;
}

// The time a line's words are sung in. The analysis's line end can run on to the next line when
// the end wasn't heard, so it's cut back to the end of the melody's last note in the line.
function lineSpan(line, notes, nextLineT, toks) {
  const t0 = Number.isFinite(line.t) ? line.t : 0;
  let t1 = Number.isFinite(line.end) && line.end > t0 ? line.end : t0 + 5;
  if (Number.isFinite(nextLineT) && nextLineT > t0 + 0.3) t1 = Math.min(t1, nextLineT);
  const syl = toks.reduce((s, x) => s + x.syl, 0);
  let lastNote = -Infinity;
  for (const n of notes || []) if (n.s < t1 - 0.02 && n.e > t0 + 0.02) lastNote = Math.max(lastNote, n.e);
  if (lastNote > -Infinity) t1 = Math.min(t1, lastNote + 0.25);
  else t1 = Math.min(t1, t0 + 1.2 + 0.6 * syl); // no melody here: about the pace of speech
  return [t0, Math.max(t0 + Math.min(0.3, 0.1 * Math.max(1, syl)), t1)];
}

// Given word times worth using: one per token, finite, in order and near the line; others null.
function checkWords(words, n, lo, hi) {
  const out = new Array(n).fill(null);
  if (!Array.isArray(words) || words.length !== n) return out;
  const ok = words.map((w) => w && Number.isFinite(w.t) && Number.isFinite(w.e) && w.e >= w.t
    && w.t >= lo - SLACK && w.e <= hi + SLACK);
  // Keep the longest run of words whose starts never go backwards (a stray time breaks no others).
  const idx = [], len = [], prev = [];
  for (let i = 0; i < n; i++) {
    if (!ok[i]) continue;
    let best = -1;
    for (let j = 0; j < idx.length; j++) {
      if (words[idx[j]].t <= words[i].t + 0.02 && (best < 0 || len[j] > len[best])) best = j;
    }
    idx.push(i);
    len.push(best < 0 ? 1 : len[best] + 1);
    prev.push(best);
  }
  let k = -1;
  for (let j = 0; j < idx.length; j++) if (k < 0 || len[j] > len[k]) k = j;
  let lastT = Infinity;
  for (; k >= 0; k = prev[k]) {
    const w = words[idx[k]];
    const t = Math.min(w.t, lastT);
    out[idx[k]] = { t, e: Math.max(t, w.e), soft: w.c != null && w.c < 0.5 };
    lastT = t;
  }
  return out;
}

// Spread tokens a..b over [t0, t1] by syllables. A line's last word is usually held, so it counts
// one syllable more (measured on six songs against the words speech recognition heard: median
// start error 0.17 s, against 0.25 s for a plain syllable split and 0.28 s for the old line wipe).
function estimate(toks, a, b, t0, t1, endsLine) {
  const w = [];
  for (let q = a; q <= b; q++) w.push(toks[q].word ? toks[q].syl * (toks[q].br ? 0.5 : 1) : 0);
  if (endsLine) {
    let last = w.length - 1;
    while (last > 0 && !w[last]) last--;
    if (w[last]) w[last] += 1;
  }
  const total = w.reduce((s, x) => s + x, 0);
  const out = [];
  let acc = 0;
  for (const x of w) {
    const t = total ? t0 + (t1 - t0) * acc / total : t0;
    acc += x;
    out.push({ t, e: total ? t0 + (t1 - t0) * acc / total : t0, est: true, soft: true });
  }
  return out;
}

// ---------- what to show at a moment ----------

export const HOLD = 0.5;   // a finished line stays lit at least this long before the next takes over...
export const LEAD = 2.5;   // ...and the next line may show (unlit) up to this long before it starts,
export const PRE = 0.15;   // and always a moment before its first word, so your eye gets there first.
export const LINGER = 2.0; // With nothing coming up, a finished line clears after this long.
export const DOTS_MIN = 3; // Waits at least this long get a countdown.

/**
 * When each line holds the big slot: [{start, done, show, hide}] per line, from its word times
 * (seconds of song time). Between one line's hide and the next one's show there's nothing to sing.
 */
export function lyricsPlan(lines, times) {
  const plan = lines.map((ln, k) => {
    const ws = times[k] || [];
    const start = ws.length ? ws[0].t : ln.t;
    const done = ws.length ? Math.max(...ws.map((w) => w.e)) : (ln.end ?? ln.t);
    return { start, done, show: start, hide: done };
  });
  let floor = -Infinity;
  plan.forEach((p, k) => {
    const prevDone = k > 0 ? plan[k - 1].done : -Infinity;
    p.show = Math.max(floor, Math.min(p.start - PRE, Math.max(p.start - LEAD, prevDone + HOLD)));
    floor = p.show;
  });
  // A finished line stays until the next one shows, unless there's a wait long enough to count down.
  plan.forEach((p, k) => {
    const next = plan[k + 1];
    const clear = p.done + LINGER;
    p.hide = Math.max(p.show, next && next.show - clear < DOTS_MIN ? next.show : clear);
  });
  return plan;
}

/**
 * The lyrics panel at song time t: the line in the big slot (cur, or -1), the preview line under
 * it (next, or -1), the word being sung in cur ({i, frac}), and during a long wait the countdown
 * (wait, 0..1) to the next line. A pure function of t, so seeking, looping and speed changes need
 * no bookkeeping.
 */
export function lyricsAt(plan, times, t) {
  let lo = 0, hi = plan.length - 1, k = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (plan[mid].show <= t) { k = mid; lo = mid + 1; } else hi = mid - 1;
  }
  if (k >= 0 && t < plan[k].hide) {
    return { cur: k, next: k + 1 < plan.length ? k + 1 : -1, word: wordAt(times[k] || [], t), wait: null };
  }
  const n = k + 1 < plan.length ? k + 1 : -1;
  let wait = null;
  if (n >= 0) {
    const from = k >= 0 ? plan[k].hide : Math.min(0, plan[n].show);
    if (plan[n].show - from >= DOTS_MIN) wait = Math.max(0, Math.min(1, (t - from) / (plan[n].show - from)));
  }
  return { cur: -1, next: n, word: null, wait };
}

/**
 * The word being sung at time t: {i, frac}, with frac how far through word i (0..1). Words before i
 * are sung and words after it are still to come; i = -1 before the first word.
 */
export function wordAt(times, t) {
  let lo = 0, hi = times.length - 1, i = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (times[mid].t <= t) { i = mid; lo = mid + 1; } else hi = mid - 1;
  }
  if (i < 0) return { i: -1, frac: 0 };
  const w = times[i];
  return { i, frac: w.e > w.t ? Math.min(1, (t - w.t) / (w.e - w.t)) : 1 };
}

// ---------- the lyrics panel ----------

// What's drawn now reaches the screen a frame or so later; lighting words this much early keeps
// them on the beat you hear.
const SCREEN_LEAD = 0.03;
const NO_LYRICS = 'No synced lyrics found for this song — add them with “Lyrics…” above.';

/**
 * The practice screen's lyrics: the current line big, its words lighting up as they're sung (the
 * word being sung fills from left to right), the next line under it as a preview. Spans are built
 * once per line; a frame only moves the current word's fill (a CSS variable) and, when the word
 * changes, a word's state. Ad-libs and bracketed backing words stay dim: they're not asked of you.
 */
export class LyricsView {
  constructor(curEl, nextEl) {
    this.curEl = curEl;
    this.nextEl = nextEl;
    curEl.classList.add('karaoke');
    this.song = null;
    this.fix = { on: false, sel: -1 }; // "Fix timing" mode: words clickable, the chosen one outlined
  }

  // Outline the chosen word and mark hand-fixed ones (only while fixing; the normal view is unchanged).
  markFix() {
    const { on, sel } = this.fix;
    const line = this.shown.cur >= 0 ? this.song.lines[this.shown.cur] : null;
    this.curEl.classList.toggle('fixing', on);
    this.words.forEach((w, q) => {
      w.el.classList.toggle('kw-sel', on && q === sel);
      w.el.classList.toggle('kw-fix', on && !!line?.words?.[q]?.f);
    });
  }

  setSong(song) {
    this.song = song;
    const lines = song.hasLyrics ? song.lines : [];
    this.toks = lines.map((ln) => tokenize(ln.text));
    this.times = lines.map((ln, k) => wordTimes(ln, song.notes, lines[k + 1]?.t ?? Infinity));
    this.plan = lyricsPlan(lines, this.times);
    this.shown = { cur: -2, next: -2, dots: false };
    this.words = [];
    this.dotEls = [];
    if (!song.hasLyrics) {
      this.curEl.replaceChildren();
      this.nextEl.textContent = NO_LYRICS;
      this.nextEl.classList.remove('adlib');
    }
  }

  render(song, t) {
    if (song !== this.song) this.setSong(song);
    if (!song.hasLyrics) return;
    const st = lyricsAt(this.plan, this.times, t + SCREEN_LEAD);
    const dots = st.cur < 0 && st.wait != null;
    if (st.cur !== this.shown.cur || dots !== this.shown.dots) this.showLine(st.cur, dots);
    if (st.next !== this.shown.next) this.showNext(st.next);
    if (st.cur >= 0) this.paintWords(st.word);
    else if (dots) this.paintDots(st.wait);
  }

  showLine(k, dots) {
    this.shown.cur = k;
    this.shown.dots = dots;
    this.words = [];
    this.dotEls = [];
    const el = this.curEl;
    const line = k >= 0 ? this.song.lines[k] : null;
    el.classList.toggle('adlib', !!line?.adlib);
    el.classList.remove('kl-long', 'kl-longer');
    if (!line) {
      if (dots) {
        const box = document.createElement('div');
        box.className = 'kl-dots';
        box.setAttribute('aria-hidden', 'true');
        for (let d = 0; d < 3; d++) {
          const dot = document.createElement('i');
          box.append(dot);
          this.dotEls.push({ el: dot, v: -1 });
        }
        el.replaceChildren(box);
      } else el.replaceChildren();
      return;
    }
    const box = document.createElement('div');
    box.className = 'kl-line';
    this.toks[k].forEach((tok, q) => {
      if (q) box.append(' ');
      const span = document.createElement('span');
      const backing = line.adlib || tok.br || !tok.word;
      span.className = `kw${backing ? ' kw-bg' : ''}${this.times[k][q].soft ? ' soft' : ''}`;
      span.textContent = tok.text;
      box.append(span);
      this.words.push({ el: span, backing, v: 0 });
    });
    el.replaceChildren(box);
    this.wordI = -2;
    this.fit(box);
    if (this.fix.on) this.markFix();
  }

  // Long lines get smaller type rather than a third row (one measurement per line, not per frame).
  fit(box) {
    const el = this.curEl;
    if (box.offsetHeight <= el.clientHeight + 1) return;
    el.classList.add('kl-long');
    if (box.offsetHeight <= el.clientHeight + 1) return;
    el.classList.replace('kl-long', 'kl-longer');
  }

  showNext(n) {
    this.shown.next = n;
    const line = n >= 0 ? this.song.lines[n] : null;
    this.nextEl.textContent = line ? line.text : '';
    this.nextEl.classList.toggle('adlib', !!line?.adlib);
  }

  // Sung words are lit (fill 1), words to come are not (0), the word being sung is part-filled.
  paintWords({ i, frac }) {
    const ws = this.words;
    if (i !== this.wordI) {
      for (let q = 0; q < ws.length; q++) {
        if (q === this.wordI || q === i) ws[q].el.classList.toggle('now', q === i && !ws[q].backing);
        if (q !== i) this.setFill(ws[q], q < i ? 1 : 0);
      }
      this.wordI = i;
    }
    if (i >= 0) this.setFill(ws[i], Math.round(frac * 200) / 200);
  }

  setFill(w, v) {
    if (w.backing) v = 0;
    if (v === w.v) return;
    w.v = v;
    w.el.style.setProperty('--wp', String(v));
  }

  // The countdown through a long wait: three dots light up in turn until the next line shows.
  paintDots(wait) {
    this.dotEls.forEach((d, k) => {
      const v = Math.round(Math.max(0, Math.min(1, wait * 3 - k)) * 50) / 50;
      if (v !== d.v) { d.v = v; d.el.style.setProperty('--wp', String(v)); }
    });
  }
}
