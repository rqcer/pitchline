// The "Your best version" card (History). Nothing plays until you press play.

import { api } from './api.js';
import { describe } from './besttake.js';
import { fmtDate, h, icon, scoreColor, toast } from './ui.js';

export function bestCard(songId, versions, { openTake }) {
  const card = h('div', { class: 'best-card' });
  let cur = versions[0];
  let audio = null;
  let timer = null;
  let dead = false;
  let failures = 0, gaveUp = false;

  const stop = () => { if (audio) { audio.pause(); audio = null; } };
  const poll = async () => {
    clearTimeout(timer);
    try { versions = (await api.songBest(songId)).versions; failures = 0; } catch {
      // A network blip used to end the poll and leave "Putting your best lines together…" up for good:
      // retry with a growing wait, then say so and let the button build again.
      if (dead) return;
      if (++failures <= 6) { timer = setTimeout(poll, Math.min(1000 * 2 ** failures, 15000)); return; }
      gaveUp = true; failures = 0;
      if (cur.job) cur = { ...cur, job: null };   // the stale "building" state no longer applies
      draw();
      return;
    }
    if (dead) return;
    gaveUp = false;
    // Every take with a recording can be deleted while the card is open: no version is left, so hide the card
    // instead of drawing nothing (describe(undefined) threw).
    if (!versions.length) { card.replaceChildren(); return; }
    cur = versions.find((v) => v.shift === cur.shift) || versions[0];
    draw();
    if (cur.job?.status === 'building') timer = setTimeout(poll, 1000);
  };
  const build = async () => {
    try {
      versions = (await api.buildBest(songId, cur.shift)).versions;
      if (!versions.length) { card.replaceChildren(); return; }
      cur = versions.find((v) => v.shift === cur.shift) || versions[0];
      stop();
      draw();
      timer = setTimeout(poll, 800);
    } catch (e) { toast(e.message, 'error'); }
  };
  const play = () => {
    if (audio) { stop(); draw(); return; }
    // The key in the URL keeps the browser from replaying an older build after an update.
    audio = new Audio(`/api/songs/${songId}/best/audio?shift=${cur.shift}&v=${cur.key}`);
    audio.addEventListener('ended', () => { audio = null; draw(); });
    audio.addEventListener('error', () => { audio = null; draw(); toast('Could not play your best version.', 'error'); });
    audio.play().catch(() => { audio = null; draw(); });
    draw();
  };

  function draw() {
    const d = describe(cur);
    const playing = !!audio;
    const main = d.action === 'play' || d.action === 'update'
      ? h('button', { class: 'btn sm primary', onclick: play, title: 'Your best take of each line, over the instrumental' },
        icon(playing ? 'pause' : 'play', 13), playing ? 'Stop' : 'Play')
      : d.action === 'build'
        ? h('button', { class: 'btn sm primary', onclick: build }, 'Put it together')
        : h('span', { class: 'dim small' }, d.note);
    const keys = versions.length > 1
      ? h('select', { class: 'select sm', onchange: (e) => { stop(); cur = versions.find((v) => String(v.shift) === e.target.value); draw(); } },
        versions.map((v) => h('option', { value: String(v.shift), selected: v.shift === cur.shift }, `Key ${v.shift > 0 ? '+' : ''}${v.shift} (${v.lines_sung}/${v.lines_total} lines)`)))
      : (cur.shift ? h('span', { class: 'chip' }, `Key ${cur.shift > 0 ? '+' : ''}${cur.shift}`) : null);
    card.replaceChildren(...[
      h('div', { class: 'row gap best-head' },
        h('div', { class: 'grow' }, h('div', { class: 'strong' }, 'Your best version'),
          h('div', { class: 'dim small' }, `${d.summary}. Your own voice as sung, no tuning or effects.`)),
        keys, d.action === 'update' ? h('button', { class: 'btn sm', onclick: build }, 'Update') : null, main),
      d.action === 'update' || (d.note && d.action === 'play') ? h('div', { class: 'dim small' }, d.note) : null,
      cur.job?.status === 'error' ? h('div', { class: 'small', style: { color: '#fca5a5' } }, d.note) : null,
      gaveUp ? h('div', { class: 'small', style: { color: '#fca5a5' } }, 'Lost touch with the engine while this was building. It may have finished: reopen this page, or press the button to put it together again.') : null,
      d.unsung ? h('div', { class: 'dim small' }, d.unsung) : null,
      h('div', { class: 'hist-takes' }, cur.contributors.map((c) => h('button', {
        class: 'take-chip', onclick: () => openTake(c.take), title: 'Open this take',
      }, h('span', { class: 'take-score', style: { color: scoreColor(c.overall) } }, c.overall ?? '–'),
      h('span', { class: 'dim small' }, `${fmtDate(c.created)} · ${c.lines} line${c.lines === 1 ? '' : 's'}`)))),
    ].filter(Boolean));
  }
  draw();
  if (cur.job?.status === 'building') timer = setTimeout(poll, 1000);
  card.stop = () => { dead = true; clearTimeout(timer); stop(); };
  return card;
}
