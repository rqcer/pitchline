// Results: overall score, breakdown, coaching tips, pitch chart, line-by-line, accuracy by note.

import { api } from '../api.js';
import { buildSongModel, isAdlib } from '../analysis.js';
import { app, navigate } from '../main.js';
import { LyricsView } from '../karaoke.js';
import { recoverRefined } from '../refine.js';
import { loadTuned } from '../selftune.js';
import { serializeTake } from './practice.js';
import { progressCard } from './progress.js';
import { habitsCard } from '../habits-card.js';
import { fmtTime, foldSemis, keyInfo, noteName } from '../music.js';
import { spanFor, worstJump } from '../drill.js';
import { insightsFor, storedNoteAccuracy } from '../scoring.js';
import { clear, coverFor, fmtDate, h, icon, scoreColor, toast } from '../ui.js';
import { PitchChart, drawNoteBias, scoreRing, sparkline } from '../viz/charts.js';

export const name = 'results';

const CATS = [
  { key: 'pitch', label: 'Pitch', desc: 'How close you were to each note' },
  { key: 'timing', label: 'Timing', desc: 'Coming in on time at each phrase' },
  { key: 'stability', label: 'Steadiness', desc: 'Holding long notes without drifting' },
  { key: 'coverage', label: 'Melody covered', desc: 'How much of the melody you sang' },
  { key: 'expression', label: 'Expression', desc: 'Dynamics and vibrato like the original' },
];

export async function mount(root, [songId, takeId]) {
  let ctx = null;
  if (!takeId && app.lastResult?.songId === songId) {
    ctx = app.lastResult;
  } else if (takeId) {
    root.append(h('div', { class: 'loading-page' }, h('div', { class: 'spinner' }), 'Loading take…'));
    let [data, stored] = await Promise.all([api.song(songId), api.take(songId, takeId)]);
    if (!data.analysis) throw new Error('This song’s analysis is missing.');
    const song = buildSongModel(data.analysis, stored.shift || 0);
    const takeFrom = (st) => {
      const tk = { midi: new Float32Array(song.n).fill(NaN), rms: null, sung: new Uint8Array(song.n) };
      const start = st.user?.start || 0;
      (st.user?.cents || []).forEach((c, k) => {
        const i = start + k;
        if (i >= song.n) return;
        tk.sung[i] = 1;
        if (c > 0) tk.midi[i] = c / 100;
      });
      return tk;
    };
    // The app closed after the engine finished the precise pass but before the page rescored: do it now.
    if (stored.pitch_source !== 'refined' && stored.range && stored.audio_available !== false) {
      const opts = { octaveFlexible: app.settings.octave_flexible !== false, range: stored.range,
        latencyCalibrated: app.settings.latency_ms != null, voice: app.settings.vocal_range };
      const extra = { shift: stored.shift || 0, speed: stored.speed, loop: stored.mode === 'loop' ? {} : null, passes: stored.passes };
      if (await recoverRefined({ songId, takeId, stored, song, take: takeFrom(stored), opts, extra, serialize: serializeTake })) {
        stored = await api.take(songId, takeId);
      }
    }
    const take = takeFrom(stored);
    // Rebuild per-frame errors for the chart tooltip.
    const flexible = app.settings.octave_flexible !== false;
    const lag = stored.lag || 0;
    const errs = new Float32Array(song.n).fill(NaN);
    for (let i = 0; i < song.n; i++) {
      const j = i + lag, t = song.target[i];
      if (t !== t || j < 0 || j >= song.n || !take.sung[j]) continue;
      const u = take.midi[j];
      if (u === u) errs[i] = (flexible ? foldSemis(u - t) : u - t) * 100;
    }
    // Takes saved before notes were named in the octave you sang (and before ad-libs were left out):
    // rebuild the per-note breakdown from the saved pitch line and refresh the coach's notes.
    // The scores themselves stay as they were saved.
    const notes = storedNoteAccuracy(song, take, { lag, flexible, range: stored.range, voice: app.settings.vocal_range });
    const lines = (stored.lines || []).filter((ln) => !isAdlib(ln.text));
    // Takes saved before held-note drift was measured get it from their saved pitch line too.
    const stats = stored.stats && { ...stored.stats, held: stored.stats.held || notes.held };
    const fixed = { ...stored, stats, byNote: notes.byNote, registers: notes.registers, lines };
    const insights = stored.scores && stored.stats && stored.vibrato
      ? insightsFor(song, fixed, { octaveFlexible: flexible, latencyCalibrated: app.settings.latency_ms != null })
      : stored.insights || [];
    const result = { ...fixed, errs, insights, label: '' };
    ctx = { songId, data, analysis: data.analysis, shift: stored.shift || 0, speed: stored.speed, take, result, recording: null, stored: true, takeId, flexible,
      audioUrl: stored.audio_available ? `/api/takes/${songId}/${takeId}/audio` : null, audioOffset: stored.audio?.offset || 0,
      refined: stored.pitch_source === 'refined' };
  } else {
    navigate(`#/sing/${songId}`);
    return () => {};
  }

  const { data, take, result } = ctx;
  const song = buildSongModel(ctx.analysis, ctx.shift || 0);
  const kinfo = keyInfo(song.key, ctx.shift || 0);
  clear(root);

  // ---------- header ----------
  const ring = scoreRing(result.overall, 140, 12);
  const label = result.label || (result.overall >= 90 ? 'Outstanding' : result.overall >= 80 ? 'Great take' : result.overall >= 70 ? 'Good' : result.overall >= 55 ? 'Getting there' : 'Keep practicing');
  const s = result.stats || {};
  const weakest = [...(result.lines || [])].sort((a, b) => a.score - b.score)[0];
  const head = h('section', { class: 'res-head' },
    ring,
    h('div', { class: 'res-title' },
      h('div', { class: 'res-label', style: { color: scoreColor(result.overall) } }, label),
      h('div', { class: 'res-song' }, coverFor(data, 36), h('div', {}, h('div', { class: 'strong' }, data.title), h('div', { class: 'dim' }, (data.artists || []).join(', ')))),
      h('div', { class: 'res-chips' },
        s.inTune != null ? chip(`${Math.round(s.inTune)}% in tune`) : null,
        s.bias != null && Math.abs(s.bias) >= 5 ? chip(`${Math.round(Math.abs(s.bias))}¢ ${s.bias < 0 ? 'flat' : 'sharp'} on average`) : null,
        s.timingBias != null && result.scores?.timing != null ? chip(`${Math.abs(Math.round(s.timingBias * 1000))} ms ${s.timingBias >= 0 ? 'late' : 'early'}`) : null,
        ctx.shift ? chip(`Key ${ctx.shift > 0 ? '+' : ''}${ctx.shift} (${kinfo?.name})`) : null,
        ctx.speed && ctx.speed !== 1 ? chip(`${Math.round(ctx.speed * 100)}% speed`) : null,
        result.mode === 'loop' || ctx.loop ? chip(`Section ${fmtTime(result.range[0])}–${fmtTime(result.range[1])}`) : null,
        ctx.stored ? chip(fmtDate(result.created)) : null,
        ctx.refined || ctx.refinedFrom != null ? h('span', { class: 'chip', title: 'Your pitch was re-measured from the recording with the precise model (CREPE full)' }, 'Precise pitch ✓') : null)),
    h('div', { class: 'res-actions' },
      h('button', { class: 'btn primary lg', onclick: () => navigate(`#/sing/${songId}`) }, icon('restart', 16), 'Sing again'),
      weakest && weakest.score < 85 ? h('button', { class: 'btn lg', onclick: () => practiceLine(weakest.i) }, icon('loop', 16), 'Practise hardest line') : null,
      h('button', { class: 'btn ghost', onclick: () => navigate('#/library') }, 'Library')));

  // ---------- category scores ----------
  const cats = h('section', { class: 'cats' }, CATS.map((c) => {
    const v = result.scores?.[c.key];
    return h('div', { class: `cat ${v == null ? 'na' : ''}` },
      h('div', { class: 'cat-top' }, h('span', { class: 'cat-label' }, c.label), h('span', { class: 'cat-val', style: { color: scoreColor(v) } }, v == null ? 'n/a' : v)),
      h('div', { class: 'bar thin' }, h('div', { style: { width: `${v ?? 0}%`, background: scoreColor(v) } })),
      h('div', { class: 'cat-desc' }, v == null ? 'Not enough material in this take' : c.desc));
  }));

  // ---------- insights ----------
  // The take's worst jump, as one more coach's note with a button to drill just that spot.
  const jump = result.errs ? worstJump(song.notes, result.errs, song.hop, result.range || null, (m) => noteName(m + 12 * (result.octave || 0), { flats: kinfo?.flats })) : null; // named in the octave you sang
  const notesList = [...(result.insights || [])];
  if (jump) notesList.push({ kind: 'action', title: jump.title, detail: 'Loop just that spot for a few passes, slowed down if you like, and watch it land.', spot: jump.spot });
  const insights = h('section', { class: 'card insights' },
    h('h3', {}, 'Coach’s notes'),
    notesList.length ? h('ul', {}, notesList.map((it) => h('li', { class: `ins ${it.kind}` },
      h('span', { class: 'ins-dot' }, it.kind === 'good' ? icon('check', 13) : it.kind === 'action' ? icon('loop', 13) : icon('sparkle', 12)),
      h('div', {}, h('div', { class: 'ins-title' }, it.title), h('div', { class: 'ins-detail' }, it.detail),
        it.line != null ? h('button', { class: 'btn sm', onclick: () => practiceLine(it.line) }, 'Loop this line') : null,
        it.spot ? h('button', { class: 'btn sm', onclick: () => drillSpot(it.spot) }, 'Drill this spot') : null))))
      : h('p', { class: 'dim' }, 'Nice — nothing major to fix.'));

  // ---------- pitch chart ----------
  const chartCanvas = h('canvas', { class: 'pitch-chart' });
  const playBtn = h('button', { class: 'btn sm' }, icon('play', 14), 'Hear your take');
  const withOrig = h('input', { type: 'checkbox' });
  // Your own take with every note moved onto the melody (selftune.js): the closest model to copy.
  const inTune = h('input', { type: 'checkbox' });
  const inTuneLbl = h('label', { class: 'row gap small', title: 'Your own take with each note moved onto the melody. Vibrato, slides and timing stay yours. People copy their own voice more accurately than anyone else’s.' }, inTune, 'Hear it in tune');
  const heldNote = h('div', { class: 'dim small held-legend', hidden: true });  // explains the thin drift lines once they're drawn
  const chartCard = h('section', { class: 'card chart-card' },
    h('div', { class: 'row between' },
      h('h3', {}, 'Your pitch vs the original'),
      h('div', { class: 'row gap legend' },
        legend('#34d399', 'Spot on'), legend('#a3e635', 'Close'), legend('#fbbf24', 'Off'), legend('#f87171', 'Way off'),
        legend('rgba(200,205,255,0.6)', 'Original singer'))),
    chartCanvas,
    h('div', { class: 'row between chart-foot' },
      h('span', { class: 'dim small' }, 'Scroll to zoom, drag to move. Click a spot to hear it.'),
      ctx.recording || ctx.audioUrl ? h('div', { class: 'row gap' }, ctx.takeId ? inTuneLbl : null, h('label', { class: 'row gap small' }, withOrig, 'with original vocal'), playBtn)
        : h('span', { class: 'dim small' }, ctx.stored ? 'No recording kept for this take (Settings → Recordings).' : '')));

  // ---------- lyrics while your take plays ----------
  const lyricCur = h('div', { class: 'lyric-cur' });
  const lyricNext = h('div', { class: 'lyric-next' });
  const lyricsPanel = h('div', { class: 'lyrics res-lyrics', hidden: true }, lyricCur, lyricNext);
  const lyricsView = new LyricsView(lyricCur, lyricNext);
  chartCard.append(heldNote);
  if (song.hasLyrics) chartCard.append(lyricsPanel);

  // ---------- lines ----------
  const linesCard = h('section', { class: 'card' },
    h('h3', {}, song.hasLyrics ? 'Line by line' : 'Phrase by phrase'),
    (result.lines || []).length ? h('div', { class: 'line-table' }, result.lines.map((ln) => h('div', { class: 'line-row' },
      h('div', { class: 'line-score', style: { '--c': scoreColor(ln.score) } }, ln.score),
      h('div', { class: 'line-text' }, h('div', {}, ln.text || ln.label),
        h('div', { class: 'dim small' }, `${fmtTime(ln.t)} · pitch ${ln.pitch}`, ln.timingBias != null ? ` · ${Math.abs(Math.round(ln.timingBias * 1000))} ms ${ln.timingBias >= 0 ? 'late' : 'early'}` : '', ln.coverage < 80 ? ` · sang ${ln.coverage}%` : '')),
      h('button', { class: 'btn sm ghost', onclick: () => practiceLine(ln.i) }, icon('loop', 13), 'Practise'))))
      : h('p', { class: 'dim' }, 'No complete lines in this take.'));

  // ---------- by note ----------
  const biasCanvas = h('canvas', { class: 'bias-chart' });
  const regs = (result.registers || []).map((g) => h('div', { class: 'reg' },
    h('div', { class: 'reg-name' }, `${g.name[0].toUpperCase()}${g.name.slice(1)} · ${g.from}–${g.to}`),
    h('div', { class: 'reg-val', style: { color: scoreColor(g.inTune) } }, `${Math.round(g.inTune)}% in tune`),
    h('div', { class: 'dim small' }, Math.abs(g.bias) < 8 ? 'centred' : `${Math.round(Math.abs(g.bias))}¢ ${g.bias < 0 ? 'flat' : 'sharp'}`)));
  const noteCard = h('section', { class: 'card' },
    h('h3', {}, 'Accuracy by note'),
    h('p', { class: 'dim small' }, 'Bars above the line = sharp, below = flat. Colour shows how often you were in tune on that note.'),
    biasCanvas,
    regs.length ? h('div', { class: 'regs' }, regs) : null);

  // ---------- history ----------
  const histCanvas = h('canvas', { class: 'spark' });
  const histInfo = h('div', { class: 'dim small' });
  const histCard = h('section', { class: 'card hist-card' }, h('h3', {}, 'Your progress on this song'), histCanvas, histInfo);

  // Your level and next step; waits for the precise re-measure (which remounts this page) so it uses the final score.
  const refining = !ctx.stored && ctx.refine && !['done', 'error'].includes(ctx.refine.status);
  const progress = progressCard(ctx.takeId, songId, { waiting: refining });

  root.append(head, cats,
    h('div', { class: 'res-grid' }, h('div', { class: 'col gap' }, chartCard, linesCard), h('div', { class: 'col gap' }, progress, insights, habitsCard(songId, { shift: ctx.shift || 0, duration: song.duration, navigate }), noteCard, histCard)));

  const chart = new PitchChart(chartCanvas, song, take, result, {
    flexible: ctx.flexible !== false,
    onPick: (t) => { if (ctx.recording || ctx.audioUrl) playFrom(t); },
  });
  requestAnimationFrame(() => {
    chart.draw();
    drawNoteBias(biasCanvas, result.byNote || []);
  });

  api.takes(songId).then(({ takes }) => {
    const vals = takes.filter((t) => t.overall != null && t.mode !== 'loop').map((t) => t.overall);
    sparkline(histCanvas, vals.length ? vals : [result.overall]);
    if (vals.length >= 2) {
      const best = Math.max(...vals);
      const d = vals[vals.length - 1] - vals[0];
      histInfo.textContent = `${vals.length} full takes · best ${best} · ${d >= 0 ? '+' : ''}${d} since your first`;
    } else histInfo.textContent = 'Sing it again to start tracking progress.';
  }).catch(() => {});

  // ---------- playback ----------
  let playing = false;
  let raf = 0;
  const engine = app.engine;
  async function playFrom(t) {
    if (!ctx.recording && ctx.audioUrl) {
      // A saved take: load its song (in the key and speed you sang) and its recording once.
      clear(playBtn).append(icon('play', 14), 'Loading…');
      try {
        await engine.loadStems(songId, ctx.shift || 0, ctx.speed || 1);
        const res = await fetch(ctx.audioUrl);
        if (!res.ok) throw new Error('recording missing');
        ctx.recording = engine.placeRecording(await engine.ctx.decodeAudioData(await res.arrayBuffer()), ctx.audioOffset);
      } catch (e) {
        toast(`Couldn’t play the recording: ${e.message}`, 'error');
        clear(playBtn).append(icon('play', 14), 'Hear your take');
        return;
      }
    }
    await engine.resume();
    engine.playTakeback(inTune.checked && ctx.tunedRec ? ctx.tunedRec : ctx.recording, t, withOrig.checked, () => stopPlay());
    playing = true;
    lyricsPanel.hidden = false;
    clear(playBtn).append(icon('pause', 14), 'Stop');
    const tick = () => {
      const pt = engine.takebackSongTime();
      chart.playhead = pt;
      chart.draw();
      if (pt != null && song.hasLyrics) lyricsView.render(song, pt);
      if (playing && pt != null && pt < result.range[1] + 1) raf = requestAnimationFrame(tick);
      else stopPlay();
    };
    raf = requestAnimationFrame(tick);
  }
  function stopPlay() {
    playing = false;
    cancelAnimationFrame(raf);
    engine.stopTakeback();
    chart.playhead = null;
    chart.draw();
    lyricsPanel.hidden = true;
    clear(playBtn).append(icon('play', 14), 'Hear your take');
  }
  playBtn.addEventListener('click', () => (playing ? stopPlay() : playFrom(result.range[0])));
  inTune.addEventListener('change', async () => {
    const at = playing ? engine.takebackSongTime() : null;
    if (inTune.checked && !ctx.tunedRec) {
      inTuneLbl.lastChild.textContent = 'Tuning…';
      try {
        await engine.loadStems(songId, ctx.shift || 0, ctx.speed || 1); // already loaded unless this is a saved take
        const { decoded, offset } = await loadTuned(engine, songId, ctx.takeId);
        ctx.tunedRec = engine.placeRecording(decoded, offset);
      } catch (e) {
        inTune.checked = false;
        toast(e.status === 404 ? 'Your recording isn’t saved yet (or isn’t kept: Settings → Recordings). Try again in a moment.' : `Couldn’t tune your take: ${e.message}`, 'error');
      }
      inTuneLbl.lastChild.textContent = 'Hear it in tune';
    }
    if (playing && at != null) playFrom(at); // switch versions in place
  });

  function practiceLine(i) {
    sessionStorage.setItem('pitchline.loopLine', String(i));
    if (ctx.speed && ctx.speed !== 1) sessionStorage.setItem('pitchline.loopSpeed', String(ctx.speed));
    if (ctx.shift) sessionStorage.setItem('pitchline.shift', String(ctx.shift)); // the key you sang it in
    navigate(`#/sing/${songId}`);
  }

  function drillSpot(spot) {
    const sp = ctx.speed && ctx.speed !== 1 ? String(ctx.speed) : '0.9';
    sessionStorage.setItem('pitchline.loopSpan', JSON.stringify(spanFor(spot, sp, song.duration)));
    if (ctx.shift) sessionStorage.setItem('pitchline.shift', String(ctx.shift));
    navigate(`#/sing/${songId}`);
  }

  // The precise pitch pass is still running: show its progress, then redraw with the refined result
  // (live results show at once, so this page is never slower than before).
  const job = !ctx.stored && ctx.refine && !['done', 'error'].includes(ctx.refine.status) ? ctx.refine : null;
  let unsub = null, inner = null;
  if (job) {
    const st = h('span', { class: 'chip', title: 'Re-measuring your pitch from the recording with the precise model. Scores update when it’s done.' }, 'Measuring your pitch precisely…');
    head.querySelector('.res-chips').append(st);
    unsub = job.onChange((j) => {
      if (j.status === 'done' && j.result) { unsub(); swap(); }
      else if (j.status === 'error') { unsub(); st.textContent = 'Live pitch'; st.title = `Precise check unavailable: ${j.error || ''}`; }
      else st.textContent = `Measuring your pitch precisely… ${Math.round(j.progress * 100)}%`;
    });
  }
  async function swap() {
    const before = result.overall;
    stopPlay();
    chart.destroy();
    const y = window.scrollY;
    clear(root);
    app.lastResult = { ...ctx, take: job.take, result: job.result, refine: null, refinedFrom: before };
    inner = await mount(root, [songId]);
    window.scrollTo(0, y);
    if (job.result.overall !== before) toast(`Re-measured precisely: ${before} → ${job.result.overall}`, 'info', 4000);
  }

  if (!ctx.stored && !job && result.overall != null) {
    const prevBest = await api.takes(songId).then(({ takes }) => Math.max(-1, ...takes.filter((t) => t.id !== ctx.takeId && t.mode !== 'loop').map((t) => t.overall ?? -1))).catch(() => -1);
    if (prevBest >= 0 && result.overall > prevBest && !ctx.loop) toast(`New personal best on this song! (${prevBest} → ${result.overall})`, 'success', 5000);
  }

  // Held notes (heldnotes.py): a thin fitted drift line through each long note, and one coach line on why
  // notes sink. Needs the precise re-measure, so it waits for it; a take without one shows neither.
  let alive = true;
  if (ctx.takeId && !job) {
    api.held(songId, ctx.takeId).then((r) => {
      if (!alive || !r?.take) return;
      chart.setHeld(r.take.held, result.lag || 0);
      if (r.take.held?.notes?.some((n) => n.d >= 0.6)) {
        heldNote.textContent = 'Thin lines: the slope of each long note, ignoring vibrato. Amber sinks faster than 20¢ a second, blue creeps up faster than that, white holds steady.';
        heldNote.hidden = false;
      }
      const line = r.take.line;
      if (!line) return;
      const ul = insights.querySelector('ul') || insights.appendChild(h('ul'));
      insights.querySelector('p.dim')?.remove();
      ul.append(h('li', { class: `ins ${line.kind} held-ins` },
        h('span', { class: 'ins-dot' }, line.kind === 'good' ? icon('check', 13) : icon('sparkle', 12)),
        h('div', {}, h('div', { class: 'ins-title' }, line.title), h('div', { class: 'ins-detail' }, line.detail))));
    }).catch(() => {});
  }

  return () => {
    alive = false;
    unsub?.();
    if (inner) { inner(); return; }
    stopPlay();
    chart.destroy();
  };
}

function chip(text) { return h('span', { class: 'chip' }, text); }
function legend(color, text) { return h('span', { class: 'legend-item' }, h('i', { style: { background: color } }), text); }
