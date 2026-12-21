// Your singing profile: your level, what you're good at, what to work on, and what to do next,
// built from every take you've sung (the engine recomputes it all from your saved pitch lines).

import { app, navigate } from '../main.js';
import { fmtTime, noteName } from '../music.js';
import { LEVEL_COLORS, LEVELS, SKILL_UNITS, levelOf, practiceTarget, signedCents, trackFraction } from '../skills.js';
import { clear, coverFor, h, icon, scoreColor } from '../ui.js';
import { SkillRadar, TrendChart, VoiceMap } from '../viz/profile-charts.js';
import { jumpMap } from '../viz/profile-charts.js';
import { SIZE_HINTS, binName, jumpHeadline, slopeLine, spotText, trendText } from '../jumps.js';
import { ladderSpan } from '../drill.js';
import { drillForWarmup } from '../coach.js';
import { skillCheckCard } from './skillcheck.js';
import { edgeLine, ladderRows, passaggioLine, shiftLine, stripBars } from '../highnotes.js';

export const name = 'profile';

const UNITS = SKILL_UNITS;
const KIND_ICON = { warmup: 'sparkle', loop: 'loop', song: 'play' };

async function fetchProfile() {
  const res = await fetch('/api/profile', { headers: { 'X-Pitchline': '1' } });
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new Error((data && data.detail) || `${res.status} ${res.statusText}`);
  return data;
}

export async function mount(root) {
  root.append(h('header', { class: 'page-head' }, h('div', {}, h('h1', {}, 'Your singing profile'),
    h('p', { class: 'sub' }, 'Your level, what you do well, what to work on and what to practise next, from every take you’ve sung.'))));
  const body = h('div', { class: 'pf' }, h('div', { class: 'loading-page' }, h('div', { class: 'spinner' }), 'Reading your takes…'));
  root.append(body);
  const p = await fetchProfile();
  clear(body);
  if (!p.level) {
    body.append(h('div', { class: 'empty' }, h('div', { class: 'empty-art' }, icon('mic', 40)),
      h('h2', {}, 'Your profile builds as you sing'),
      h('p', {}, 'Sing a song you know and finish the take. After a few songs you’ll see your level, your strengths, what to work on and a practice plan here.'),
      h('button', { class: 'btn primary', onclick: () => navigate('#/library') }, 'Pick a song')),
    skillCheckCard()); // the skill check doesn't need any takes
    return () => {};
  }
  const titles = Object.fromEntries([...(p.songs || []), ...app.songs.map((s) => ({ song_id: s.id, title: s.title }))].map((s) => [s.song_id, s.title]));
  const charts = [];
  const skills = p.skills.map((s) => ({ ...s, display: s.value == null ? '–' : s.key === 'expression' ? `${Math.round(s.value)}/100` : `${Math.round(s.value)}% ${UNITS[s.key]}` }));

  body.append(
    hero(p),
    h('div', { class: 'pf-grid' }, skillsCard(skills, charts, p.pitch_blind), findingsCard(p)),
    planCard(p),
    highNotesCard(p, titles),
    jumpsCard(p, titles),
    skillCheckCard(),
    h('div', { class: 'pf-grid' }, voiceCard(p, charts), tendenciesCard(p)),
    h('div', { class: 'pf-grid' }, progressCard(p, charts, titles), songsCard(p)),
    suggestionsCard(p),
    h('div', { class: 'pf-grid' }, warmupsCard(p), detailsCard(p)),
    howCard(p));
  requestAnimationFrame(() => charts.forEach((c) => c.draw()));
  return () => charts.forEach((c) => c.destroy());
}

// ---------- level ----------
function hero(p) {
  const L = p.level;
  const lv = levelOf(L.index);
  const conf = L.confidence;
  const track = h('div', { class: 'pf-track' },
    LEVELS.map((n, i) => h('div', { class: `pf-seg ${i === lv.i ? 'on' : ''}`, style: { '--c': LEVEL_COLORS[i] } }, h('span', {}, n))),
    h('div', { class: 'pf-marker', style: { left: `${trackFraction(L.index) * 100}%`, '--c': lv.color } }));
  const toNext = L.next ? h('div', { class: 'pf-next' },
    h('div', { class: 'pf-next-title' }, `To reach ${L.next}`),
    L.toNext.map((c) => h('div', { class: `pf-crit ${c.met ? 'met' : ''}` },
      h('span', { class: 'pf-crit-icon' }, c.met ? icon('check', 12) : null),
      h('span', { class: 'grow' }, c.label),
      h('span', { class: 'pf-crit-val' }, `${Math.round(c.value)}%`, h('span', { class: 'dim' }, ` / ${c.need}%`)))),
    h('div', { class: 'dim small' }, 'Pitch counts 60%, long notes and entrances 20% each.'))
    : h('div', { class: 'pf-next' }, h('div', { class: 'pf-next-title' }, 'Top of the scale'),
      h('div', { class: 'dim small' }, 'Keep it there across new songs and keys.'));
  return h('section', { class: 'card pf-hero' },
    h('div', { class: 'pf-level' },
      h('div', { class: 'pf-eyebrow' }, 'Your level'),
      h('div', { class: 'pf-level-name', style: { color: lv.color } }, lv.name),
      h('p', { class: 'pf-meaning' }, L.meaning),
      track,
      h('div', { class: 'pf-progress dim small' }, lv.next ? `${Math.round(lv.progress * 100)}% of the way from ${lv.name} to ${lv.next}` : 'Advanced'),
      h('div', { class: 'pf-conf' },
        h('span', { class: `pill pf-conf-${conf.label}` }, `${conf.label[0].toUpperCase()}${conf.label.slice(1)} confidence`),
        h('span', { class: 'dim small' }, conf.summary, L.boundary ? ` ${L.boundary}` : ''))),
    toNext);
}

// ---------- skills ----------
function skillsCard(skills, charts, blind) {
  const canvas = h('canvas', { class: 'pf-radar' });
  charts.push(new SkillRadar(canvas, skills));
  const rows = skills.flatMap((s) => {
    const lv = levelOf(s.index);
    const row = h('div', { class: 'pf-skill' },
      h('div', { class: 'pf-skill-top' },
        h('span', { class: 'pf-skill-name' }, s.label, s.inLevel ? h('span', { class: 'pf-in-level', title: 'Counts toward your level' }, '●') : null),
        h('span', { class: 'pf-skill-val' }, s.display),
        lv ? h('span', { class: 'tag', style: { color: lv.color } }, lv.name) : h('span', { class: 'tag dim' }, 'n/a')),
      h('div', { class: 'pf-skill-bar' },
        h('div', { class: 'pf-skill-fill', style: { width: `${trackFraction(s.index) * 100}%`, background: lv?.color || 'var(--muted)' } }),
        [1, 2, 3].map((k) => h('i', { style: { left: `${k * 25}%` } }))),
      h('div', { class: 'dim small' }, s.what));
    return s.key === 'pitch' && blind ? [row, blindPitchRow(blind, s.value)] : [row];
  });
  return h('section', { class: 'card pf-skills' }, h('h3', {}, 'Skills'), canvas, h('div', { class: 'pf-skill-list' }, rows),
    h('div', { class: 'fine' }, '● counts toward your level. Ticks mark where Developing, Intermediate and Advanced start.'));
}

// Pitch over takes sung with your line and the tuner hidden (practice "Blind"): same measure, not part of the level.
function blindPitchRow(b, shown) {
  const gap = shown != null ? Math.round(b.value) - Math.round(shown) : null;
  const cmp = gap == null ? '' : gap === 0 ? ' · the same as with the line' : ` · ${Math.abs(gap)} ${gap < 0 ? 'below' : 'above'} Pitch`;
  return h('div', { class: 'pf-skill' },
    h('div', { class: 'pf-skill-top' },
      h('span', { class: 'pf-skill-name' }, 'Pitch (blind)'),
      h('span', { class: 'pf-skill-val' }, `${Math.round(b.value)}% ${UNITS.pitch}`)),
    h('div', { class: 'dim small' }, `From ${b.takes} blind take${b.takes === 1 ? '' : 's'}${cmp}. How you sing when you can’t see your line. Not part of your level.`));
}

// ---------- strengths and weak spots ----------
function findingsCard(p) {
  const weak = p.weaknesses || [];
  return h('section', { class: 'card pf-findings insights' },
    h('h3', {}, 'What you do well'),
    (p.strengths || []).length ? h('ul', {}, p.strengths.map((f) => finding(f, 'good'))) : h('p', { class: 'dim' }, 'Sing a few more songs to see your strengths.'),
    h('h3', { class: 'pf-h3-gap' }, 'What to work on'),
    weak.length ? h('ul', {}, weak.slice(0, 3).map((f) => finding(f, 'tip'))) : h('p', { class: 'dim' }, 'Nothing stands out: keep singing new songs to find your next step.'),
    weak.length > 3 ? h('details', { class: 'pf-more' }, h('summary', {}, `Also worth a look (${weak.length - 3})`),
      h('ul', {}, weak.slice(3).map((f) => finding(f, 'tip')))) : null);
}

function finding(f, kind) {
  return h('li', { class: `ins ${kind}` },
    h('span', { class: 'ins-dot' }, kind === 'good' ? icon('check', 13) : icon('sparkle', 12)),
    h('div', { class: 'grow' }, h('div', { class: 'ins-title' }, f.title), h('div', { class: 'ins-detail' }, f.detail),
      (f.evidence || []).length ? h('div', { class: 'pf-evidence' }, f.evidence.map(evidenceChip)) : null));
}

function evidenceChip(e) {
  const ready = songReady(e.song_id);
  const label = [e.title, e.label, e.note].filter(Boolean).join(' · ');
  return h('button', { class: 'pf-ev', disabled: !ready, title: ready ? (e.line != null ? `Loop this line${e.text ? `: “${e.text}”` : ''}` : 'Sing this song') : 'This song isn’t in your library any more',
    onclick: () => go(e.line != null ? { song_id: e.song_id, line: e.line, speed: '0.9' } : { song_id: e.song_id }) },
  icon(e.line != null ? 'loop' : 'play', 11), label);
}

// ---------- plan ----------
function planCard(p) {
  const plan = p.plan || [];
  if (!plan.length) return h('div');
  const minutes = plan.reduce((s, a) => s + (a.minutes || 0), 0);
  const first = plan.findIndex((a) => a.song_id);
  return h('section', { class: 'card pf-plan' },
    h('div', { class: 'row between' }, h('h3', {}, 'Your next session'), h('span', { class: 'dim small' }, `About ${minutes} minutes, in this order`)),
    h('ol', { class: 'pf-steps' }, plan.map((a, i) => {
      const ready = !a.song_id || songReady(a.song_id);
      return h('li', { class: `pf-step ${a.kind}` },
        h('div', { class: 'pf-step-num' }, i + 1),
        h('div', { class: 'pf-step-icon' }, icon(KIND_ICON[a.kind] || 'sparkle', 15)),
        h('div', { class: 'grow' },
          h('div', { class: 'pf-step-title' }, a.title),
          h('div', { class: 'ins-detail' }, a.detail),
          h('div', { class: 'pf-step-meta dim small' }, [a.why ? `For: ${a.why}` : null, a.minutes ? `${a.minutes} min` : null,
            a.text ? `“${a.text}”` : null, a.t != null ? fmtTime(a.t) : null].filter(Boolean).join(' · '))),
        a.song_id ? h('button', { class: `btn sm ${i === first ? 'primary' : ''}`, disabled: !ready,
          title: ready ? '' : 'This song isn’t ready in your library', onclick: () => go(a) },
        icon(a.kind === 'loop' ? 'loop' : 'play', 13), a.kind === 'loop' ? 'Loop it' : 'Sing')
          : a.kind === 'warmup' ? h('button', { class: 'btn sm', title: 'Do it as a guided drill on the Coach page',
            onclick: () => { const d = drillForWarmup(a.title); navigate(d ? `#/coach/${d}` : '#/coach'); } }, icon('sparkle', 13), 'Coach') : null);
    })));
}

// ---------- voice ----------
function voiceCard(p, charts) {
  const v = p.voice || {};
  const canvas = h('canvas', { class: 'pf-voicemap' });
  charts.push(new VoiceMap(canvas, p.notes || [], v));
  const regs = (p.registers || []).map((g) => h('div', { class: 'reg' },
    h('div', { class: 'reg-name' }, `${regName(g.name)} · ${g.from}–${g.to}`),
    h('div', { class: 'reg-val', style: { color: scoreColor(g.inTune) } }, `${Math.round(g.inTune)}% in tune`),
    h('div', { class: 'dim small' }, `${signedCents(g.bias)} · ${g.seconds < 120 ? `${g.seconds} s` : `${Math.round(g.seconds / 60)} min`}`),
    g.wrong >= 10 ? h('div', { class: 'small pf-wrong', title: 'Sung more than 1½ semitones off: a different note (or a wrong target), not sharp or flat' }, `${Math.round(g.wrong)}% wrong notes`) : null));
  const sung = v.sung && v.sung.low != null ? `You mostly sing ${noteName(v.sung.low)}–${noteName(v.sung.high)}` : '';
  const measured = v.measured ? `your measured range is ${noteName(v.low)}–${noteName(v.high)}` : '';
  return h('section', { class: 'card pf-voice' },
    h('h3', {}, 'Your voice map'),
    h('p', { class: 'dim small' }, [sung, measured].filter(Boolean).join('; ') + '. Each bar is how often you’re in tune when you aim at that note (named in the octave you sang it); faint bars have little singing behind them.'),
    canvas,
    regs.length ? h('div', { class: 'regs pf-regs' }, regs) : null,
    !v.measured ? h('div', { class: 'row gap pf-range-cta' }, h('span', { class: 'dim small' }, 'Measure your range once and this map, and every song’s key, fits your voice.'),
      h('button', { class: 'btn sm', onclick: () => navigate('#/settings') }, 'Range test')) : null);
}

function regName(n) {
  return { below: 'Below your range', above: 'Above your range' }[n] || `${n[0].toUpperCase()}${n.slice(1)}`;
}

function tendenciesCard(p) {
  const t = p.tendencies || {};
  const ctxs = (t.contexts || []).filter((c) => !c.key.startsWith('reg_'));
  const bar = (b) => {
    const v = Math.max(-60, Math.min(60, b || 0));
    return h('div', { class: 'pf-bias' }, h('i', { class: 'pf-bias-mid' }),
      h('div', { class: `pf-bias-fill ${v >= 0 ? 'sharp' : 'flat'}`, style: { left: v >= 0 ? '50%' : `${50 + (v / 120) * 100}%`, width: `${Math.abs(v) / 120 * 100}%` } }));
  };
  const o = p.octave || {};
  const down = o.counts?.['-1'] || 0, orig = o.counts?.['0'] || 0, up = o.counts?.['1'] || 0;
  const parts = [down ? `${down} an octave down` : '', orig ? `${orig} in the original octave` : '', up ? `${up} an octave up` : ''].filter(Boolean);
  return h('section', { class: 'card pf-tend' },
    h('h3', {}, 'Sharp or flat?'),
    h('div', { class: 'pf-tend-head' }, h('span', { class: 'big' }, signedCents(t.bias)), h('span', { class: 'dim small' }, ' on average, across your songs')),
    h('div', { class: 'pf-ctx-list' }, [{ label: 'All notes', bias: t.bias, key: 'all' }, ...ctxs].map((c) => h('div', { class: 'pf-ctx' },
      h('span', { class: 'pf-ctx-label' }, c.label[0].toUpperCase() + c.label.slice(1)), bar(c.bias),
      h('span', { class: 'pf-ctx-val' }, signedCents(c.bias))))),
    t.drift?.median != null && t.drift.n >= 10 ? h('p', { class: 'dim small' },
      Math.abs(t.drift.median) < 5 ? 'Long notes hold their pitch as you sustain them.' :
        `While you hold long notes you ${t.drift.median < 0 ? 'drift flat' : 'creep sharp'} by about ${Math.abs(Math.round(t.drift.median))}¢ a second.`) : null,
    h('h3', { class: 'pf-h3-gap' }, 'Octave choices'),
    parts.length ? h('p', { class: 'small' }, `Of your songs, you sing ${parts.join(', ')}. `, h('span', { class: 'dim' }, 'Scoring follows whichever octave suits you.')) : null,
    o.flipShare != null ? h('p', { class: 'dim small' }, `You switch octave mid-melody on ${Math.round(o.flipShare)}% of moves between notes` +
      (o.flipSongs?.length ? `, most in “${titleOf(p, o.flipSongs[0].song_id)}”.` : '.')) : null,
    o.belowRange >= 2 ? h('p', { class: 'dim small' }, `${Math.round(o.belowRange)}% of the notes you aim at fall below your measured range.`) : null);
}

// ---------- your jumps (jumps.py): how far you move on each size of jump, and the spots to drill ----------
function jumpsCard(p, titles) {
  const j = p.jumps;
  if (!j?.bins?.length) return null;
  const head = jumpHeadline(j);
  const b = head.bin;
  const list = h('div', { class: 'pf-jlist' });
  const pick = (bin) => {
    clear(list).append(h('div', { class: 'pf-jlist-head' }, h('strong', {}, binName(bin)), h('span', { class: 'dim' }, ` (${SIZE_HINTS[bin.size]})`),
      trendText(bin) ? h('span', { class: 'dim small' }, ` · ${trendText(bin)}`) : null));
    if (!bin.worst?.length) {
      list.append(h('p', { class: 'dim small' }, 'No spot here misses by more than 25¢ in your recent takes.'));
      return;
    }
    list.append(...bin.worst.map((w) => h('div', { class: 'pf-jspot' },
      h('div', { class: 'grow' }, h('div', { class: 'pf-jspot-title' }, titles[w.song_id] || 'A song'), h('div', { class: 'dim small' }, spotText(w))),
      songReady(w.song_id) ? h('button', { class: 'btn sm', title: 'Listen, then sing it at 70%, at full speed and in its phrase', onclick: () => practiseJump(w) },
        icon('loop', 13), 'Practise') : h('span', { class: 'dim small' }, 'Not in your library'))));
  };
  const grid = jumpMap(j, pick);
  const card = h('section', { class: 'card pf-jumps' },
    h('div', { class: 'row between' }, h('h3', {}, 'Your jumps'), h('span', { class: 'dim small' }, 'How far you move between two notes, against the melody')),
    h('p', { class: 'pf-jhead' }, head.text, head.cue ? h('strong', {}, ` ${head.cue}`) : null),
    h('p', { class: 'dim small' }, [slopeLine(j), b ? `That box rests on ${b.n} jumps.` : '', b ? trendText(b) : ''].filter(Boolean).join(' ')),
    grid,
    h('div', { class: 'pf-jlegend dim small' }, h('i', { class: 'sw ok' }), 'right distance (within 25¢)', h('i', { class: 'sw short' }), 'you fall short of the jump',
      h('i', { class: 'sw past' }), 'you go past it', h('span', { class: 'pf-jtip' }, 'Click a box for its worst spots.')),
    list);
  if (b) requestAnimationFrame(() => grid.querySelector(`[data-dir="${b.dir}"][data-size="${b.size}"]`)?.click());
  return card;
}

// Your high notes (highnotes.py): in-tune share at each semitone, where your voice changes gear, each song's
// key ladder and one song this week that visits E4-F#4. Says nothing it can't back up with enough singing.
function highNotesCard(p, titles) {
  const hi = p.highnotes;
  const bars = stripBars(hi?.strip?.rows, hi?.shift?.midi);
  if (bars.filter((b) => !b.faint).length < 4) return null;
  const strip = h('div', { class: 'pf-strip', role: 'img', 'aria-label': 'In-tune share at each semitone' },
    ...bars.map((b) => h('div', { class: `pf-sbar z-${b.zone}${b.meets ? ' meets' : ''}${b.faint ? ' faint' : ''}${b.shift ? ' shift' : ''}`, title: b.title },
      h('div', { class: 'pf-sfill', style: { height: `${b.height}%` } }), h('div', { class: 'pf-slab' }, b.label))));
  const shift = shiftLine(hi);
  const rows = ladderRows(hi.songs, (id) => titles[id] || 'A song');
  const pass = passaggioLine(hi.passaggio);
  return h('section', { class: 'card pf-high' },
    h('div', { class: 'row between' }, h('h3', {}, 'Your high notes'), h('span', { class: 'dim small' }, 'How often you’re in tune at each pitch, from every take')),
    h('p', { class: 'pf-jhead' }, edgeLine(hi)),
    shift ? h('p', { class: 'pf-shift' }, icon('sparkle', 13), shift) : null,
    strip,
    h('div', { class: 'pf-jlegend dim small' }, h('i', { class: 'sw comfort' }), 'comfortable zone (60%+ in tune)', h('i', { class: 'sw edge' }), 'above your comfortable zone', shift ? h('span', { class: 'pf-shiftkey' }, '▍ where your voice changes gear') : null,
      h('span', { class: 'pf-jtip' }, 'Faint bars have little singing behind them. Hover a bar for its numbers.')),
    rows.length ? h('div', { class: 'pf-ladder' }, h('h4', {}, 'Key ladder'),
      h('p', { class: 'dim small' }, 'When your top notes in a song are solid, Pitchline offers one semitone closer to the original key, at most once a week and never above your edge.'),
      ...rows.map((r) => h('div', { class: `pf-lrow ${r.kind}` }, h('div', { class: 'grow' }, h('div', { class: 'pf-jspot-title' }, r.title), h('div', { class: 'dim small' }, r.detail)),
        h('span', { class: 'tag' }, r.text)))) : null,
    pass ? h('div', { class: 'pf-pass' }, h('h4', {}, 'This week’s high-note song'), h('p', {}, pass),
      songReady(hi.passaggio.song_id) ? h('button', { class: 'btn sm', onclick: () => { sessionStorage.setItem('pitchline.shift', String(hi.passaggio.shift)); navigate(`#/sing/${hi.passaggio.song_id}`); } },
        icon('play', 13), 'Sing it') : null) : null);
}

// Practise one jump: drill-this-spot with the jump ladder (listen, 70%, full speed, in the phrase).
function practiseJump(w) {
  sessionStorage.setItem('pitchline.loopSpan', JSON.stringify(ladderSpan(w.spot)));
  if (Number.isInteger(w.shift) && w.shift !== 0 && Math.abs(w.shift) <= 7) sessionStorage.setItem('pitchline.shift', String(w.shift));
  navigate(`#/sing/${w.song_id}`);
}

function titleOf(p, id) {
  return (p.songs || []).find((s) => s.song_id === id)?.title || app.songs.find((s) => s.id === id)?.title || 'a song';
}

// ---------- progress ----------
function progressCard(p, charts, titles) {
  const tr = p.trend || {};
  const canvas = h('canvas', { class: 'pf-trend' });
  const anchors = p.skills.find((s) => s.key === 'pitch')?.anchors?.slice(1, 4) || [50, 65, 80];
  charts.push(new TrendChart(canvas, tr.points || [], anchors, titles));
  const c = tr.change;
  const lines = [];
  if (c) {
    const d = c.last - c.first;
    lines.push(`Your last ${c.n} takes averaged ${Math.round(c.last)}% in tune, ${Math.abs(d) < 1 ? 'the same as' : `${d > 0 ? 'up' : 'down'} ${Math.abs(Math.round(d))} points from`} your first ${c.n}.`);
  } else lines.push('Sing a few more takes to see a trend.');
  if (tr.sessions?.length === 1 && (tr.points || []).length > 1) lines.push('All from one session so far: come back on another day to see how it holds.');
  const reps = (tr.repeats || []).slice(0, 4);
  return h('section', { class: 'card pf-progress-card' },
    h('h3', {}, 'Progress'),
    canvas,
    h('p', { class: 'dim small' }, lines.join(' ')),
    reps.length ? h('div', { class: 'pf-reps' }, h('div', { class: 'pf-sub' }, 'Songs you’ve sung again'),
      reps.map((r) => h('div', { class: 'pf-rep' }, h('span', { class: 'grow pf-trunc' }, titles[r.song_id] || 'Song'),
        h('span', { class: 'dim small' }, `${r.takes} takes`),
        h('span', { class: 'pf-rep-val' }, `${Math.round(r.first)}% → `, h('b', { style: { color: r.delta >= 0 ? 'var(--great)' : 'var(--bad)' } }, `${Math.round(r.latest)}%`))))) : null);
}

function songsCard(p) {
  const songs = p.songs || [];
  const vals = songs.map((s) => s.latest);
  const mean = vals.reduce((a, b) => a + b, 0) / Math.max(1, vals.length);
  const sd = Math.sqrt(vals.reduce((a, b) => a + (b - mean) ** 2, 0) / Math.max(1, vals.length - 1));
  const verdict = vals.length < 3 ? '' : sd <= 5 ? 'You’re consistent from song to song.' : sd <= 9 ? 'Some songs suit you better than others.' : 'Your accuracy varies a lot between songs: the key and range of a song matter for you.';
  return h('section', { class: 'card pf-songs' },
    h('h3', {}, 'Across your songs'),
    h('p', { class: 'dim small' }, `In tune on your latest take of each song. ${verdict}`),
    h('div', { class: 'pf-song-list' }, songs.map((s) => h('button', { class: 'pf-song', title: 'Open your latest take',
      onclick: () => navigate(`#/results/${s.song_id}/${s.take}`) },
    coverFor(s, 30),
    h('div', { class: 'grow pf-song-meta' }, h('div', { class: 'pf-trunc' }, s.title),
      h('div', { class: 'pf-song-bar' }, h('div', { style: { width: `${s.latest}%`, background: scoreColor(s.latest + 10) } }))),
    h('div', { class: 'pf-song-val' }, `${Math.round(s.latest)}%`, h('div', { class: 'dim small' }, `${s.takes} take${s.takes > 1 ? 's' : ''}${s.octave ? (s.octave < 0 ? ' · 8ve down' : ' · 8ve up') : ''}`))))));
}

// ---------- songs for you ----------
function suggestionsCard(p) {
  const s = p.suggestions || {};
  const col = (head, sub, items) => h('div', { class: 'pf-sug-col' }, h('div', { class: 'pf-sub' }, head), sub ? h('div', { class: 'dim small pf-sug-sub' }, sub) : null,
    items.length ? items.map((it) => h('div', { class: 'pf-sug' },
      coverFor(it, 40),
      h('div', { class: 'grow' }, h('div', { class: 'strong pf-trunc' }, it.title),
        h('div', { class: 'dim small' }, it.why),
        it.key ? h('span', { class: `tag ${it.key === 'as written' ? '' : 'key'}` }, it.key === 'as written' ? 'original key' : it.key) : null),
      h('button', { class: 'btn sm', disabled: !songReady(it.song_id), onclick: () => go({ song_id: it.song_id }) }, icon('play', 12), 'Sing')))
      : h('p', { class: 'dim small' }, 'Nothing in your library fits this yet. Add a few more songs you like.'));
  if (!(s.fits?.length || s.trains?.length || s.shows?.length)) return h('div');
  return h('section', { class: 'card pf-sugs' },
    h('h3', {}, 'Songs for you'),
    h('p', { class: 'dim small' }, p.voice?.measured ? 'From your library, with the key that suits your voice (the key chip on the practice screen applies it).'
      : 'From your library. Do the range test in Settings and these will come with a key that suits your voice.'),
    h('div', { class: 'pf-sug-grid' },
      col('Fits your voice', 'Sing these for accuracy without strain.', s.fits || []),
      col('Trains your weak spot', s.focus || '', s.trains || []),
      col('Shows off what you do well', s.strength || '', s.shows || [])));
}

// ---------- warm-ups and details ----------
function warmupsCard(p) {
  const w = p.warmups || [];
  return h('section', { class: 'card pf-warm' },
    h('h3', {}, 'Warm-ups for you'),
    w.length ? w.map((x) => h('div', { class: 'pf-warmup' },
      h('div', { class: 'row between' }, h('span', { class: 'strong' }, x.title), h('span', { class: 'chip' }, `${x.minutes} min`)),
      h('div', { class: 'ins-detail' }, x.detail),
      h('div', { class: 'dim small' }, `For: ${x.for}`)))
      : h('p', { class: 'dim small' }, 'Do the range test in Settings to get warm-ups pitched for your voice.'));
}

function detailsCard(p) {
  const iv = p.intervals?.classes || [];
  const label = { repeat: 'Same note', step: 'Steps (1–2)', skip: 'Thirds (3–4)', leap: 'Leaps (5–7)', wide: 'Wide (8+)' };
  const cell = (c) => c ? h('span', { style: { color: scoreColor(c.inTune + 15) } }, `${Math.round(c.inTune)}%`,
    c.reach <= -15 ? h('span', { class: 'dim' }, ` · ${Math.abs(Math.round(c.reach))}¢ short`) : null,
    c.wrong >= 10 ? h('span', { class: 'pf-wrong' }, ` · ${Math.round(c.wrong)}% wrong note`) : null) : h('span', { class: 'dim' }, '–');
  const rows = ['repeat', 'step', 'skip', 'leap', 'wide'].map((k) => {
    const up = iv.find((c) => c.cls === k && (c.dir === 'up' || c.dir === 'same'));
    const down = iv.find((c) => c.cls === k && c.dir === 'down');
    if (!up && !down) return null;
    return h('tr', {}, h('td', {}, label[k]), h('td', {}, cell(up)), h('td', {}, k === 'repeat' ? '' : cell(down)));
  });
  const t = p.timing || {}, a = p.attack || {}, s = p.sustain || {}, v = p.vibrato || {}, d = p.dynamics || {};
  const stat = (name, value, sub) => h('div', { class: 'pf-stat' }, h('div', { class: 'pf-stat-val' }, value ?? '–'), h('div', { class: 'pf-stat-label' }, name), sub ? h('div', { class: 'dim small' }, sub) : null);
  const pct = (x) => (x == null ? '–' : `${Math.round(x)}%`);
  return h('section', { class: 'card pf-details' },
    h('h3', {}, 'The details'),
    h('div', { class: 'pf-sub' }, 'Landing a note after each kind of move (in tune in the first quarter-second)'),
    h('div', { class: 'dim small' }, 'More than 1½ semitones off counts as a wrong note (a different note, or a wrong target), not sharp or flat.'),
    h('table', { class: 'pf-table' }, h('thead', {}, h('tr', {}, h('th', {}, 'Move'), h('th', {}, 'Going up'), h('th', {}, 'Going down'))), h('tbody', {}, rows)),
    h('div', { class: 'pf-stats' },
      stat('Entrances on time', pct(t.onTime), t.median != null ? `typically ${Math.abs(Math.round(t.median * 1000))} ms ${t.median < 0 ? 'early' : 'late'}` : null),
      stat('Long notes steady', pct(s.steady), s.wobble != null ? `typical wobble ±${Math.round(s.wobble)}¢` : null),
      stat('Clean starts', pct(a.clean), a.scoops != null ? `${Math.round(a.scoops)}% scooped` : null),
      stat('Vibrato', v.share == null ? '–' : `${Math.round(v.share)}%`, v.rate ? `of long notes · ${v.rate.toFixed(1)} Hz` : 'of long notes'),
      stat('Dynamics', d.r == null ? '–' : `r ${d.r.toFixed(1)}`, 'loud/soft like the original'),
      stat('Melody covered', pct(p.coverage?.mean), 'of each song, on average')),
    heldBlock(p));
}

// Why long notes sink and how your vibrato compares (heldnotes.py: each long note fitted on its own).
function heldBlock(p) {
  const sus = p.sustain?.held, vib = p.vibrato?.held;
  if (!sus?.text && !vib?.text) return null;
  return h('div', { class: 'pf-held' },
    h('div', { class: 'pf-sub' }, 'Long notes and vibrato, note by note'),
    sus?.text ? h('p', { class: 'small' }, sus.text) : null,
    vib?.text ? h('p', { class: 'small' }, vib.text) : null,
    h('div', { class: 'dim small' }, `From ${sus?.n ?? 0} long notes in ${sus?.takes ?? 0} takes with a precise re-measure. Each note is fitted with a straight drift plus a vibrato wave; the original singers are fitted the same way.`));
}

function howCard(p) {
  const c = p.counts || {};
  return h('section', { class: 'fine pf-how' },
    h('p', {}, `Built from ${c.full_takes} full take${c.full_takes === 1 ? '' : 's'} of ${c.songs} song${c.songs === 1 ? '' : 's'} (${c.minutes} minutes of singing). `,
      'Every number is worked out again from the pitch line saved with each take, against each song’s latest analysis, so older takes count the same as new ones. ',
      'Your level uses each song’s latest three takes from the last 45 days, each song counting the same. ',
      'In tune means within a quarter-tone (50¢). Entrances count only when you start from silence, so they can differ from a take’s timing score. ',
      'Everything is measured against the original singer’s melody, so a song whose melody was hard to trace can read low: that’s why the level looks across songs.'));
}

// ---------- helpers ----------
function songReady(id) {
  const s = app.songs.find((x) => x.id === id);
  return !!s && s.status === 'ready';
}

function go(item) {
  const tg = practiceTarget(item);
  if (!tg) return;
  for (const [k, v] of Object.entries(tg.session)) sessionStorage.setItem(k, v);
  navigate(tg.hash);
}
