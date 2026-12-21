// Feedback fading: what the practice screen shows of your own singing while you sing.
// Pure helpers (no DOM) so tests can run them: node tests/feedback.test.mjs
//
// Why: a live pitch line helps while it is on screen, but singers lean on it, and on a stage or in
// the shower it isn't there. Hiding it some of the time trains your own ear. It is not a proven
// learning booster (McKay et al. 2022 found the effect of less feedback uncertain), so the app
// offers it and never forces it, and scoring is the same whatever was on screen.

export const MODES = ['full', 'notes', 'blind'];
export const MODE_LABEL = { full: 'Full', notes: 'Notes only', blind: 'Blind' };
export const MODE_HELP = {
  full: 'Your live pitch line, the colours and the tuner are all shown.',
  notes: 'The note lanes and lyrics stay; your pitch line, the colours and the tuner are hidden. Each line flashes its score when it ends.',
  blind: 'Just lyrics and a faint ghost of the notes. Your pitch line, the colours and the tuner are hidden. Each line flashes its score when it ends.',
};

export const normMode = (v) => (MODES.includes(v) ? v : 'full');
export const nextMode = (m) => MODES[(MODES.indexOf(normMode(m)) + 1) % MODES.length];

// "Most shown wins": a take or pass that had your line on for any of it counts as that mode, so a
// take only counts as blind when none of it was peeked at.
const REVEAL = { blind: 0, notes: 1, full: 2 };
export const moreShown = (a, b) => (REVEAL[normMode(b)] > REVEAL[normMode(a)] ? normMode(b) : normMode(a));

// ---- the fade schedule for loops ("Fade the line")
// Two passes with the line, one without, and so on; three clean passes in a row and it stays hidden.
export const FADE_CYCLE = ['full', 'full', 'blind'];
export const CLEAN_RUN = 3;
// A pass is clean when it is "Good" or better: 70+ is the "Good" label in scoring.js and the green-ish
// tiers of scoreColor (ui.js). When drilling one spot, a pass is clean when it landed the spot, the
// rule drill.js already uses (within 50 cents for 60% of the note).
export const CLEAN_SCORE = 70;

// pass: { overall, landed, spot }. null when the pass can't be judged.
export function passIsClean({ overall = null, landed = null, spot = false } = {}) {
  if (spot) return landed == null ? null : !!landed;
  return overall == null ? null : overall >= CLEAN_SCORE;
}

// Has the loop had `n` clean passes in a row at any point? (history: booleans, oldest first)
export function hasCleanRun(history, n = CLEAN_RUN) {
  let run = 0;
  for (const c of history) {
    run = c ? run + 1 : 0;
    if (run >= n) return true;
  }
  return false;
}

// The mode of the next pass to sing. done: passes already sung (not counting a listening pass).
export function fadeMode(done, history) {
  if (hasCleanRun(history)) return 'blind'; // earned it: the line stays hidden for the rest of the loop
  return FADE_CYCLE[done % FADE_CYCLE.length];
}

// ---- strictness of the live colours (display only: scores and history never change)
// Learning is today's colour scale (spot on 25 c, close 50 c, off 100 c); the others pull it in.
export const BANDS = { learning: 50, standard: 35, tight: 20 };
export const BAND_LABEL = { learning: 'Learning ±50 c', standard: 'Standard ±35 c', tight: 'Tight ±20 c' };
export const normBand = (v) => (typeof v === 'string' && Object.hasOwn(BANDS, v) ? v : 'learning');
export const nextBand = (b) => { const k = Object.keys(BANDS); return k[(k.indexOf(normBand(b)) + 1) % k.length]; };
export const bandScale = (b) => BANDS[normBand(b)] / BANDS.learning;

// ---- line flash: the tint a line's lane takes when it ends (same tiers as the song strip)
export function flashRgb(score) {
  if (score == null) return null;
  if (score >= 85) return '52,211,153';
  if (score >= 70) return '163,230,53';
  if (score >= 55) return '251,191,36';
  return '248,113,113';
}
export const FLASH_S = 2.4; // seconds the tint takes to fade

// Which line (if any) ended between the last frame and this one? Only on smooth playback: a seek
// or a loop wrap jumps the clock and must not flash lines it skipped over.
// lines: [{ t, end }]. Returns the line index or -1.
export function lineEndedBetween(lines, prevT, t, maxStep = 0.5) {
  if (!(t > prevT) || t - prevT > maxStep) return -1;
  for (let i = 0; i < lines.length; i++) {
    const end = lines[i].end ?? lines[i].t + 4;
    if (end > prevT && end <= t) return i;
  }
  return -1;
}
