// Small calm cards that put your level in the everyday loop: "Your progress" under a take's score,
// and "What to practise next" on the library page. Both read GET /api/profile (the Profile page's
// own numbers and plan), so there is no second copy of the logic.

import { app, navigate } from '../main.js';
import { fmtTime } from '../music.js';
import { LEVEL_COLORS, levelSummary, levelOf, nextUp, practiceTarget, skillValueText, stepText, suggestionText } from '../skills.js';
import { coverFor, h, icon } from '../ui.js';
import { DRILLS, drillForSkill } from '../coach.js';

async function getProfile(takeId) {
  const res = await fetch(`/api/profile${takeId ? `?take=${encodeURIComponent(takeId)}` : ''}`, { headers: { 'X-Pitchline': '1' } });
  if (!res.ok) throw new Error(`${res.status}`);
  return res.json();
}

// Open a plan item or next step on the practice screen (loop line / key change via sessionStorage).
export function openPractice(item) {
  const tg = practiceTarget(item);
  if (!tg) return;
  for (const [k, v] of Object.entries(tg.session)) sessionStorage.setItem(k, v);
  navigate(tg.hash);
}

const songReady = (id) => app.songs.some((s) => s.id === id && s.status === 'ready');

// The card under a take's score. `waiting` shows "updating…" while the precise re-measure runs
// (the page remounts, and this is built again, once the refined score lands).
export function progressCard(takeId, songId, { waiting = false } = {}) {
  const card = h('section', { class: 'card prog-card' }, h('h3', {}, 'Your progress'));
  if (waiting) { card.append(h('p', { class: 'dim small' }, 'Updating once your pitch is re-measured…')); return card; }
  if (!takeId) return null;
  const body = h('div', { class: 'prog-body' }, h('p', { class: 'dim small' }, 'Working it out…'));
  card.append(body);
  getProfile(takeId).then((p) => {
    const prog = p.progress;
    const sum = prog && levelSummary(prog);
    if (!sum) { card.remove(); return; }
    const color = LEVEL_COLORS[levelOf(prog.level.index).i];
    const parts = [];
    parts.push(h('div', { class: 'prog-level' },
      h('span', { class: 'prog-name', style: { color } }, sum.name),
      sum.next ? h('span', { class: 'dim small' }, `${sum.pct}% of the way to ${sum.next}`) : h('span', { class: 'dim small' }, 'Top of the scale'),
      sum.change ? h('span', { class: `prog-delta ${sum.delta > 0 ? 'up' : ''}`, title: 'How this take moved your level, in points on the way to the next one' }, sum.change) : null));
    parts.push(h('div', { class: 'prog-bar' }, h('i', { style: { width: `${sum.next ? sum.pct : 100}%`, background: color } })));
    if (sum.note) parts.push(h('p', { class: 'dim small prog-note' }, sum.note));
    const sk = (k) => prog.skills.find((s) => s.key === k);
    const best = sk(prog.best), needs = sk(prog.needs);
    if (best && needs) {
      parts.push(h('div', { class: 'prog-skills' },
        h('div', {}, h('span', { class: 'prog-tag good' }, 'Showed best'), ` ${best.label}: ${skillValueText(best)}`),
        h('div', {}, h('span', { class: 'prog-tag' }, 'Needs work'), ` ${needs.label}: ${skillValueText(needs)}`)));
    }
    const step = stepText(prog.next, '', fmtTime);
    const target = prog.next && practiceTarget(prog.next);
    parts.push(h('div', { class: 'prog-next' },
      h('div', { class: 'prog-next-label' }, 'Next step'),
      step ? h('div', {}, h('div', { class: 'strong' }, step.title), h('div', { class: 'dim small' }, step.detail)) : h('div', { class: 'dim small' }, 'Sing it again, or pick another song you know.'),
      h('button', { class: 'btn sm primary', disabled: !!step && (!target || !songReady(prog.next.song_id)),
        onclick: () => (step ? openPractice(prog.next) : navigate(`#/sing/${songId}`)) }, icon(step && prog.next.kind === 'loop' ? 'loop' : 'play', 13), step ? step.button : 'Sing again')));
    // When the next step is about jumps, starts or long notes, the Coach has a 2-minute drill for it.
    const drill = prog.next?.spot?.kind === 'jump' ? 'jumps' : drillForSkill(prog.needs);
    if (drill && drill !== 'edge') {
      parts.push(h('div', { class: 'small prog-drill' }, 'Or warm it up away from the song: ',
        h('a', { href: `#/coach/${drill}` }, `${DRILLS[drill].title} on the Coach page`)));
    }
    body.replaceChildren(...parts);
  }).catch(() => card.remove());
  return card;
}

// A compact strip for the library: up to three suggestions from the profile plan. Fills itself in
// (and stays empty if there's no plan yet), so the library never waits on it.
export function practiceStrip() {
  const strip = h('section', { class: 'next-strip', hidden: true });
  getProfile().then((p) => {
    const items = nextUp(p.plan, 3, songReady);
    if (!items.length) return;
    strip.replaceChildren(h('div', { class: 'next-head' }, h('h3', {}, 'What to practise next'), h('a', { href: '#/profile', class: 'dim small' }, 'Your plan')),
      h('div', { class: 'next-items' }, items.map((a) => {
        const song = app.songs.find((s) => s.id === a.song_id);
        const t = suggestionText(a);
        return h('button', { class: 'next-item', onclick: () => openPractice(a), title: 'Start practising' },
          coverFor(song, 44),
          h('div', { class: 'next-meta' }, h('div', { class: 'strong next-title' }, song?.title || 'Song'),
            h('div', { class: 'dim small' }, t.what), h('div', { class: 'small next-where' }, t.where)),
          icon(a.kind === 'loop' ? 'loop' : 'play', 16));
      })));
    strip.hidden = false;
  }).catch(() => {});
  return strip;
}
