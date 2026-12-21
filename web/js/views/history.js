// Progress: practice stats and every take, grouped by song.

import { api } from '../api.js';
import { app, navigate } from '../main.js';
import { clear, coverFor, dayStreak, fmtDate, h, icon, scoreColor } from '../ui.js';
import { bestCard } from '../besttake-card.js';
import { sparkline } from '../viz/charts.js';

export const name = 'history';

export async function mount(root) {
  root.append(h('header', { class: 'page-head' }, h('div', {}, h('h1', {}, 'Progress'),
    h('p', { class: 'sub' }, 'Every take you finish is scored and saved here.'))));
  const body = h('div', {});
  root.append(body);
  const { takes } = await api.recentTakes(200);
  if (!takes.length) {
    body.append(h('div', { class: 'empty' }, h('div', { class: 'empty-art' }, icon('history', 40)),
      h('h2', {}, 'No takes yet'), h('p', {}, 'Sing a song and press “Finish & score” to see your progress here.'),
      h('button', { class: 'btn primary', onclick: () => navigate('#/library') }, 'Pick a song')));
    return () => {};
  }
  const songs = new Map(app.songs.map((s) => [s.id, s]));
  const now = Date.now() / 1000;
  // The averages count full runs only, like Best below: sections (and a few seconds saved as one) stay out.
  const runs = takes.filter((t) => t.mode !== 'loop');
  const week = runs.filter((t) => now - t.created < 7 * 86400);
  const prevWeek = runs.filter((t) => now - t.created >= 7 * 86400 && now - t.created < 14 * 86400);
  const avg = (a) => (a.length ? Math.round(a.reduce((s, t) => s + (t.overall || 0), 0) / a.length) : null);
  const minutes = Math.round(takes.reduce((s, t) => s + (t.duration_sung || 0), 0) / 60);
  const streak = dayStreak(takes.map((t) => t.created));
  const wAvg = avg(week), pAvg = avg(prevWeek);
  body.append(h('div', { class: 'stat-row' },
    stat('Takes', takes.length),
    stat('Minutes sung', minutes),
    stat('Day streak', streak),
    stat('Avg score (7 days)', wAvg ?? '–', wAvg != null && pAvg != null ? `${wAvg - pAvg >= 0 ? '+' : ''}${wAvg - pAvg} vs last week` : null)));

  const bySong = new Map();
  for (const t of takes) {
    if (!bySong.has(t.song_id)) bySong.set(t.song_id, []);
    bySong.get(t.song_id).push(t);
  }
  const list = h('div', { class: 'hist-list' });
  const cards = [];
  const bests = (await api.bests().catch(() => ({ songs: {} }))).songs; // songs with a recording to build from
  for (const [songId, ts] of bySong) {
    const song = songs.get(songId) || { title: 'Removed song', artists: [] };
    const chrono = [...ts].sort((a, b) => a.created - b.created);
    const full = chrono.filter((t) => t.mode !== 'loop' && t.overall != null);
    const spark = h('canvas', { class: 'spark sm' });
    // Best counts full runs only (review7): a section, or a few seconds saved as one (polish8), would
    // otherwise become the song's Best. A song with only sections still shows its best section.
    const best = Math.max(...(full.length ? full : ts).map((t) => t.overall ?? 0));
    const card = bests[songId] ? bestCard(songId, bests[songId], { openTake: (id) => navigate(`#/results/${songId}/${id}`) }) : null;
    if (card) cards.push(card);
    const row = h('div', { class: 'hist-song' },
      h('div', { class: 'hist-head' },
        coverFor(song, 48),
        h('div', { class: 'grow' }, h('div', { class: 'strong' }, song.title), h('div', { class: 'dim small' }, (song.artists || []).join(', '))),
        spark,
        h('div', { class: 'hist-best' }, h('div', { class: 'dim small' }, 'Best'), h('div', { class: 'big', style: { color: scoreColor(best) } }, best)),
        songs.has(songId) ? h('button', { class: 'btn sm', onclick: () => navigate(`#/sing/${songId}`) }, icon('play', 13), 'Sing') : null),
      card,
      h('div', { class: 'hist-takes' }, ts.slice(0, 8).map((t) => h('button', {
        class: 'take-chip', onclick: () => navigate(`#/results/${songId}/${t.id}`), title: 'Open this take',
      }, h('span', { class: 'take-score', style: { color: scoreColor(t.overall) } }, t.overall ?? '–'),
      h('span', { class: 'dim small' }, `${fmtDate(t.created)}${t.mode === 'loop' ? ' · section' : ''}`)))));
    list.append(row);
    requestAnimationFrame(() => sparkline(spark, (full.length ? full : chrono).map((t) => t.overall ?? 0)));
  }
  body.append(list);
  return () => cards.forEach((c) => c.stop());
}

function stat(label, value, sub = null) {
  return h('div', { class: 'stat' }, h('div', { class: 'stat-val' }, value), h('div', { class: 'stat-label' }, label), sub ? h('div', { class: 'stat-sub' }, sub) : null);
}

export { clear };
