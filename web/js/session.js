// Today's session: one button that walks you through the daily shape from the research (singing.md §5):
// Block A (warm-up, two Coach drills), an optional break, Block B (due spots, one song's hardest spot with
// Fade the line, a full run in Blind), then a summary. Each step opens the existing page with a small
// sessionStorage hint; outcomes come back through the API calls those pages already make (saveDrill,
// saveTake, spotResult), so no page logic is duplicated here.
// Pure helpers first (no DOM) so tests can run them: node tests/session.test.mjs
import { DRILLS, planRoutine } from './coach.js';
import { deckTarget, loadNote } from './spots.js';
import { practiceTarget } from './skills.js';

// The weekly pairing (singing.md §5). Index = Date.getDay() (0 = Sunday).
export const WEEK = [
  { day: 'Sunday', drills: [], rest: true, focus: 'Rest day: at most 10 minutes of easy humming.' },
  { day: 'Monday', drills: ['jumps', 'onsets'], focus: 'Songs with big jumps: slow first, then full speed.' },
  { day: 'Tuesday', drills: ['held', 'edge'], focus: 'Your upper notes, in a key that suits you.' },
  { day: 'Wednesday', drills: ['jumps', 'held'], focus: 'Blind-pass day: more passes with the line hidden.' },
  { day: 'Thursday', drills: ['onsets', 'edge'], focus: 'Entrances and held notes in songs.' },
  { day: 'Friday', drills: ['jumps', 'held'], focus: 'Expression: shape loud and soft by the phrase.' },
  { day: 'Saturday', drills: [], perform: true, focus: 'Performance day: yesterday’s hardest spot cold, then full runs with the line hidden.' },
];

export const MAX_SPOTS = 3;
const KEY = 'pitchline.session.';

export function localDate(d = new Date()) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

// A lighter plan when this week is already a lot (the Coach's voice-load note) or today already has 40 min.
export function heavyLoad(v) {
  return !!v && (!!loadNote(v) || (v.today_min || 0) >= 40);
}

const fin = (x) => Number.isFinite(x);
const songOf = (songs, id) => (songs || []).find((s) => s.id === id && (s.status == null || s.status === 'ready'));
const titleOf = (songs, id) => songOf(songs, id)?.title || 'a song';
// The key ladder's current rung for a song (highnotes.py), else the plan's key, else the original key.
function shiftFor(high, sid, fallback) {
  const cur = high?.songs?.[sid]?.current;
  if (Number.isInteger(cur) && Math.abs(cur) <= 7) return cur;
  return Number.isInteger(fallback) && Math.abs(fallback) <= 7 ? fallback : 0;
}
// A deck spot without its lyric snippet: the session keeps only what it needs to open and name it.
const cleanSpot = (x) => ({ id: x.id, song_id: x.song_id, spot: x.spot, shift: x.shift || 0, kind: x.kind, what: x.what, time: x.time, yesterday: !!x.yesterday });

// The plan for one day. in: {profile, sessions, settings, spots: [/api/spots items], voiceload, songs, high, date}.
// Steps: {kind: 'drill'|'spot'|'song'|'blind'|'summary', block: 'A'|'B', title, minutes, ...what to open}.
export function buildPlan({ profile = null, sessions = [], settings = {}, spots = [], voiceload = null, songs = [], high = null, date = new Date() } = {}) {
  const wd = WEEK[date.getDay()];
  const light = heavyLoad(voiceload);
  const routine = planRoutine(profile, sessions, settings);
  const inRoutine = (k) => routine.drills.find((d) => d.key === k);
  const steps = [];
  const siren = inRoutine('siren');
  steps.push({ kind: 'drill', block: 'A', drill: 'siren', title: DRILLS.siren.title, minutes: wd.rest ? 5 : siren?.minutes || DRILLS.siren.minutes });
  // Two drills from the day's pairing; a day without one (or a missing drill) takes the routine's weakest-first order.
  let drills = wd.drills.filter((k) => DRILLS[k]);
  if (!wd.rest && !wd.perform && drills.length < 2) {
    for (const d of routine.drills) if (d.key !== 'siren' && !drills.includes(d.key) && drills.length < 2) drills.push(d.key);
  }
  if (light) drills = drills.slice(0, 1);
  for (const k of drills) steps.push({ kind: 'drill', block: 'A', drill: k, title: DRILLS[k].title, minutes: inRoutine(k)?.minutes || DRILLS[k].minutes });
  if (!wd.rest) {
    // Due spots (yesterday's first on a performance day), hardest first as the deck sends them.
    let due = (spots || []).filter((x) => x && x.id && x.spot && songOf(songs, x.song_id));
    if (wd.perform) due = [...due.filter((x) => x.yesterday), ...due.filter((x) => !x.yesterday)];
    const nSpots = wd.perform || light ? 1 : MAX_SPOTS;
    for (const x of due.slice(0, nSpots)) {
      steps.push({ kind: 'spot', block: 'B', spot: cleanSpot(x), song_id: x.song_id, title: `Spot: ${x.what || 'a hard spot'} in ${titleOf(songs, x.song_id)}`, minutes: 2 });
    }
    // One song from the Profile plan: its first loop (a named spot), else its first song, else your latest song.
    const plan = (profile?.plan || []).filter((a) => a.song_id && songOf(songs, a.song_id));
    const pick = plan.find((a) => a.kind === 'loop' && a.spot) || plan.find((a) => a.kind === 'song') || null;
    const sid = pick?.song_id || (songs || []).filter((s) => s.status == null || s.status === 'ready').sort((a, b) => (b.last_practiced || 0) - (a.last_practiced || 0))[0]?.id;
    if (sid) {
      const shift = shiftFor(high, sid, pick?.shift);
      const title = titleOf(songs, sid);
      if (!wd.perform) {
        // Its hardest spot: the plan's loop, else this song's worst deck spot, else the whole song (you set the loop).
        const deckSpot = (spots || []).find((x) => x.song_id === sid && x.spot);
        const spot = pick?.kind === 'loop' ? pick.spot : deckSpot?.spot || null;
        steps.push({ kind: 'song', block: 'B', song_id: sid, spot, speed: pick?.kind === 'loop' ? pick.speed : null, shift,
          title: `Fade the line: ${title}`, minutes: 5 });
      }
      const dur = songOf(songs, sid)?.duration;
      const runs = wd.perform && !light ? 2 : light ? 0 : 1;
      for (let i = 0; i < runs; i++) {
        steps.push({ kind: 'blind', block: 'B', song_id: sid, shift, title: `Full run in Blind: ${title}${runs > 1 ? ` (${i + 1} of ${runs})` : ''}`,
          minutes: fin(dur) ? Math.max(2, Math.round(dur / 60)) : 4 });
      }
    }
  }
  steps.push({ kind: 'summary', block: 'B', title: 'Summary', minutes: 1 });
  const sum = (b) => Math.round(steps.filter((s) => !b || s.block === b).reduce((t, s) => t + s.minutes, 0));
  return { day: wd.day, focus: wd.focus, rest: !!wd.rest, light, steps, minutes: sum(), minutesA: sum('A'), minutesB: sum('B') };
}

// ---- the runner's state (pure: every step returns a new state) ----
// {v, date, part: 'all'|'A'|'B', steps, idx, status: 'running'|'break'|'done'|'ended', out: {idx: outcome}, started, startMin}
export function newSession(plan, { date = localDate(), part = 'all', now = Date.now(), startMin = null } = {}) {
  const steps = plan.steps.filter((s) => s.kind === 'summary' || part === 'all' || s.block === part);
  return { v: 1, date, part, day: plan.day, light: plan.light, steps, idx: 0, status: steps.length > 1 ? 'running' : 'done', out: {}, started: now, startMin };
}

export function currentStep(st) {
  return st && st.status === 'running' ? st.steps[st.idx] : null;
}

// Move past the current step (outcome stored). A whole session pauses between Block A and Block B.
export function advance(st, outcome = null) {
  if (!st || st.status !== 'running') return st;
  const out = outcome ? { ...st.out, [st.idx]: { ...(st.out[st.idx] || {}), ...outcome } } : st.out;
  const idx = Math.min(st.idx + 1, st.steps.length - 1);
  const crossing = st.part === 'all' && st.steps[st.idx].block === 'A' && st.steps[idx].block === 'B' && st.steps[idx].kind !== 'summary';
  const status = st.steps[idx].kind === 'summary' ? 'done' : crossing ? 'break' : 'running';
  return { ...st, out, idx, status };
}
export const skip = (st) => advance(st, { skipped: true });
export function resume(st) { return st && st.status === 'break' ? { ...st, status: 'running' } : st; }
export function endSession(st, now = Date.now()) {
  return st && (st.status === 'running' || st.status === 'break') ? { ...st, status: 'ended', ended: now } : st;
}

// An outcome from a page: {kind: 'drill', drill, landed, reps} | {kind: 'take', song_id, mode, overall, feedback, id}
// | {kind: 'spot', id, passed}. It is stored on the step it belongs to (a missed spot arrives as you leave,
// after Next), and moves the session on when it completes the step on screen.
export function record(st, o) {
  if (!st || !o || (st.status !== 'running' && st.status !== 'break')) return st;
  const matches = (s) => (o.kind === 'drill' && s.kind === 'drill' && s.drill === o.drill)
    || (o.kind === 'spot' && s.kind === 'spot' && s.spot?.id === o.id)
    || (o.kind === 'take' && s.song_id === o.song_id && (s.kind === 'song' || (s.kind === 'blind' && o.mode !== 'loop')));
  const cur = st.status === 'running' ? st.steps[st.idx] : null;
  const { kind: _k, ...data } = o;
  if (cur && matches(cur) && !(cur.kind === 'spot' && !o.passed)) return advance(st, data);
  // Not the step on screen: keep it on the most recent earlier step it belongs to (never a later one).
  for (let i = Math.min(st.idx, st.steps.length - 1); i >= 0; i--) {
    if (matches(st.steps[i]) && (i < st.idx || cur)) return { ...st, out: { ...st.out, [i]: { ...(st.out[i] || {}), ...data } } };
  }
  return st;
}

// Persistence: one key per local date, so tomorrow starts fresh and yesterday's leftovers are cleared.
export function loadSession(storage, date = localDate()) {
  let st = null;
  try {
    for (let i = storage.length - 1; i >= 0; i--) {
      const k = storage.key(i);
      if (k && k.startsWith(KEY) && k !== KEY + date) storage.removeItem(k);
    }
    st = JSON.parse(storage.getItem(KEY + date) || 'null');
  } catch { st = null; }
  return st && st.v === 1 && st.date === date && Array.isArray(st.steps) ? st : null;
}
export function saveSession(storage, st) {
  try { if (st) storage.setItem(KEY + st.date, JSON.stringify(st)); else storage.removeItem(KEY + localDate()); } catch { /* full or private */ }
}

// The summary, in plain words. ctx: {voiceMin (minutes sung since the start), seen (the song's last seen-line
// full-run score before the blind run), tomorrow (WEEK entry)}. Never lyrics: titles and counts only.
export function summarize(st, { voiceMin = null, seen = null, tomorrow = null } = {}) {
  const at = (kind) => st.steps.map((s, i) => ({ s, o: st.out[i] || {} })).filter((x) => x.s.kind === kind);
  const drills = at('drill').filter((x) => x.s.drill !== 'siren' && fin(x.o.reps));
  const landed = drills.reduce((t, x) => t + (x.o.landed || 0), 0), reps = drills.reduce((t, x) => t + x.o.reps, 0);
  const spots = at('spot').filter((x) => x.o.passed != null);
  const passed = spots.filter((x) => x.o.passed).length;
  const blind = at('blind').map((x) => x.o).filter((o) => fin(o.overall)).pop() || null;
  const lines = [];
  if (fin(voiceMin)) lines.push(voiceMin < 0.5 ? 'You sang for less than a minute.' : `You sang for about ${Math.round(voiceMin)} minute${Math.round(voiceMin) === 1 ? '' : 's'}.`);
  if (drills.length) lines.push(`Drills: you landed ${landed} of ${reps} reps across ${drills.length} drill${drills.length > 1 ? 's' : ''}.`);
  if (spots.length) lines.push(`Spots: ${passed} of ${spots.length} landed 3 times in a row.`);
  if (blind) {
    const d = fin(seen) ? Math.round(blind.overall - seen) : null;
    lines.push(d == null ? `Your blind run scored ${Math.round(blind.overall)}.`
      : `Your blind run scored ${Math.round(blind.overall)}, against ${Math.round(seen)} last time with the line shown${d >= 0 ? ': the pitch is in your ear now, not just on the screen.' : `: ${-d} lower, which is normal when the line is hidden.`}`);
  }
  if (!lines.length) lines.push('Nothing was sung in this session yet.');
  let next;
  const missed = spots.length - passed;
  const blindStep = st.steps.find((s) => s.kind === 'blind');
  const songName = blindStep?.title.replace(/^Full run in Blind: /, '').replace(/ \(\d of \d\)$/, '');
  if (blind && fin(seen) && blind.overall < seen - 5) next = `Tomorrow: loop the hardest spot of ${songName} with Fade the line, then try another blind run.`;
  else if (missed > 0) next = 'Tomorrow: start with the spot that didn’t land yet. It comes back first in Today’s spots.';
  else if (reps >= 4 && landed / reps < 0.5) next = 'Tomorrow: repeat today’s drills at the same level before moving on.';
  else if (tomorrow) next = tomorrow.rest ? 'Tomorrow is a rest day: let your voice recover, or hum gently for 10 minutes.'
    : `Tomorrow is ${tomorrow.day}: ${tomorrow.drills.length ? `${tomorrow.drills.map((k) => DRILLS[k]?.title || k).join(' and ')}, then ` : ''}${tomorrow.focus.charAt(0).toLowerCase()}${tomorrow.focus.slice(1)}`;
  else next = 'Tomorrow: another short session. Little and often beats long and rare.';
  return { lines, next, drills: drills.length, landed, reps, spots: spots.length, passed, blind: blind ? Math.round(blind.overall) : null, seen: fin(seen) ? Math.round(seen) : null };
}

// What a step opens: {hash, session} (sessionStorage hints the pages already read, plus three new ones:
// pitchline.coachStart, pitchline.view = 'fade' | 'blind').
export function stepTarget(step, songs = []) {
  if (!step) return null;
  if (step.kind === 'drill') return { hash: `#/coach/${step.drill}`, session: { 'pitchline.coachStart': step.drill } };
  if (step.kind === 'spot') return deckTarget(step.spot, songOf(songs, step.song_id)?.duration);
  if (step.kind === 'song') {
    const tg = practiceTarget({ song_id: step.song_id, spot: step.spot || null, speed: step.speed, shift: step.shift });
    if (tg) tg.session['pitchline.view'] = 'fade';
    return tg;
  }
  if (step.kind === 'blind') {
    const tg = practiceTarget({ song_id: step.song_id, shift: step.shift });
    if (tg) tg.session['pitchline.view'] = 'blind';
    return tg;
  }
  return { hash: '#/session', session: {} };
}
