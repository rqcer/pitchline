// What the screen shows of your pitch. Scoring never uses any of this: it scores the readings
// themselves. This only decides how they look, so the line, needle and colours stay readable:
//  * smoothing that is heavy while a note is steady and nearly off while the pitch moves fast,
//    so the line is calm but still jumps to a new note at once;
//  * the line keeps one octave through a phrase (it is only folded onto the melody's octave),
//    so it never flips between octaves when you are near the halfway point between them;
//  * accuracy colours that change only when you are clearly in a new band, not on every wobble.

import { errClass, foldSemis } from '../music.js';

export const DISPLAY = {
  minCutoff: 2.0,   // Hz: smoothing on a steady note
  beta: 0.2,        // how fast smoothing lets go as the pitch moves (per semitone/second)
  dCutoff: 8,       // Hz: smoothing of the speed estimate
  gapS: 0.05,       // a silence longer than this starts a fresh line
  needleTauS: 0.12, // the needle shows where the note sits over about this long
  needleSnap: 75,   // cents: a bigger jump (new note, slide) moves the needle at once
  octaveHoldFrames: 15,  // 10 ms frames you must sit on the melody in another octave to move the line there
  octaveFit: 3.5,   // semitones: "on the melody" in that other octave
  colourMargin: 6,  // cents past a band edge before the colour changes
  colourHoldFrames: 4,   // 10 ms frames a new colour must last before it shows
};

const alpha = (fc, dt) => {
  const r = 2 * Math.PI * fc * dt;
  return r / (r + 1);
};

// 1€ filter (Casiez, Roussel & Vogel, CHI 2012) on a pitch in semitones; t in seconds.
export class OneEuro {
  constructor({ minCutoff = DISPLAY.minCutoff, beta = DISPLAY.beta, dCutoff = DISPLAY.dCutoff } = {}) {
    this.minCutoff = minCutoff;
    this.beta = beta;
    this.dCutoff = dCutoff;
    this.reset();
  }

  reset() {
    this.x = NaN;
    this.dx = 0;
    this.t = NaN;
  }

  push(x, t) {
    if (x !== x) return NaN;
    if (this.x !== this.x || !(t > this.t)) {
      this.x = x;
      this.dx = 0;
      this.t = t;
      return x;
    }
    const dt = t - this.t;
    this.t = t;
    this.dx += alpha(this.dCutoff, dt) * ((x - this.x) / dt - this.dx);
    this.x += alpha(this.minCutoff + this.beta * Math.abs(this.dx), dt) * (x - this.x);
    return this.x;
  }
}

// Smooths live readings for display; a silence longer than DISPLAY.gapS starts afresh.
export class ShownPitch {
  constructor(opts) {
    this.f = new OneEuro(opts);
    this.lastVoiced = -Infinity;
  }

  reset() {
    this.f.reset();
    this.lastVoiced = -Infinity;
  }

  push(midi, t) {
    if (midi !== midi) return NaN;
    if (t - this.lastVoiced > DISPLAY.gapS || t < this.lastVoiced) this.f.reset();
    this.lastVoiced = t;
    return this.f.push(midi, t);
  }
}

// The tuner needle (cents from the note): where your note sits over a moment, not every wobble
// or vibrato swing. A jump bigger than DISPLAY.needleSnap (a new note, a slide) shows at once.
export class NeedleCents {
  constructor() {
    this.reset();
  }

  reset() {
    this.y = NaN;
    this.t = NaN;
  }

  push(cents, t) {
    if (cents !== cents) return NaN;
    if (this.y !== this.y || !(t > this.t) || t - this.t > DISPLAY.gapS * 2) {
      this.y = cents;
      this.t = t;
      return cents;
    }
    const dt = t - this.t;
    this.t = t;
    const e = cents - this.y;
    if (Math.abs(e) > DISPLAY.needleSnap) this.y = cents;  // a new note or a slide: show it now
    else this.y += (1 - Math.exp(-dt / DISPLAY.needleTauS)) * e;
    return this.y;
  }
}

// Per 10 ms frame: where to draw your pitch (`pos`, MIDI) and its colour band (`cls`, -1 = no
// melody note there). Feed frames in order with set(); frames you skip count as silence.
export class DisplayTrace {
  constructor(song, { flexible = true } = {}) {
    this.song = song;
    this.flexible = flexible;
    this.scale = 1;       // strictness of the colours (feedback.js bandScale): display only
    this.pos = new Float32Array(song.n).fill(NaN);
    this.cls = new Int8Array(song.n).fill(-1);
    this.resetState();
  }

  resetState() {
    this.k = null;        // octave offset (semitones, a multiple of 12) added to your pitch
    this.pend = 0;
    this.pendN = 0;
    this.band = -1;       // colour band being shown
    this.candDir = 0;
    this.candN = 0;
    this.lastVoiced = -1e9;
    this.lastSet = -1;
    this.noteT = NaN;     // melody note being sung, the one before it, and the frame it started
    this.prevNoteT = NaN;
    this.noteStart = -1e9;
  }

  _save() {
    this.saved = [this.k, this.pend, this.pendN, this.band, this.candDir, this.candN, this.lastVoiced, this.noteT, this.prevNoteT, this.noteStart];
  }

  _restore() {
    if (this.saved) [this.k, this.pend, this.pendN, this.band, this.candDir, this.candN, this.lastVoiced, this.noteT, this.prevNoteT, this.noteStart] = this.saved;
  }

  clear(a = 0, b = this.song.n) {
    this.pos.fill(NaN, a, b);
    this.cls.fill(-1, a, b);
    this.resetState();
  }

  // The melody note to fold onto: the note at frame i, else the nearest one within ±0.6 s.
  refAt(i) {
    const tg = this.song.target;
    let ref = tg[i];
    for (let d = 1; d <= 60 && ref !== ref; d++) {
      if (i - d >= 0 && tg[i - d] === tg[i - d]) ref = tg[i - d];
      else if (i + d < tg.length && tg[i + d] === tg[i + d]) ref = tg[i + d];
    }
    return ref;
  }

  // Where pitch m at frame i would be drawn right now (no state change; for the live dot).
  peek(m, i) {
    if (m !== m || !this.flexible) return m;
    if (this.k !== null) return m + this.k;
    const ref = this.refAt(i);
    return ref === ref ? m + 12 * Math.round((ref - m) / 12) : m;
  }

  // Frame i shows pitch m (smoothed; NaN = silent). Call in time order; calling again for the
  // same frame (a newer reading inside the same 10 ms) redoes that frame.
  set(i, m) {
    if (i === this.lastSet) {
      this._restore();
    } else {
      if (i < this.lastSet) this.resetState();  // jumped back (seek, loop): carry nothing over
      this._save();
    }
    this.lastSet = i;
    if (m !== m) {
      this.pos[i] = NaN;
      this.cls[i] = -1;
      return;
    }
    if (i - this.lastVoiced > 30) { this.band = -1; this.candN = 0; this.pendN = 0; }
    this.lastVoiced = i;
    this.pos[i] = this.flexible ? m + this._octave(m, i) : m;
    this.cls[i] = this._colour(m, i);
  }

  // The line keeps its octave (also across phrases). It moves to another octave at once when you
  // are plainly singing the melody there (e.g. you take a high note an octave down), or after a
  // moment when you are near the melody there; when it's unclear (between notes, a fifth off,
  // half way between two octaves) it stays put, so it never flips back and forth.
  _octave(m, i) {
    const tg = this.song.target[i];
    if (tg === tg && tg !== this.noteT) {
      this.prevNoteT = this.noteT;
      this.noteT = tg;
      this.noteStart = i;
    }
    const ref = this.refAt(i);
    if (ref !== ref) return this.k ?? 0;
    const best = 12 * Math.round((ref - m) / 12);
    if (this.k === null) {
      this.k = best;
      this.pendN = 0;
      return this.k;
    }
    if (best === this.k) {
      this.pendN = 0;
      return this.k;
    }
    // Just after the melody moves on, still on the note before? You're late, not in another octave.
    if (i - this.noteStart < 20 && Math.abs(m + this.k - this.prevNoteT) <= 1.5) {
      this.pendN = 0;
      return this.k;
    }
    const dBest = Math.abs(m + best - ref), dCur = Math.abs(m + this.k - ref);
    // Plainly on the melody in the other octave: move after 30 ms. Near it: after a moment.
    const need = dCur >= 9.5 && dBest <= 2.5 ? 3 : dBest <= DISPLAY.octaveFit ? DISPLAY.octaveHoldFrames : 0;
    if (!need) {
      this.pendN = 0;
      return this.k;
    }
    this.pendN = best === this.pend ? this.pendN + 1 : 1;
    this.pend = best;
    if (this.pendN >= need) {
      this.k = best;
      this.pendN = 0;
    }
    return this.k;
  }

  _colour(m, i) {
    const tg = this.song.target[i];
    if (tg !== tg) {
      this.band = -1;
      this.candN = 0;
      return -1;
    }
    const c = Math.abs((this.flexible ? foldSemis(m - tg) : m - tg) * 100);
    const now = errClass(c / this.scale);
    if (this.band < 0) {
      this.band = now;
      this.candN = 0;
      return now;
    }
    // Change only when clearly past the edge of the band being shown (edges 25, 50, 100 cents)
    // for a few frames in a row; then show the band you are in now.
    const edges = [25, 50, 100].map((e) => e * this.scale);
    const M = DISPLAY.colourMargin;
    const dir = now > this.band && c > edges[this.band] + M ? 1 : now < this.band && c < edges[this.band - 1] - M ? -1 : 0;
    if (!dir) {
      this.candN = 0;
      return this.band;
    }
    this.candN = this.candDir === dir ? this.candN + 1 : 1;
    this.candDir = dir;
    if (this.candN >= DISPLAY.colourHoldFrames) {
      this.band = now;
      this.candN = 0;
    }
    return this.band;
  }
}

// Builds the display trace for a finished take (results chart). `lag` aligns your frames to the
// melody the way the scorer did; smoothing runs over 10 ms frames.
export function traceForTake(song, take, { flexible = true, lag = 0, from = 0, to = song.n } = {}) {
  const trace = new DisplayTrace(song, { flexible });
  const shown = new ShownPitch();
  for (let i = Math.max(0, from); i < Math.min(song.n, to); i++) {
    const j = i + lag;
    const u = j >= 0 && j < song.n && take.sung[j] ? take.midi[j] : NaN;
    trace.set(i, shown.push(u, i * song.hop));
  }
  return trace;
}

// The thin fitted drift line through each held note (the engine's heldnotes.py fit, saved as
// take.held), placed on the chart exactly where your line is drawn: `held.notes[].w` is the line's two
// ends as [seconds, seconds, cents, cents] in your own frames, so it moves by the take's lag, and by
// the octave the trace shows your line in. A slant is a sag; a wobble around a level line is vibrato.
// Returns [{t0, t1, y0, y1, b}] (seconds on the song's time, MIDI, cents per second).
export function heldLines(song, trace, held, { lag = 0, midi } = {}) {
  const out = [];
  for (const nt of held?.notes || []) {
    const w = nt.w;
    if (!w || w.length < 4 || w.some((v) => v == null || v !== v)) continue;
    const i0 = Math.round(w[0] / song.hop) - lag, i1 = Math.round(w[1] / song.hop) - lag;
    // The octave the trace draws this note in: your raw pitch against the drawn one.
    const off = [];
    for (let i = Math.max(0, i0); i <= Math.min(song.n - 1, i1); i++) {
      const j = i + lag, p = trace.pos[i], m = midi ? midi[j] : NaN;
      if (p === p && m === m) off.push(p - m);
    }
    if (off.length < 5) continue;
    off.sort((a, b) => a - b);
    const k = 12 * Math.round(off[off.length >> 1] / 12);
    out.push({ t0: i0 * song.hop, t1: i1 * song.hop, y0: w[2] / 100 + k, y1: w[3] / 100 + k, b: nt.b });
  }
  return out;
}

// Colour of a drift line: amber when the note sinks fast, blue when it creeps up fast, else neutral.
export const driftColor = (b) => (b <= -20 ? '#fbbf24' : b >= 20 ? '#7dd3fc' : 'rgba(255,255,255,0.9)');
