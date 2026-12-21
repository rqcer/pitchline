// Today's session, on screen: the entry card (Library and Coach), the slim bar in the sidebar while a session
// runs, and the #/session page (the plan, the break between the two parts, the summary).
// The plan and the state machine are pure (../session.js); this file only fetches, renders and navigates.
import { api } from '../api.js';
import { app, navigate } from '../main.js';
import { clear, h, icon, toast } from '../ui.js';
import { WEEK, advance, buildPlan, currentStep, endSession, loadSession, localDate, newSession, record, resume, saveSession, skip, stepTarget, summarize } from '../session.js';

export const name = 'session';

let st = null;        // today's session (localStorage, one key per date)
let planCache = null; // {date, at, plan}: the entry card's preview, rebuilt after a minute
const watchers = new Set(); // entry cards and the session page re-render when the state changes

function state() {
  if (!st || st.date !== localDate()) st = loadSession(localStorage);
  return st;
}
function commit(next) {
  st = next;
  saveSession(localStorage, st);
  renderBar();
  for (const fn of watchers) { try { fn(); } catch (e) { console.error(e); } }
}

async function fetchPlan() {
  if (planCache && planCache.date === localDate() && Date.now() - planCache.at < 60000) return planCache.plan;
  const [profile, drills, spots, voiceload, high] = await Promise.all([
    api.profile().catch(() => null),
    api.drills().catch(() => ({ sessions: [] })),
    api.spots(20).catch(() => ({ spots: [] })),
    api.voiceload().catch(() => null),
    api.high().catch(() => null),
  ]);
  const plan = buildPlan({ profile, sessions: drills.sessions || [], settings: app.settings, spots: spots.spots || [], voiceload, songs: app.songs, high, date: new Date() });
  plan.voiceMin = voiceload?.today_min ?? null;
  planCache = { date: localDate(), at: Date.now(), plan };
  return plan;
}

export async function startSession(part = 'all') {
  let plan;
  try { plan = await fetchPlan(); } catch (e) { toast(`Couldn’t plan today’s session: ${e.message}`, 'error'); return; }
  const v = await api.voiceload().catch(() => null); // fresh: the plan may be a minute old
  commit(newSession(plan, { part, startMin: v?.today_min ?? plan.voiceMin }));
  openStep();
}

// Open the page for the step on screen (the break and the summary live on #/session).
function openStep() {
  const s = state();
  const step = currentStep(s);
  const tg = step ? stepTarget(step, app.songs) : { hash: '#/session', session: {} };
  if (!tg) { commit(skip(s)); openStep(); return; } // its song is gone: move on
  for (const k of ['pitchline.coachStart', 'pitchline.view']) sessionStorage.removeItem(k); // an unused hint from an earlier step
  for (const [k, v] of Object.entries(tg.session)) sessionStorage.setItem(k, v);
  navigate(tg.hash);
}
const onPage = (step) => { const tg = step && stepTarget(step, app.songs); return !!tg && location.hash === tg.hash; };

// Outcomes arrive through the API calls the pages already make (Coach: saveDrill; practice: saveTake and
// the spots hook's spotResult). The step pointer moves on; you choose when to open the next page.
function onOutcome(o) {
  const s = state();
  if (!s) return;
  const next = record(s, o);
  if (next === s) return;
  const moved = next.idx !== s.idx || next.status !== s.status;
  commit(next);
  if (!moved) return;
  if (next.status === 'break') toast('Part 1 done. Take a break, or start part 2 from the session bar.', 'success', 6000);
  else if (next.status === 'done') toast('That’s today’s session. Your summary is ready in the session bar.', 'success', 6000);
  else toast(`Step done. Up next: ${currentStep(next).title}.`, 'success', 4000);
}
function wrap(fn, after) {
  const orig = api[fn];
  if (typeof orig !== 'function' || orig.sessionWrapped) return;
  api[fn] = async (...args) => {
    const r = await orig(...args);
    try { after(r, ...args); } catch (e) { console.warn('session', e); }
    return r;
  };
  api[fn].sessionWrapped = true;
}

// ---- the session bar (sidebar, app shell) ----
let barEl = null;
export function initSessionBar() {
  wrap('saveDrill', (r, rec) => rec && onOutcome({ kind: 'drill', drill: rec.drill, landed: rec.landed, reps: rec.reps }));
  wrap('saveTake', (r, t) => t && onOutcome({ kind: 'take', song_id: t.song_id, mode: t.mode, overall: t.overall, feedback: t.feedback, id: r?.id }));
  wrap('spotResult', (r, id, passed) => onOutcome({ kind: 'spot', id, passed: !!passed }));
  barEl = h('div', { id: 'session-bar', class: 'session-bar hidden', 'aria-live': 'polite' });
  document.getElementById('jobs-badge')?.before(barEl);
  window.addEventListener('hashchange', renderBar);
  renderBar();
}

function renderBar() {
  if (!barEl) return;
  const s = state();
  const live = s && (s.status === 'running' || s.status === 'break');
  barEl.classList.toggle('hidden', !live);
  clear(barEl);
  if (!live) return;
  const step = currentStep(s);
  const btn = (label, cls, fn, title) => h('button', { class: `btn sm ${cls}`, title, onclick: (e) => { e.currentTarget.blur(); fn(); } }, label);
  const n = s.steps.length - 1; // the summary isn't a step you do
  if (s.status === 'break') {
    barEl.append(h('div', { class: 'session-bar-head' }, icon('sparkle', 13), 'Today’s session'),
      h('div', { class: 'session-bar-title' }, 'Part 1 done. Come back later for part 2.'),
      h('div', { class: 'session-bar-btns' },
        btn('Start part 2', 'primary', () => { commit(resume(state())); openStep(); }),
        btn('End', 'ghost', () => { commit(endSession(state())); navigate('#/session'); })));
    return;
  }
  barEl.append(h('div', { class: 'session-bar-head' }, icon('sparkle', 13), `Step ${s.idx + 1} of ${n}`),
    h('div', { class: 'session-bar-title' }, step.title),
    h('div', { class: 'session-bar-btns' },
      onPage(step) ? null : btn('Open', 'primary', openStep, 'Go to this step'),
      btn('Next', onPage(step) ? 'primary' : '', () => { commit(advance(state(), { done: true })); openStep(); }, 'This step is done: on to the next'),
      btn('Skip', 'ghost', () => { commit(skip(state())); openStep(); }, 'Skip this step'),
      btn('End', 'ghost', () => { commit(endSession(state())); navigate('#/session'); }, 'End today’s session and see the summary')));
}

// ---- the entry card (top of the Library and the Coach) ----
export function sessionEntry() {
  const card = h('section', { class: 'card session-card', 'data-card': 'session' }, h('div', { class: 'dim small' }, 'Planning today’s session…'));
  let gone = false;
  const render = async () => {
    if (gone || !card.isConnected && card.dataset.drawn) { watchers.delete(render); gone = true; return; }
    card.dataset.drawn = '1';
    const s = state();
    if (s && (s.status === 'done' || s.status === 'ended')) {
      clear(card).append(h('div', { class: 'row between' },
        h('div', {}, h('div', { class: 'strong' }, icon('check', 14), ' Done today'), h('div', { class: 'dim small' }, 'Today’s session is finished. Nice work.')),
        h('button', { class: 'btn sm', onclick: () => navigate('#/session') }, 'See the summary')));
      return;
    }
    if (s) {
      const step = currentStep(s);
      clear(card).append(h('div', { class: 'row between' },
        h('div', {}, h('div', { class: 'strong' }, 'Today’s session'),
          h('div', { class: 'dim small' }, s.status === 'break' ? 'Part 1 is done. Part 2 (songs) is ready when you are.' : `Step ${s.idx + 1} of ${s.steps.length - 1}: ${step.title}`)),
        onPage(step) ? h('span', { class: 'chip' }, 'You’re on this step') // reopening would restart it
          : h('button', { class: 'btn primary', onclick: () => { if (s.status === 'break') commit(resume(state())); openStep(); } }, icon('play', 14), s.status === 'break' ? 'Start part 2' : 'Continue')));
      return;
    }
    let plan;
    try { plan = await fetchPlan(); } catch { clear(card).append(h('div', { class: 'dim small' }, 'Couldn’t plan today’s session just now.')); return; }
    if (gone || state()) { if (!gone && state()) render(); return; }
    const hasB = plan.steps.some((x) => x.block === 'B' && x.kind !== 'summary');
    const nd = plan.steps.filter((x) => x.kind === 'drill' && x.drill !== 'siren').length;
    const partA = nd ? `warm-up and ${nd === 1 ? 'a drill' : `${nd} drills`}` : 'warm-up';
    clear(card).append(
      h('div', { class: 'row between session-card-top' },
        h('div', {}, h('div', { class: 'strong' }, `Today’s session · ${plan.day}`),
          h('div', { class: 'dim small' }, plan.rest ? plan.focus
            : `${partA.charAt(0).toUpperCase()}${partA.slice(1)}, then ${hasB ? 'your songs' : 'a summary'}. ${plan.focus}`)),
        h('button', { class: 'btn primary', onclick: () => startSession('all') }, icon('play', 14), `Start today’s session (${plan.minutes} min)`)),
      plan.light ? h('p', { class: 'small coach-warn' }, 'Your voice has had a lot this week, so today’s plan is lighter.') : '', // '' not null: DOM append prints null as text
      hasB && !plan.rest ? h('div', { class: 'row gap session-parts' },
        h('button', { class: 'btn sm ghost', onclick: () => startSession('A') }, `Just part 1: ${partA} (${plan.minutesA} min)`),
        h('button', { class: 'btn sm ghost', onclick: () => startSession('B') }, `Just part 2: songs (${plan.minutesB} min)`)) : '');
  };
  watchers.add(render);
  render();
  return card;
}

// ---- #/session: the plan, the break and the summary ----
export async function mount(root) {
  let destroyed = false;
  const body = h('div', { class: 'session-page' });
  root.append(h('header', { class: 'page-head' }, h('div', {}, h('h1', {}, 'Today’s session'),
    h('p', { class: 'dim' }, 'Part 1: warm-up and two drills. Part 2: your hardest spots, one song with Fade the line, and a full run with the line hidden.'))), body);
  const draw = async () => {
    if (destroyed) return;
    const s = state();
    if (!s) { clear(body).append(sessionEntry()); return; }
    const marks = s.steps.slice(0, -1).map((step, i) => {
      const o = s.out[i] || {};
      const now = s.status === 'running' && i === s.idx;
      const what = o.skipped ? 'Skipped' : o.passed === true ? 'Landed' : o.passed === false ? 'Not yet'
        : Number.isFinite(o.reps) ? `${o.landed || 0} of ${o.reps} landed` : Number.isFinite(o.overall) ? `Score ${Math.round(o.overall)}` : i < s.idx ? 'Done' : now ? 'Now' : '';
      return h('li', { class: `session-step ${now ? 'now' : ''} ${i < s.idx ? 'past' : ''}` },
        h('span', { class: 'session-step-block' }, step.block === 'A' ? 'Part 1' : 'Part 2'),
        h('span', { class: 'grow' }, step.title), h('span', { class: 'dim small' }, what || `${step.minutes} min`));
    });
    const list = h('ol', { class: 'session-steps' }, marks);
    if (s.status === 'running' || s.status === 'break') {
      clear(body).append(sessionEntry(), h('section', { class: 'card' }, h('h3', {}, 'The plan'), list));
      return;
    }
    clear(body).append(h('section', { class: 'card' }, h('p', { class: 'dim small' }, 'Adding it up…')));
    // The summary: minutes sung since the start (voice load), the blind run against your last seen-line run.
    const [v, seen] = await Promise.all([api.voiceload().catch(() => null), seenScore(s)]);
    if (destroyed) return;
    const voiceMin = v && Number.isFinite(s.startMin) ? v.today_min - s.startMin : null;
    const tomorrow = WEEK[(new Date().getDay() + 1) % 7];
    const sum = summarize(s, { voiceMin, seen, tomorrow });
    clear(body).append(
      h('section', { class: 'card session-summary' },
        h('div', { class: 'row between' }, h('h3', {}, s.status === 'ended' ? 'You ended early: here’s what you did' : 'Done today'),
          h('span', { class: 'chip' }, `${s.day}${s.light ? ' · light day' : ''}`)),
        h('ul', { class: 'session-lines' }, sum.lines.map((t) => h('li', {}, t))),
        h('p', { class: 'session-next' }, icon('sparkle', 13), ' ', sum.next)),
      h('section', { class: 'card' }, h('h3', {}, 'What you did'), list),
      h('p', { class: 'dim small' }, 'Stop if anything hurts. A sip of water and a rest between the two parts help your voice.'));
  };
  watchers.add(draw);
  await draw();
  return () => { destroyed = true; watchers.delete(draw); };
}

// The song's last full run with the line shown (Full, or older takes that didn't record a mode), before the blind run.
async function seenScore(s) {
  const i = s.steps.findIndex((x, k) => x.kind === 'blind' && Number.isFinite((s.out[k] || {}).overall));
  if (i < 0) return null;
  const blind = s.out[i];
  try {
    const r = await api.takes(s.steps[i].song_id);
    const takes = Array.isArray(r) ? r : r?.takes || [];
    const mine = takes.find((t) => t.id === blind.id);
    const before = takes.filter((t) => t.mode !== 'loop' && (t.feedback == null || t.feedback === 'full') && t.id !== blind.id
      && (!mine || t.created < mine.created) && Number.isFinite(t.overall)).sort((a, b) => b.created - a.created);
    return before.length ? before[0].overall : null;
  } catch { return null; }
}
