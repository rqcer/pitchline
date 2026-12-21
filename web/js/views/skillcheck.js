// The skill check's results (#/coach/check/<id>, or the latest at #/coach/check): where you stand against
// published studies of singers, what that means, what to work on, the details and the sources. Also the
// Profile page's history card (skillCheckCard). Scoring and the norms live in web/js/skillcheck.js; the
// check itself runs on the Coach page.

import { api } from '../api.js';
import { navigate } from '../main.js';
import { noteName } from '../music.js';
import { BAND_TEXT, IN_TUNE, NORMS, SOURCES, holdLine, metricLine, overallText, placements, trend, workOn } from '../skillcheck.js';
import { clear, h, icon } from '../ui.js';

export const name = 'skillcheck';

const DRILL_TITLE = { jumps: 'Land the jump', onsets: 'Clean starts', held: 'Steady long note', edge: 'Top of your range' };
const BAND_COLOR = { poor: 'var(--bad)', below: 'var(--ok)', typical: 'var(--accent-2)', above: 'var(--good)', top: 'var(--great)' };
const ORDER = ['note_err', 'note_precision', 'iv_err', 'iv_slope', 'mel_err', 'range_span'];
// The stretch of each ruler (in the metric's own units).
const DOMAIN = { matched: [0, 100], note_err: [0, 160], note_precision: [0, 160], iv_err: [0, 160], iv_slope: [0.5, 1.25], mel_err: [0, 220], range_span: [6, 32] };
const fmtDate = (t) => new Date(t * 1000).toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' });
const fmt = (k, v) => (v == null ? '–' : k === 'iv_slope' ? `${Math.round(v * 100)}%` : k === 'range_span' ? `${Math.round(v)} st` : k === 'matched' ? `${Math.round(v)}%` : `${Math.round(v)}¢`);
const bandChip = (b) => (b ? h('span', { class: 'sc-band', style: { '--c': BAND_COLOR[b] } }, BAND_TEXT[b]) : null);

export async function mount(root, [id] = []) {
  root.append(h('header', { class: 'page-head' }, h('div', {},
    h('h1', {}, 'Skill check'),
    h('p', { class: 'sub' }, 'Where your singing stands against published studies of singers, what that means, and what to work on.')),
  h('div', { class: 'row gap' },
    h('button', { class: 'btn', onclick: () => navigate('#/coach') }, 'Coach'),
    h('button', { class: 'btn primary', onclick: () => navigate('#/coach/skillcheck') }, icon('play', 14), 'Take a check'))));
  const body = h('div', { class: 'sc' }, h('div', { class: 'loading-page' }, h('div', { class: 'spinner' }), 'Loading your results…'));
  root.append(body);
  const checks = (await api.skillchecks().catch(() => ({ checks: [] }))).checks || [];
  const pick = id || checks[0]?.id;
  const check = pick ? await api.skillcheck(pick).catch(() => null) : null;
  clear(body);
  if (!check) {
    body.append(h('div', { class: 'empty' }, h('div', { class: 'empty-art' }, icon('flag', 36)),
      h('h2', {}, id ? 'That skill check isn’t here' : 'No skill check yet'),
      h('p', {}, 'A 5-minute standard test (single notes, jumps, new melodies, a long note and your range) shows where you stand against published studies of singers. Repeat it every week or two to see your trend.'),
      h('button', { class: 'btn primary', onclick: () => navigate('#/coach/skillcheck') }, 'Take the skill check')));
    return () => {};
  }
  const m = check.metrics || {}, p = placements(m);
  const prev = checks.find((c) => (c.created || 0) < check.created) || null;
  body.append(hero(check, m, p, prev), numbersCard(m, p), meaningCard(m, p), workCard(m), changesCard(check, checks), detailsCard(check), sourcesCard());
  return () => {};
}

// ---------- the headline: notes matched, placed on the published scale ----------
function hero(check, m, p, prev) {
  const d = prev && m.matched != null && prev.metrics?.matched != null ? Math.round(m.matched - prev.metrics.matched) : null;
  return h('section', { class: 'card sc-hero' },
    h('div', { class: 'sc-hero-top' },
      h('div', { class: 'sc-big' }, m.matched == null ? '–' : `${Math.round(m.matched)}%`),
      h('div', { class: 'grow' },
        h('div', { class: 'strong' }, 'of notes matched within a quarter-tone'),
        h('div', { class: 'dim small' }, `${fmtDate(check.created)} · ${Math.round((check.duration || 0) / 60)} min${check.complete ? '' : ' · incomplete'}`
          + (d == null ? '' : ` · ${Math.abs(d) < 8 ? 'about the same as' : d > 0 ? `up ${d} points from` : `down ${-d} points from`} your last check`)),
        h('div', { class: 'sc-hero-band' }, bandChip(p.overall), h('span', { class: 'small' }, overallText(p.overall))))),
    ruler('matched', m.matched),
    p.inaccurate || p.imprecise ? h('p', { class: 'small sc-flag' },
      p.inaccurate ? `On average your notes were over 100¢ ${m.note_bias < 0 ? 'flat' : 'sharp'}: what studies call inaccurate singing (13% of students). ` : '',
      p.imprecise ? 'Your tries at the same note were more than 100¢ apart: what studies call imprecise singing, which is common (56% of students). ' : '',
      'Both respond well to practice.') : null);
}

// A ruler with the published reference points and your value on it.
function ruler(key, v) {
  const n = NORMS[key], [lo, hi] = DOMAIN[key];
  const pos = (x) => `${(100 * (Math.max(lo, Math.min(hi, x)) - lo)) / (hi - lo)}%`;
  const better = n.better === 'higher' ? 'better →' : '← better';
  return h('div', { class: 'sc-ruler-wrap' },
    h('div', { class: 'sc-ruler' },
      n.refs.map((r) => h('div', { class: 'sc-tick', style: { left: pos(r.v) }, title: `${fmt(key, r.v)}: ${r.label}${r.src ? ` (${SOURCES[r.src].short})` : ''}` })),
      v == null ? null : h('div', { class: 'sc-you', style: { left: pos(v) }, title: `You: ${fmt(key, v)}` }, h('span', {}, `You ${fmt(key, v)}`))),
    h('div', { class: 'sc-legend' }, h('span', { class: 'sc-better' }, better),
      n.refs.map((r) => h('span', {}, h('b', {}, fmt(key, r.v)), ` ${r.label}`))));
}

// ---------- each measure against its norms ----------
function numbersCard(m, p) {
  const rows = ORDER.filter((k) => m[k] != null).map((k) => h('div', { class: 'sc-row' },
    h('div', { class: 'sc-row-head' }, h('span', { class: 'strong' }, NORMS[k].label), h('span', { class: 'sc-val' }, fmt(k, m[k])), bandChip(p[k])),
    ruler(k, m[k]),
    h('div', { class: 'small' }, metricLine(k, m))));
  const hold = holdLine(m);
  return h('section', { class: 'card sc-numbers' },
    h('h3', {}, 'Your numbers'),
    h('p', { class: 'dim small' }, 'Each measure against what published studies found. Hover a tick for its source.'),
    rows.length ? rows : h('p', { class: 'dim small' }, 'Not enough singing was heard to measure these.'),
    hold ? h('div', { class: 'sc-row' }, h('div', { class: 'sc-row-head' }, h('span', { class: 'strong' }, 'Long note'),
      h('span', { class: 'sc-val' }, m.hold_wobble == null ? '–' : `±${Math.round(m.hold_wobble)}¢`)), h('div', { class: 'small' }, hold)) : null);
}

// ---------- what this means ----------
function meaningCard(m, p) {
  const acc = m.note_err != null ? `Your single notes land ${Math.round(m.note_err)}¢ from the target on average (accuracy)` : null;
  const prec = m.note_precision != null ? `your two tries at the same note sit ${Math.round(m.note_precision)}¢ apart (precision)` : null;
  return h('section', { class: 'card sc-meaning' },
    h('h3', {}, 'What this means'),
    h('p', {}, overallText(p.overall), ' ', p.overall ? 'That is the middle of your five pitch measures (notes matched, single notes, consistency, jumps and new melodies), so one off day on one task doesn’t swing it.' : ''),
    h('p', {}, h('b', {}, 'Accuracy and precision are different skills. '),
      'Accuracy is how close you land on average; precision is how alike your tries at the same note are. In studies of untrained adults, imprecise singing is far more common than inaccurate singing (about 56% against 13% of students). ',
      acc && prec ? `${acc}, and ${prec}.` : acc ? `${acc}.` : ''),
    h('p', {}, h('b', {}, 'How the groups are defined. '),
      `“Typical” means within about a quarter of the average untrained adult in these studies. “Top group” means at the level of the best group a study reports (accurate, trained or professional singers). “Poor-pitch range” means past the cut-offs studies use for poor-pitch singing, about a semitone. A note counts as matched within ±${IN_TUNE}¢, a quarter-tone either side.`),
    h('p', { class: 'sc-caveat' }, h('b', {}, 'Treat the comparison as rough. '),
      'The studies used their own microphones, rooms, target sounds (recorded or synthetic voices, or plain tones) and pitch analysis, and their singers were mostly untrained students or online volunteers. Your mic, headphones and Pitchline’s pitch tracker add small differences of their own. Use this as a guide to where you are, not a diagnosis. The most reliable part is your own trend from check to check.'),
    h('p', { class: 'dim small' }, 'For a fair trend, take it every week or two at a similar time of day, after the same warm-up, with the same mic and headphones.'));
}

// ---------- what to work on ----------
function workCard(m) {
  const items = workOn(m);
  return h('section', { class: 'card sc-work' },
    h('h3', {}, 'What to work on'),
    items.length ? items.map((it, i) => h('div', { class: 'sc-item' },
      h('div', { class: 'coach-num' }, i + 1),
      h('div', { class: 'grow' }, h('div', { class: 'strong' }, it.title), h('div', { class: 'small' }, it.detail)),
      h('button', { class: 'btn sm', onclick: () => navigate(`#/coach/${it.drill}`) }, icon('play', 12), DRILL_TITLE[it.drill] || 'Coach')))
      : h('p', { class: 'small' }, 'Nothing stands out against the norms. Keep up the Coach routine and your songs, and check again in a week or two.'));
}

// ---------- since last time ----------
function changesCard(check, checks) {
  const upto = checks.filter((c) => (c.created || 0) <= check.created);
  const tr = trend(upto);
  if (!tr.changes.length) return null;
  const word = { better: 'better', worse: 'worse', same: 'about the same' };
  return h('section', { class: 'card sc-changes' },
    h('h3', {}, 'Since your last check'),
    h('div', { class: 'sc-change-list' }, tr.changes.map((c) => h('div', { class: `sc-change ${c.verdict}` },
      h('span', {}, NORMS[c.key]?.label || (c.key === 'hold_wobble' ? 'Long-note wobble' : c.key)),
      h('span', { class: 'dim' }, `${fmt(c.key, c.from)} → `), h('b', {}, fmt(c.key, c.to)), h('span', { class: 'small' }, ` ${word[c.verdict]}`)))),
    h('p', { class: 'dim small' }, 'Small changes are within the check’s own noise and read as “about the same”. Your full history is on the Profile page.'));
}

// ---------- the details ----------
function detailsCard(check) {
  const tr = check.trials || [];
  if (!tr.length) return null;
  const c = (v) => (v == null ? '–' : `${v > 0 ? '+' : ''}${Math.round(v)}¢`);
  const notes = tr.filter((t) => t.task === 'notes');
  const byTarget = [...new Set(notes.map((t) => t.targets[0]))].sort((a, b) => a - b)
    .map((midi) => h('tr', {}, h('td', {}, noteName(midi)), ...notes.filter((t) => t.targets[0] === midi).map((t) => h('td', {}, c(t.errs[0])))));
  const ivName = (T) => `${T > 0 ? '↑' : '↓'} ${Math.abs(T / 100)} st`;
  const jumps = tr.filter((t) => t.task === 'intervals').map((t) => {
    const mv = t.moves?.[0] || {};
    return h('span', { class: `chip ${mv.dirOk === false ? 'sc-wrong' : ''}` }, `${ivName(mv.T)}: ${mv.sung == null ? 'missed' : mv.dirOk === false ? 'wrong way' : c(Math.sign(mv.T) * mv.err)}`);
  });
  const mel = tr.filter((t) => t.task === 'melody').map((t, i) => {
    const heard = t.errs.filter((e) => e != null), inTune = heard.filter((e) => Math.abs(e) <= IN_TUNE).length;
    const wrong = (t.moves || []).filter((x) => x.dirOk === false).length;
    return h('span', { class: 'chip' }, `Tune ${i + 1}: ${inTune}/${t.errs.length} in tune${wrong ? `, ${wrong} wrong turn${wrong > 1 ? 's' : ''}` : ''}`);
  });
  const holds = tr.filter((t) => t.task === 'hold').map((t) => h('span', { class: 'chip' },
    t.errs[0] == null ? 'not heard' : `${noteName(t.targets[0])}: ${c(t.errs[0])}, ${t.change > 0 ? '+' : ''}${Math.round(t.change)}¢ start→end, ±${Math.round(t.wobble)}¢`));
  const range = tr.filter((t) => t.task === 'range').map((t) => h('span', { class: 'chip' },
    t.edge == null ? 'not heard' : `${t.dir < 0 ? 'Lowest' : 'Highest'} easy note ${noteName(Math.round(t.edge))}${t.held ? '' : ' (no steady hold)'}`));
  return h('section', { class: 'card sc-details' },
    h('details', {},
      h('summary', {}, h('span', { class: 'strong' }, 'The details'), h('span', { class: 'dim small' }, ' · every trial')),
      h('div', { class: 'pf-sub' }, 'Single notes: your two tries at each (cents from the note, + sharp, − flat)'),
      h('table', { class: 'pf-table sc-table' }, h('thead', {}, h('tr', {}, h('th', {}, 'Note'), h('th', {}, '1st'), h('th', {}, '2nd'))), h('tbody', {}, byTarget)),
      h('div', { class: 'pf-sub' }, 'Jumps: how far off its size each came out (− too small, + too big)'), h('div', { class: 'sc-chips' }, jumps),
      h('div', { class: 'pf-sub' }, 'New melodies'), h('div', { class: 'sc-chips' }, mel),
      h('div', { class: 'pf-sub' }, 'Long notes'), h('div', { class: 'sc-chips' }, holds),
      h('div', { class: 'pf-sub' }, 'Range'), h('div', { class: 'sc-chips' }, range)));
}

function sourcesCard() {
  return h('section', { class: 'fine sc-sources' },
    h('p', {}, 'The tasks follow the Seattle Singing Accuracy Protocol and the Sung Performance Battery. Each note is measured on its steady middle, octave-flexibly, as in those studies. Targets are a synthetic sung “ah” in your own octave, because people match a voice more accurately than a plain tone. Sources:'),
    h('ul', {}, Object.values(SOURCES).map((s) => h('li', {}, s.full))));
}

// ---------- the Profile page's history card ----------
export function skillCheckCard() {
  const card = h('section', { class: 'card sc-hist' }, h('h3', {}, 'Skill checks'), h('p', { class: 'dim small' }, 'Loading…'));
  api.skillchecks().then((r) => fillHistory(card, r.checks || [])).catch(() => fillHistory(card, []));
  return card;
}

function fillHistory(card, checks) {
  clear(card).append(h('h3', {}, 'Skill checks'));
  if (!checks.length) {
    card.append(h('p', { class: 'small' }, 'A 5-minute standard test that places you against published studies of singers: single notes, jumps, new melodies, a long note and your range. Take it every week or two to track your level.'),
      h('button', { class: 'btn sm primary', onclick: () => navigate('#/coach/skillcheck') }, icon('play', 12), 'Take the skill check'));
    return;
  }
  const last = checks[0], p = placements(last.metrics), tr = trend(checks);
  const ch = tr.changes.find((c) => c.key === 'matched');
  const canvas = h('canvas', { class: 'sc-trend' });
  card.append(
    h('p', { class: 'small' }, `Latest (${fmtDate(last.created)}): `, h('b', {}, last.metrics.matched == null ? 'incomplete' : `${Math.round(last.metrics.matched)}% of notes matched`),
      p.overall ? ` · ${BAND_TEXT[p.overall].toLowerCase()} overall` : '',
      ch ? ` · ${ch.verdict === 'same' ? 'about the same as' : ch.verdict === 'better' ? `up ${Math.round(ch.delta)} points from` : `down ${Math.round(-ch.delta)} points from`} the check before` : ''),
    tr.points.length > 1 ? canvas : null,
    h('div', { class: 'sc-hist-list' }, checks.slice(0, 8).map((c) => {
      const cp = placements(c.metrics);
      return h('button', { class: 'sc-hist-row', onclick: () => navigate(`#/coach/check/${c.id}`) },
        h('span', { class: 'sc-hist-date' }, fmtDate(c.created)),
        h('span', { class: 'strong' }, fmt('matched', c.metrics.matched)),
        h('span', { class: 'dim small grow' }, `notes ${fmt('note_err', c.metrics.note_err)} · jumps ${fmt('iv_err', c.metrics.iv_err)} · range ${fmt('range_span', c.metrics.range_span)}`),
        bandChip(cp.overall));
    })),
    h('div', { class: 'row gap' }, h('button', { class: 'btn sm', onclick: () => navigate('#/coach/skillcheck') }, icon('play', 12), 'Take it again'),
      h('button', { class: 'btn sm ghost', onclick: () => navigate(`#/coach/check/${last.id}`) }, 'Latest results')));
  if (tr.points.length > 1) {
    const ro = new ResizeObserver(() => (canvas.isConnected ? drawHistory(canvas, tr.points) : ro.disconnect()));
    ro.observe(canvas);
  }
}

// Notes matched over your checks, with dashed lines at the published reference points.
function drawHistory(canvas, pts) {
  const r = canvas.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
  if (!r.width) return;
  canvas.width = Math.round(r.width * dpr); canvas.height = Math.round(r.height * dpr);
  const g = canvas.getContext('2d'), w = r.width, ht = r.height;
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, ht);
  const vals = pts.map((q) => q.matched).filter((v) => v != null);
  const lo = Math.max(0, Math.min(50, ...vals) - 5), hi = 100;
  const L = 34, R = 132, T = 8, B = 18;
  const x = (i) => L + (pts.length === 1 ? 0.5 : i / (pts.length - 1)) * (w - L - R), y = (v) => T + (1 - (v - lo) / (hi - lo)) * (ht - T - B);
  g.font = '10px -apple-system, system-ui, sans-serif';
  let lastY = -99;
  for (const ref of [...NORMS.matched.refs].sort((a, b) => b.v - a.v)) {
    if (ref.v < lo) continue;
    g.strokeStyle = 'rgba(154,163,181,0.45)'; g.setLineDash([4, 4]);
    g.beginPath(); g.moveTo(L, y(ref.v)); g.lineTo(w - R, y(ref.v)); g.stroke(); g.setLineDash([]);
    if (y(ref.v) - lastY < 12) continue; // lines closer than a label: label the higher one only
    lastY = y(ref.v);
    g.fillStyle = 'rgba(154,163,181,0.85)'; g.textAlign = 'left';
    g.fillText(`${ref.v}% ${ref.label}`.slice(0, 24), w - R + 6, y(ref.v) + 3);
  }
  g.fillStyle = 'rgba(154,163,181,0.85)'; g.textAlign = 'right';
  for (const v of [Math.ceil(lo / 10) * 10, 100]) g.fillText(`${v}%`, L - 4, y(v) + 3);
  g.beginPath();
  let started = false;
  pts.forEach((q, i) => { if (q.matched == null) return; if (started) g.lineTo(x(i), y(q.matched)); else { g.moveTo(x(i), y(q.matched)); started = true; } });
  g.strokeStyle = '#a99fff'; g.lineWidth = 2.5; g.stroke();
  pts.forEach((q, i) => {
    if (q.matched == null) return;
    g.beginPath(); g.arc(x(i), y(q.matched), 3.5, 0, Math.PI * 2); g.fillStyle = '#e9ecf2'; g.fill();
  });
  g.fillStyle = 'rgba(154,163,181,0.85)'; g.textAlign = 'left'; g.fillText('first check', L, ht - 5);
  g.textAlign = 'right'; g.fillText('latest', w - R, ht - 5);
}
