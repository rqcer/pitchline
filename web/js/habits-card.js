// "Same different note, every take" (habits.py): where several of your takes agree with each other
// and not with the original. Hidden until the engine answers, and when there is nothing to show.

import { h, icon } from './ui.js';

const mss = (t) => `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, '0')}`;

export function habitsCard(songId, { shift = 0, duration = Infinity, navigate }) {
  const card = h('section', { class: 'card habits-card', hidden: true });
  fetch(`/api/songs/${songId}/habits`).then((r) => (r.ok ? r.json() : null)).then((res) => {
    const list = (res?.habits || []).slice(0, 3);
    if (!list.length || (res.takes_used || 0) < 2) return;
    card.append(
      h('h3', {}, 'Same different note, every take'),
      h('ul', { class: 'habit-list', style: { listStyle: 'none', padding: '0', margin: '0 0 8px' } }, list.map((x) => h('li', { class: 'habit', style: { display: 'flex', gap: '12px', alignItems: 'center', justifyContent: 'space-between', padding: '6px 0' } },
        h('div', {}, h('span', { class: 'strong' }, mss(x.t0)), ' ', x.text),
        h('button', { class: 'btn sm', onclick: () => loopIt(x) }, icon('loop', 13), 'Loop it')))),
      h('p', { class: 'dim small' }, 'If you sing a harmony there on purpose, ignore it.'));
    card.hidden = false;
  }).catch(() => {});

  // The drill-this-spot mechanism (results.js drillSpot): 1 s either side at 90%, the original singer guiding.
  function loopIt(x) {
    sessionStorage.setItem('pitchline.loopSpan', JSON.stringify({ a: Math.max(0, x.t0 - 1), b: Math.min(duration, x.t1 + 1),
      focus: { s: x.t0, e: x.t1, midi: null }, label: 'this stretch', speed: '0.9' }));
    if (shift) sessionStorage.setItem('pitchline.shift', String(shift));
    localStorage.setItem('pitchline.guideSrc', 'original');
    sessionStorage.setItem('pitchline.hearGuide', '1'); // practice raises a 0 guide volume for this visit
    navigate(`#/sing/${songId}`);
  }
  return card;
}
