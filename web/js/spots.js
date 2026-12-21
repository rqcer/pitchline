// The weak-spot deck and voice load, client side (backend/pitchline/spots.py, voiceload.py).
// Pure helpers first (no DOM) so tests can run them: node tests/spots.test.mjs
// The practice screen keeps its hook tiny: it creates one spotSession and calls pitch/pass/end.
import { practiceTarget } from './skills.js';

export const STREAK = 3;                 // "right 3 times in a row, then move on"
export const MIN_TRIES = 3;              // fewer passes than this when you leave isn't a fair try
export const BREAK_AFTER_S = 20 * 60;    // about 20 minutes of near-continuous singing
export const MAX_GAP_S = 30;             // a pause longer than this starts a new stretch
export const MIN_VOICED_S = 5 * 60;      // and the stretch must have real singing in it
export const BREAK_TEXT = 'You’ve been singing for about 20 minutes. A short break and a sip of water will help your voice.';
export const DOCTOR_NOTE = 'If you’re hoarse for more than 4 weeks, see a doctor.';

// How a spot drill ended. hist: one boolean per scored pass (landed or not), oldest first.
// 'pass' as soon as the last 3 all landed; 'miss' once you leave after a fair try without that.
export function outcome(hist, left = false) {
  if (hist.length >= STREAK && hist.slice(-STREAK).every(Boolean)) return 'pass';
  if (left && hist.length >= MIN_TRIES) return 'miss';
  return null;
}

// Voiced time from the live pitch frames (fr.t in seconds, fr.midi NaN when not singing).
// feed() returns true once per stretch when it's time to suggest a break.
export class LoadTracker {
  constructor() { this.reset(); }
  reset() {
    this.lastT = null; this.lastVoicedT = null;
    this.runStart = null; this.runVoiced = 0;
    this.loopSec = 0;     // voiced seconds in loop and spot drills, not yet sent to the engine
    this.warned = false;
  }
  feed(t, voiced, inLoop = false) {
    const dt = this.lastT == null ? 0 : t - this.lastT;
    this.lastT = t;
    if (!voiced) return false;
    const step = dt > 0 && dt <= 0.25 ? dt : 0;    // a gap in the frames (paused, seeking) adds nothing
    if (this.lastVoicedT == null || t - this.lastVoicedT > MAX_GAP_S) { this.runStart = t; this.runVoiced = 0; this.warned = false; }  // a new stretch can earn its own reminder
    this.lastVoicedT = t;
    this.runVoiced += step;
    if (inLoop) this.loopSec += step;
    if (!this.warned && t - this.runStart >= BREAK_AFTER_S && this.runVoiced >= MIN_VOICED_S) {
      this.warned = true;
      return true;
    }
    return false;
  }
  takeLoopSeconds() { const s = this.loopSec; this.loopSec = 0; return s; }
}

// One tracker for the whole session, shared by every practice visit: a new one per visit restarted the
// 20-minute break clock each time you moved to another song (and the page clock t keeps running across songs).
export const sharedTracker = new LoadTracker();

// One per practice screen visit. attach() when the screen opens a deck spot; pass() after each scored
// pass; pitch() on every live frame; end() when you leave. api: {spotResult, logVoice}.
export function spotSession(api, toast, tracker = sharedTracker) {
  let deck = null, spot = null, hist = [], recorded = false;
  const quiet = (p) => { Promise.resolve(p).catch(() => {}); };
  const flush = (min) => { if (tracker.loopSec >= min) quiet(api.logVoice('drill', Math.round(tracker.takeLoopSeconds()))); };
  return {
    attach(id, focus) { deck = typeof id === 'string' ? id : null; spot = focus; hist = []; recorded = false; },
    pitch(fr, inLoop) {
      if (tracker.feed(fr.t, Number.isFinite(fr.midi), inLoop)) toast(BREAK_TEXT, 'info', 10000);
      flush(60);
    },
    pass(landed, focus) {
      if (!deck || focus !== spot || landed == null) return;
      hist.push(!!landed);
      if (!recorded && outcome(hist) === 'pass') {
        recorded = true;
        // Only claim the box move once the engine confirmed it (the POST used to be fire-and-forget).
        Promise.resolve(api.spotResult(deck, true))
          .then(() => toast('Landed 3 in a row. That spot moves up a box and comes back in a few days.', 'success', 5000))
          .catch(() => toast('Landed 3 in a row, but the result couldn’t be saved, so the spot stays where it was.', 'info', 5000));
      }
    },
    // pagehide (reload or closing the window): a keepalive request, since a normal one may be cancelled.
    leaving() { const n = Math.round(tracker.takeLoopSeconds()); if (n >= 1) api.logVoiceLeaving?.('drill', n); },
    end() {
      flush(5);
      if (deck && !recorded && outcome(hist, true) === 'miss') { recorded = true; quiet(api.spotResult(deck, false)); }
    },
  };
}

// What opening a deck spot does: the existing drill-this-spot flow (loopSpan), plus the deck id so the
// practice screen can report the result. A line spot loops the whole line, not the jump window.
export function deckTarget(item, duration = Infinity) {
  const tg = practiceTarget({ song_id: item.song_id, spot: item.spot, shift: item.shift });
  if (!tg) return null;
  const span = JSON.parse(tg.session['pitchline.loopSpan']);
  if (item.spot.kind === 'line') {
    span.a = Math.max(0, Math.round((item.spot.s - 0.15) * 100) / 100);
    span.b = Math.min(duration, Math.round((item.spot.e + 0.3) * 100) / 100);
    span.label = 'this line';
    if (span.b - span.a < 1.5) span.b = Math.min(duration, Math.round((span.a + 1.5) * 100) / 100);   // drill.js MIN_LOOP
  }
  span.deck = item.id;
  tg.session['pitchline.loopSpan'] = JSON.stringify(span);
  return tg;
}

// "Next review in 4 days" for a spot's box (backend BOX_DAYS).
export const BOX_DAYS = [1, 2, 4, 8, 16];
export function boxText(box) {
  const d = BOX_DAYS[Math.max(0, Math.min(BOX_DAYS.length - 1, box - 1))];
  return d === 1 ? 'Comes back the next day if it lands' : `Comes back after ${d} days if it lands`;
}

export function minutesText(m) {
  if (m == null || !isFinite(m)) return '0 min';
  return m < 10 ? `${Math.round(m * 10) / 10} min` : `${Math.round(m)} min`;
}

// A gentle read on the week: never a score, never a warning louder than a suggestion.
export function loadNote(v) {
  if (!v) return '';
  if (v.today_min >= 60) return 'That’s a lot of singing for one day. Rest your voice for the rest of today.';
  if (v.last_week_min >= 30 && v.week_min > v.last_week_min * 1.5) return 'This week is well above last week. Build up slowly, and take a light day if your voice feels tired.';
  return '';
}
