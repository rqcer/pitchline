// Practice screen: sing along with the instrumental while the lanes show your pitch vs the melody.

import { api } from '../api.js';
import { focusResult, speedSuggestion, tally } from '../drill.js';
import { spotSession } from '../spots.js';
import { LADDER, ladderAfterPass, ladderView, phraseLoop } from '../drill.js';
import { buildSongModel, lineAt, nextNoteAfter, noteAt } from '../analysis.js';
import { LyricsView } from '../karaoke.js';
import { BAND_LABEL, FLASH_S, MODE_HELP, MODE_LABEL, bandScale, fadeMode, flashRgb, lineEndedBetween, moreShown, nextBand, nextMode,
  normBand, normMode, passIsClean } from '../feedback.js';
import { STEP, FINE, previewWord, previewShift, auditionSpan } from '../wordfix.js';
import { app, chooseOutput, navigate, refreshSettings } from '../main.js';
import { defaultDevice, findOutput, listDevices, sameHardware } from '../audio/devices.js';
import { centsLabel, errClass, ERR_COLORS, fmtTime, foldSemis, keyInfo, melodyProfile, noteName, suggestKey } from '../music.js';
import { ladderOffer, offerChipText } from '../highnotes.js';
import { refineTake } from '../refine.js';
import { SelfGuide } from '../selftune.js';
import { liveAccuracy, scoreTake } from '../scoring.js';
import { getMonitor, setMonitor, formatLatency, latencyDetail, watchMonitor } from '../monitor-native.js';
import { forgetOutput, normMonMode, rememberOutput, ON_MAC, startFailure, takeOutput, watchStep, SPEAKERS_MSG, SILENT_MSG } from '../monmode.js';
import { clear, coverFor, h, icon, modal, scoreColor, toast } from '../ui.js';
import { Highway, Overview } from '../viz/highway.js';
import { DisplayTrace, NeedleCents, ShownPitch } from '../viz/trace.js';

export const name = 'practice';

const SPEEDS = [1, 0.9, 0.8, 0.7];

export async function mount(root, [songId]) {
  const engine = app.engine;
  const params = new URLSearchParams(location.search);
  const sim = params.get('sim');
  let destroyed = false;
  let raf = 0;

  root.append(h('div', { class: 'loading-page' }, h('div', { class: 'spinner' }), 'Loading song…'));
  const data = await api.song(songId);
  if (data.status !== 'ready' || !data.analysis) {
    clear(root).append(h('div', { class: 'empty' }, h('h2', {}, 'This song isn’t ready yet'),
      h('p', {}, data.status === 'error' ? data.error : 'It’s still being analysed. Check back in a minute.'),
      h('button', { class: 'btn', onclick: () => navigate('#/library') }, 'Back to library')));
    return () => {};
  }
  const analysis = data.analysis;
  const settings = app.settings;
  let shift = 0;
  let speed = 1;
  let song = buildSongModel(analysis, shift);
  let kinfo = keyInfo(song.key, shift);
  let flexible = settings.octave_flexible !== false;
  let loop = null; // {a, b, lead, line}
  let passes = [];
  let lastPass = null; // snapshot of the last complete loop pass
  let spotHist = [];   // drilling a spot: did each pass land the focus note? (drill.js)
  let spotAdvice = false; // the speed-up suggestion shows once per drill
  const spots = spotSession(api, toast); // today's-spots result and the voice-load break hint (spots.js)
  let ladder = null;   // the jump ladder, when the spot came with one (drill.js): {step, hist, done}
  let take = null;
  let lastIdx = -1;
  let live = { midi: NaN, shown: NaN, db: -90, at: 0 };
  let micOn = false;
  let micLabel = '';
  let calibrated = settings.latency_ms != null;
  let liveTick = 0;
  let fixMode = false; // fix-timing mode (see the fix-timing block); frame() reads it from the start
  // What the lanes, needle and colours show of your pitch: steadier than the raw readings, one
  // octave per phrase, calm colours (viz/trace.js). Scoring still uses the readings themselves.
  let trace = null;
  const shownPitch = new ShownPitch();
  const needleCents = new NeedleCents();
  let tunerTick = 0, tunerNote = -2;
  // What's shown of your singing (feedback.js). Declared up here because frame() runs before the block below.
  let fbMode = normMode(localStorage.getItem('pitchline.feedback')); // the mode you picked (B)
  let fadeLine = localStorage.getItem('pitchline.fadeLine') === '1'; // loops pick the mode per pass
  let fbBand = normBand(localStorage.getItem('pitchline.band'));     // strictness of the live colours
  let fbShown = null;      // the mode applied to the screen now
  let fbShownKey = '';     // that mode plus whether a faded loop is on (feedbackFrame)
  let fbSeen = null;       // the most revealing mode shown during this take / pass
  let fbFlashes = [];      // line scores flashing in their lanes: {a, b, rgb, at}
  let fbLastT = 0;
  let passModes = [];      // the mode each recorded pass was sung in (parallel to passes)
  let cleanHist = [];      // per judged pass: clean or not (feedback.js passIsClean)

  function newTake() {
    take = { midi: new Float32Array(song.n).fill(NaN), rms: new Float32Array(song.n).fill(-90), sung: new Uint8Array(song.n) };
    trace = new DisplayTrace(song, { flexible });
    take.view = trace;
    trace.scale = bandScale(fbBand);
    fbSeen = null;
    lastIdx = -1;
    highway?.setTake(take);
    engine.resetRecording();
  }

  // ---------- layout ----------
  const keyBadge = h('span', { class: 'tag key' });
  const suggestEl = h('div', { class: 'suggest' });
  const shiftVal = h('span', { class: 'stepper-val' });
  const speedSel = h('select', { class: 'select', title: 'Practice speed (pitch stays the same)' },
    SPEEDS.map((s) => h('option', { value: s }, s === 1 ? '100% speed' : `${Math.round(s * 100)}% speed`)));
  const topbar = h('header', { class: 'practice-top' },
    h('button', { class: 'icon-btn', title: 'Back to library', onclick: () => navigate('#/library') }, icon('arrowLeft', 20)),
    coverFor(data, 44),
    h('div', { class: 'pt-meta' },
      h('div', { class: 'pt-title' }, data.title),
      h('div', { class: 'pt-artist' }, (data.artists || []).join(', '))),
    h('div', { class: 'pt-tags' }, keyBadge,
      song.tempo ? h('span', { class: 'tag' }, `${Math.round(song.tempo)} BPM`) : null,
      h('span', { class: 'tag', title: 'Melody range' }, `${noteName(song.range.lo)}–${noteName(song.range.hi)}`)),
    h('div', { class: 'pt-controls' },
      h('div', { class: 'stepper', title: 'Change key (transpose the song to fit your voice)' },
        h('span', { class: 'stepper-label' }, 'Key'),
        h('button', { title: 'Lower key', onclick: () => bumpShift(-1) }, '−'), shiftVal,
        h('button', { title: 'Higher key', onclick: () => bumpShift(1) }, '+')),
      suggestEl,
      speedSel,
      h('button', { class: 'btn sm ghost', title: 'Lyrics timing and text', onclick: editLyrics }, 'Lyrics…')));
  speedSel.addEventListener('change', () => { speedSel.blur(); changeSpeed(parseFloat(speedSel.value)); });

  const canvas = h('canvas', { class: 'highway' });
  const status = h('div', { class: 'stage-status' });
  const lyricCur = h('div', { class: 'lyric-cur' });
  const lyricNext = h('div', { class: 'lyric-next' });
  // "Fix timing" (T): for a word or line that lights at the wrong time. See the fix-timing block below.
  const fixBtn = h('button', { class: 'btn sm ghost fix-btn', title: 'Fix a word or line that lights at the wrong time (T)', onclick: () => toggleFix() }, 'Fix timing');
  const fixHint = h('div', { class: 'fix-hint' });
  const lyrics = h('div', { class: 'lyrics' }, lyricCur, lyricNext, fixHint, fixBtn);
  const lyricsView = new LyricsView(lyricCur, lyricNext);

  // Coach panel (tuner + live accuracy + loop passes)
  const tunerTarget = h('div', { class: 'tuner-target' }, '–');
  const tunerYou = h('div', { class: 'tuner-you' }, 'Sing to see your pitch');
  const needle = h('div', { class: 'needle' });
  const tunerScale = h('div', { class: 'tuner-scale' },
    h('div', { class: 'tick c' }), h('div', { class: 'zone' }), needle,
    h('span', { class: 'lbl l' }, '♭'), h('span', { class: 'lbl r' }, '♯'));
  const liveScoreEl = h('div', { class: 'live-score' }, '–');
  const liveScoreLabel = h('div', { class: 'live-label' }, 'This line');
  const totalScoreEl = h('div', { class: 'live-total' });
  const passesEl = h('div', { class: 'passes' });
  let listenFirst = localStorage.getItem('pitchline.listenFirst') === '1';
  let listening = false; // current loop pass is a listening pass (original singer loud, not scored)
  const listenBtn = h('button', { class: 'chip-btn small-chip', title: 'Loops start with one pass where you hear the original singer, then you sing' }, 'Listen first');
  const renderListenBtn = () => listenBtn.classList.toggle('accent', listenFirst);
  renderListenBtn();
  listenBtn.addEventListener('click', () => {
    listenFirst = !listenFirst;
    localStorage.setItem('pitchline.listenFirst', listenFirst ? '1' : '0');
    renderListenBtn();
    if (loop) setLoop({ ...loop }); // restart the loop with the new mode
  });
  function applyGuide() {
    engine.setVolumes(+instVol.value, listening || fixMode ? Math.max(0.9, +vocVol.value) : +vocVol.value);
  }
  // "Fade the line": loop passes alternate what you see of your own pitch (feedback.js).
  const fadeBtn = h('button', { class: 'chip-btn small-chip', title: 'Fade the line: two passes with your pitch line, one without; three clean passes in a row and it stays hidden for the rest of the loop' }, 'Fade the line');
  const renderFadeBtn = () => fadeBtn.classList.toggle('accent', fadeLine);
  renderFadeBtn();
  const levelBar = h('div', { class: 'level-fill' });
  const micBtn = h('button', { class: 'btn sm mic-btn', onclick: () => toggleMic() }, icon('mic', 15), 'Mic off');
  // Hearing yourself: through headphones in the mic's own jack ('jack': dry, no delay; Pitchline adds only a
  // soft echo) or through the Mac's headphone jack ('mac': the engine's native monitor, about 8 ms, with
  // its own echo). The old Web Audio 'app' choice was too late; a saved 'app' now means 'mac'.
  let monMode = normMonMode(settings.monitor_mode);
  const monVol = h('input', { type: 'range', min: 0, max: 1, step: 0.01, value: settings.monitor_volume || (monMode === 'mac' ? 0.8 : 0), 'aria-label': 'Your voice through the Mac’s headphone jack' });
  const monEcho = h('input', { type: 'range', min: 0, max: 1, step: 0.01, value: settings.monitor_reverb ?? 0.3, 'aria-label': 'Echo on your voice' });
  const monNote = h('div', { class: 'mon-note' });
  const monMsg = h('div', { class: 'mon-note warn' });
  const monLat = h('div', { class: 'mon-lat' });
  // The native monitor (Mac's jack mode). One queue, so a start, a slider move and a stop never overlap.
  const nat = { on: false, failed: false, queued: false, chain: Promise.resolve(), stopWatch: null, mem: null,
    synced: false, msg: '', silent: false, struggling: false, latency: null, detail: '', pinNote: '', outRouted: false, outChain: Promise.resolve(), stepNote: '' };
  const monOpt = (mode, text, title) => h('button', { class: 'mon-opt', 'data-mode': mode, title, onclick: () => setMonMode(mode) }, text);
  const monModes = h('div', { class: 'mon-seg', role: 'group', 'aria-label': 'Hear yourself through' },
    monOpt('jack', 'Mic’s jack', 'Headphones plugged into your mic: you hear your voice there with no delay, and Pitchline adds only a soft echo'),
    // The native monitor exists only on macOS; elsewhere (Windows) the mic's own jack is the only choice.
    ...(ON_MAC ? [monOpt('mac', 'Mac’s jack', 'Headphones plugged into the Mac: Pitchline plays your voice with about 8 ms of delay, plus a soft echo')] : []));
  monModes.hidden = !ON_MAC;
  const DEFAULT_OUT = ON_MAC ? 'Mac default' : 'System default';
  const volRow = h('label', { class: 'mon-row', title: 'How loud Pitchline plays your voice (0 = off)' }, h('span', {}, 'Voice'), monVol);
  const renderMonMode = () => {
    for (const b of monModes.children) b.classList.toggle('on', b.dataset.mode === monMode);
    volRow.hidden = monMode !== 'mac';
  };
  renderMonMode();
  let monTipShown = false;
  const outSel = h('select', { class: 'select sm out-sel', 'aria-label': 'Output', title: 'Where Pitchline’s sound plays' }, h('option', { value: '' }, DEFAULT_OUT));
  let outList = [];
  let outDev = null; // the output in use: your choice, else the Mac's default (when the browser says)
  let micDev = null; // the mic you'll use, before it's on
  async function fillOutSel() {
    try {
      outList = await listDevices('audiooutput');
      clear(outSel).append(h('option', { value: '' }, DEFAULT_OUT), ...outList.map((d) => h('option', { value: d.deviceId }, d.label || 'Output')));
      const cur = await findOutput(app.settings.output_device_id, app.settings.output_device_label);
      outSel.value = cur ? cur.deviceId : '';
      outDev = cur || await defaultDevice('audiooutput');
      micDev = (await listDevices('audioinput')).find((d) => d.deviceId === app.micDeviceId) || await defaultDevice('audioinput');
    } catch { /* keep what we knew */ }
    if (!destroyed) applyMonitor();
  }
  outSel.addEventListener('change', async () => {
    const dev = outList.find((d) => d.deviceId === outSel.value) || null;
    forgetOutput(localStorage); // your own pick: switching to the mic's jack later leaves it alone
    try {
      const r = await chooseOutput(dev);
      calibrated = app.settings.latency_ms != null;
      updateLatency();
      await fillOutSel();
      if (r.recalibrate) toast('Output changed, so timing uses the automatic estimate. Calibrate again in Settings for the most accurate timing.', 'info', 7000);
    } catch (e) { toast(e.message, 'error'); }
  });
  // The mic you sing into: the live track once it's on, else the one you'll use.
  function micIdentity() {
    const track = micOn ? engine.micStream?.getAudioTracks?.()[0] : null;
    return track ? { groupId: track.getSettings?.().groupId, label: track.label } : micDev;
  }
  // Is the mic the same device as the output (headphones in a USB mic's own jack, music through it)?
  function micFeedsHeadphones() {
    return !sim && sameHardware(micIdentity(), outDev);
  }
  const coach = h('aside', { class: 'coach' },
    h('div', { class: 'coach-card tuner' }, h('div', { class: 'coach-label' }, 'Target note'), tunerTarget, tunerScale, tunerYou),
    h('div', { class: 'coach-card' }, liveScoreLabel, liveScoreEl, totalScoreEl),
    h('div', { class: 'coach-card passes-card' },
      h('div', { class: 'row between' }, h('div', { class: 'coach-label' }, 'Loop passes'), listenBtn), h('div', { class: 'row', style: { marginTop: '6px' } }, fadeBtn), passesEl),
    h('div', { class: 'coach-card mic-card' }, h('div', { class: 'row between' }, h('div', { class: 'coach-label' }, 'Microphone'), micBtn),
      h('div', { class: 'level' }, levelBar),
      h('label', { class: 'mon-row', title: 'Where Pitchline’s sound plays' }, h('span', {}, 'Output'), outSel),
      h('div', { class: 'mon-head' }, 'Hear yourself through'), monModes,
      volRow,
      h('label', { class: 'mon-row', title: 'A soft room echo on your voice' }, h('span', {}, 'Echo'), monEcho),
      monLat, monNote, monMsg));

  const legendEl = h('div', { class: 'lane-legend' },
    ...[['#34d399', 'Spot on'], ['#a3e635', 'Close'], ['#fbbf24', 'Off'], ['#f87171', 'Way off']].map(([c, t]) => h('span', {}, h('i', { style: { background: c } }), t)),
    h('span', {}, h('i', { class: 'ref' }), 'Original singer'),
    h('span', { class: 'dim' }, 'Bars = notes · tinted rows = song key'));
  const legendNote = h('span', { class: 'dim', style: { display: 'none' } }, 'Each line flashes its score when it ends · Press B to bring your line back');
  legendEl.append(legendNote);
  const stage = h('div', { class: 'stage' }, h('div', { class: 'lanes' }, canvas, status, legendEl), coach);

  const playBtn = h('button', { class: 'play-btn', title: 'Play / pause (Space)', onclick: () => togglePlay() }, icon('play', 26));
  const timeEl = h('div', { class: 'time' }, '0:00');
  const overviewCanvas = h('canvas', { class: 'overview', title: 'Click to jump · drag to loop a section' });
  const loopBtn = h('button', { class: 'icon-btn', title: 'Loop the current line (L)', onclick: () => toggleLoop() }, icon('loop', 18));
  const instVol = h('input', { type: 'range', min: 0, max: 1, step: 0.01, value: settings.instrumental_volume ?? 0.9 });
  const vocVol = h('input', { type: 'range', min: 0, max: 1, step: 0.01, value: settings.guide_volume ?? 0.25 });
  // "Loop it" from the habits card is about hearing the original's note: a saved guide volume of 0 would
  // leave it silent, so raise it for this visit only (saved only if you then move the slider).
  if (sessionStorage.getItem('pitchline.hearGuide')) { sessionStorage.removeItem('pitchline.hearGuide'); if (+vocVol.value < 0.05) vocVol.value = 0.5; }
  // Whose voice guides you: the original singer, or you in tune (your best recent take; selftune.js).
  const selfGuide = new SelfGuide(engine, songId);
  selfGuide.duration = song.duration;
  const guideSel = h('select', { class: 'select sm', title: 'Whose voice guides you' },
    h('option', { value: 'original' }, 'Original singer'), h('option', { value: 'self' }, 'You, in tune'));
  guideSel.value = localStorage.getItem('pitchline.guideSrc') === 'self' ? 'self' : 'original';
  // What you see of your own singing (B): Full, Notes only or Blind. Colour strictness is display only.
  const fbBtn = h('button', { class: 'chip-btn' });
  const bandBtn = h('button', { class: 'chip-btn', title: 'How strict the live colours are (display only: your score and history don\u2019t change)' });
  const finishBtn = h('button', { class: 'btn primary', title: 'Finish and see your score (F)', onclick: () => finish() }, icon('flag', 15), 'Finish & score');
  const transport = h('footer', { class: 'transport' },
    h('div', { class: 'tp-left' },
      h('button', { class: 'icon-btn', title: 'Back 5 s (←)', onclick: () => engine.seek(engine.songTime() - 5) }, icon('back5', 18)),
      playBtn,
      h('button', { class: 'icon-btn', title: 'Forward 5 s (→)', onclick: () => engine.seek(engine.songTime() + 5) }, icon('fwd5', 18)),
      h('button', { class: 'icon-btn', title: 'Restart (R)', onclick: () => restart() }, icon('restart', 18)),
      loopBtn),
    h('div', { class: 'tp-center' }, overviewCanvas, timeEl),
    h('div', { class: 'tp-right' },
      h('label', { class: 'vol', title: 'Instrumental volume' }, h('span', {}, 'Music'), instVol),
      h('label', { class: 'vol', title: 'Guide vocal volume' }, h('span', {}, 'Guide vocal'), vocVol),
      guideSel,
      fbBtn, bandBtn,
      finishBtn));

  const banner = h('div', { class: 'banner hidden' });
  clear(root).append(topbar, banner, stage, lyrics, transport);

  const highway = new Highway(canvas);
  const overview = new Overview(overviewCanvas, {
    onSeek: (t) => { if (loop && (t < loop.a || t > loop.b)) setLoop(null); engine.seek(t); },
    onLoop: (a, b) => setLoop({ a, b, lead: 1.0, line: null }),
  });

  function applySong() {
    kinfo = keyInfo(song.key, shift);
    highway.flexible = flexible;
    highway.setSong(song, kinfo);
    overview.setSong(song);
    keyBadge.textContent = kinfo ? kinfo.name : 'Key ?';
    keyBadge.title = kinfo ? `Relative key: ${kinfo.relative}${song.key?.confidence != null ? ` · confidence ${Math.round(song.key.confidence * 100)}%` : ''}` : '';
    shiftVal.textContent = shift === 0 ? 'original' : `${shift > 0 ? '+' : ''}${shift}`;
    renderSuggestion();
    newTake();
  }

  // Key that fits your measured vocal range (Settings → Your voice): judged on where the melody
  // spends its time, and on the octave you sang this song in before (or usually pick).
  const melody = melodyProfile(analysis.notes);
  let preferOctave = null, habitOctave = null;
  // The key ladder (highnotes.py): once your top notes are solid in this key, one step toward the original.
  let keyLadder = null;
  api.high().then((hp) => { keyLadder = hp?.songs?.[songId] || null; renderSuggestion(); }).catch(() => {});
  function renderSuggestion() {
    renderRung();
    const offer = ladderOffer(keyLadder, shift);
    if (offer) suggestEl.append(h('button', { class: 'chip-btn', title: keyLadder.text, onclick: () => changeShift(offer.shift) }, icon('sparkle', 12), offerChipText(offer)));
  }
  function renderRung() {
    clear(suggestEl);
    const voice = app.settings.vocal_range;
    if (!voice || voice.low == null) {
      suggestEl.append(h('button', { class: 'chip-btn', title: 'Measure your range once and Pitchline suggests the best key for every song',
        onclick: () => navigate('#/settings') }, icon('sparkle', 12), 'Find your key'));
      return;
    }
    const sug = suggestKey(melody, voice, { allowOctave: flexible, preferOctave: flexible ? preferOctave : null, habitOctave: flexible ? habitOctave : null });
    if (!sug) return;
    const oct = sug.octave ? ` · ${sug.octave < 0 ? 'octave lower' : 'octave higher'}` : '';
    const title = `Puts most of the melody at ${noteName(sug.p10)}–${noteName(sug.p90)}${sug.octave ? ` when you sing it an ${sug.octave < 0 ? 'octave lower' : 'octave higher'}` : ''}. `
      + `The steady part of your voice is about ${noteName(sug.zone.lo)}–${noteName(sug.zone.hi)} (range ${noteName(voice.low)}–${noteName(voice.high)}).`
      + (preferOctave != null && sug.octave === preferOctave && sug.octave !== 0 ? ` You sang this an octave ${sug.octave < 0 ? 'lower' : 'higher'} last time.` : '');
    if (sug.shift === shift) {
      suggestEl.append(h('span', { class: 'chip-ok', title },
        icon('check', 12), sug.outZone <= 0.12 ? `Fits your voice${oct}` : `Best key for you${oct}`));
    } else {
      const k = keyInfo(song.key, sug.shift);
      suggestEl.append(h('button', { class: 'chip-btn accent', title,
        onclick: () => changeShift(sug.shift) }, icon('sparkle', 12),
        `Your key: ${sug.shift > 0 ? '+' : ''}${sug.shift}${k ? ` (${k.name})` : ''}${oct}`));
    }
  }
  // The octave of your last full take of this song, and the one you pick most often overall.
  Promise.all([api.takes(songId).catch(() => null), api.recentTakes(200).catch(() => null)]).then(([mine, recent]) => {
    if (destroyed) return;
    const full = (ts) => (ts || []).filter((t) => t.mode !== 'loop' && Number.isInteger(t.octave));
    const last = full(mine?.takes).at(-1);
    preferOctave = last ? Math.max(-1, Math.min(1, last.octave)) : null;
    const counts = new Map();
    for (const t of full(recent?.takes)) counts.set(t.octave, (counts.get(t.octave) || 0) + 1);
    const total = [...counts.values()].reduce((a, b) => a + b, 0);
    const [top, c] = [...counts.entries()].sort((a, b) => b[1] - a[1])[0] || [null, 0];
    habitOctave = total >= 3 && c / total >= 0.6 ? Math.max(-1, Math.min(1, top)) : null;
    renderSuggestion();
  });
  applySong();

  // ---------- audio ----------
  engine.setVolumes(+instVol.value, +vocVol.value);
  instVol.addEventListener('input', () => applyGuide());
  vocVol.addEventListener('input', () => applyGuide());
  const saveVolumes = () => api.saveSettings({ instrumental_volume: +instVol.value, guide_volume: +vocVol.value }).then(refreshSettings).catch(() => {});
  instVol.addEventListener('change', saveVolumes);
  vocVol.addEventListener('change', saveVolumes);

  function setStatus(msg) {
    status.textContent = msg || '';
    status.classList.toggle('show', !!msg);
  }

  raf = requestAnimationFrame(frame); // draw the lanes right away; audio keeps loading
  try {
    await engine.loadStems(songId, shift, speed, setStatus);
    engine.pausedSong = 0;
    setStatus('');
    if (guideSel.value === 'self') refreshGuide();
  } catch (e) {
    setStatus(`Couldn’t load the audio: ${e.message}`);
  }
  engine.setVolumes(+instVol.value, +vocVol.value);

  engine.onPitch = (fr) => onPitch(fr);
  engine.onEnded = () => onEnded();
  engine.onWrap = () => onLoopWrap();
  // The melody note at each moment settles which octave a reading is in when the tracker is unsure,
  // and your vocal range (Settings → Your voice) catches readings far below your voice.
  engine.hintAt = (t) => {
    const i = Math.round(t / song.hop);
    if (i < 0 || i >= song.n) return NaN;
    const tg = song.target[i];
    return tg === tg ? tg : song.refMidi[i];
  };
  engine.smoother.reset();
  engine.smoother.setRange(settings.vocal_range);

  function updateLatency() {
    const s = app.settings || settings; // choosing another output clears the calibration
    engine.latency = sim ? 0 : (s.latency_ms != null ? s.latency_ms / 1000 : engine.estimatedLatency());
  }

  function setMonMode(mode) {
    mode = normMonMode(mode);
    monMode = mode;
    nat.failed = false;
    nat.outRouted = false;
    if (mode !== 'mac') outStep(restoreMusicOutput);
    nat.msg = '';
    if (mode === 'mac' && +monVol.value === 0) monVol.value = '0.8'; // choosing it means you want to hear it
    applyMonitor();
    saveMonitor();
    if (mode === 'mac') nativeCheck();
  }

  // Native monitor plumbing ------------------------------------------------------------------
  // Lowest delay first (16-sample buffers). If the sound breaks up it steps to 32 by itself, remembered on
  // this Mac, and offers 64 ("Smoother") after that.
  const MON_FRAMES_KEY = 'pitchline.monFrames';
  const monFrames = () => { const f = +localStorage.getItem(MON_FRAMES_KEY); return [16, 32, 64].includes(f) ? f : 16; };
  const natWant = () => monMode === 'mac' && micOn && !fixMode && !destroyed;
  function nativeSync() {
    if (nat.queued) return; // the step reads the sliders when it runs, so one queued step covers every move
    nat.queued = true;
    nat.chain = nat.chain.then(nativeStep).catch(() => {});
  }
  async function nativeStep() {
    nat.queued = false;
    const level = +monVol.value, echo = +monEcho.value;
    if (natWant() && !nat.failed) {
      if (!nat.on) {
        try {
          const st = await setMonitor({ on: true, level, echo, frames: monFrames() });
          nat.on = true;
          nat.mem = null;
          nat.latency = st;
          nat.stopWatch = watchMonitor(onMonState, 2000);
        } catch (e) {
          nat.failed = true;
          nat.msg = startFailure(e);
        }
      } else {
        await setMonitor({ level, echo }).catch(() => {});
      }
    } else if (!natWant() && (nat.on || !nat.synced)) {
      // Off: also once on first use, in case a helper from an earlier session is still running.
      nat.synced = true;
      nat.on = false;
      nat.stopWatch?.();
      nat.stopWatch = null;
      nat.silent = nat.struggling = false;
      nat.latency = null;
      await setMonitor({ on: false }).catch(() => {});
    }
    if (!destroyed) renderNat();
  }
  // Before starting: is a Mac jack with headphones even there? (speakers => say so up front)
  async function nativeCheck() {
    try {
      const st = await getMonitor();
      if (monMode !== 'mac' || destroyed) return;
      if (!st.ready && st.not_ready?.code === 'speakers') { nat.failed = true; nat.msg = SPEAKERS_MSG; }
      else if (nat.msg === SPEAKERS_MSG) { nat.failed = false; nat.msg = ''; }
      if (st.ready && micOn) nativeSync();
      renderNat();
    } catch { /* the engine can't say: starting will */ }
  }
  function onMonState(st) {
    if (destroyed || !nat.on) return;
    nat.latency = st;
    const r = watchStep(nat.mem, st, Date.now());
    nat.mem = r.mem;
    if (r.lost) {
      nat.on = false;
      nat.failed = true;
      nat.stopWatch?.();
      nat.stopWatch = null;
      nat.msg = st.code === 'speakers' ? SPEAKERS_MSG : (st.error || 'The monitor stopped');
    } else if (r.struggling && monFrames() < 32) {
      localStorage.setItem(MON_FRAMES_KEY, '32');
      nat.mem = null;
      nat.struggling = false;
      nat.stepNote = 'The sound was breaking up, so the buffer went from 16 to 32 samples (about 0.7 ms more delay).';
      setMonitor({ frames: 32 }).catch(() => {});
    } else {
      nat.silent = r.silent;
      nat.struggling = r.struggling;
    }
    renderNat();
  }
  function renderNat() {
    const mac = monMode === 'mac';
    const lat = mac && nat.on ? formatLatency(nat.latency?.latency_ms) : '';
    monLat.textContent = lat ? `Delay ${lat}` : '';
    monLat.title = lat ? latencyDetail(nat.latency?.latency) : '';
    clear(monMsg);
    const msgs = mac ? [nat.msg, nat.silent ? SILENT_MSG : '', nat.stepNote || ''].filter(Boolean) : [];
    monMsg.append(...msgs.map((m) => h('div', {}, m)));
    if (mac && nat.on && nat.struggling) {
      monMsg.append(h('div', {}, 'The sound is breaking up. ',
        h('button', { class: 'chip-btn', onclick: async () => {
          nat.struggling = false; nat.mem = null;
          localStorage.setItem(MON_FRAMES_KEY, '64');
          await setMonitor({ frames: 64 }).catch(() => {});
          renderNat();
        } }, 'Smoother')));
    }
    monMsg.hidden = !monMsg.childNodes.length;
  }
  // Your voice plays in the Mac's headphone jack, so Pitchline's music must too, wherever the Mac's default
  // output is (a display, the mic's jack). The built-in output is one device: speakers, or headphones when
  // they're plugged in. The output you had is put back when you switch to the mic's jack (remembered on this
  // Mac, monmode.js rememberOutput: a later visit finds the music already moved and can't learn it again).
  // Moving and restoring run one at a time, so a quick Mac's jack -> Mic's jack -> Mac's jack can't end with
  // the music on the old output while your voice plays in the Mac's jack.
  const outStep = (fn) => (nat.outChain = nat.outChain.then(fn).catch(() => {}));
  async function routeMusicToMac() {
    if (nat.outRouted || monMode !== 'mac' || destroyed) return;
    nat.outRouted = true;
    const builtIn = (await listDevices('audiooutput')).find((d) => /built-?in|external headphones/i.test(d.label || ''));
    if (!builtIn || (app.settings.output_device_id || '') === builtIn.deviceId) return;
    try {
      rememberOutput(localStorage, { id: app.settings.output_device_id || null, label: app.settings.output_device_label || null });
      const r = await chooseOutput(builtIn);
      calibrated = app.settings.latency_ms != null;
      updateLatency();
      nat.pinNote = 'Pitchline’s music now plays from the Mac’s headphone jack too, so you hear everything there.';
      await fillOutSel();
      if (r.recalibrate) toast('Output changed, so timing uses the automatic estimate. Calibrate again in Settings for the most accurate timing.', 'info', 7000);
      if (!destroyed) applyMonitor();
    } catch { /* leave it as it was */ }
  }
  async function restoreMusicOutput() {
    const prev = takeOutput(localStorage);
    if (!prev) return;
    try {
      const dev = prev.id || prev.label ? await findOutput(prev.id, prev.label) : null;
      await chooseOutput(dev);
      calibrated = app.settings.latency_ms != null;
      updateLatency();
      await fillOutSel();
    } catch { /* keep the Mac's output */ }
  }

  // Monitoring follows the mic: off whenever it is (fix mode turns the mic off too).
  function applyMonitor() {
    renderMonMode();
    nativeSync();
    monNote.classList.remove('warn');
    if (monMode === 'mac') {
      engine.setMonitor(0); // the Web Audio monitor stays silent: the helper plays your voice and echo
      monEcho.disabled = +monVol.value === 0;
      outStep(routeMusicToMac);
      const direct = micFeedsHeadphones();
      monNote.textContent = direct ? 'Your Mac is playing sound through the mic. In System Settings → Sound, choose the Mac’s headphones as the output.'
        : `Plug your headphones into the Mac (not the mic), or you’ll hear yourself twice.${nat.pinNote ? ` ${nat.pinNote}` : ''}`;
      monNote.classList.toggle('warn', direct);
      renderNat();
      return;
    }
    const echo = +monEcho.value;
    engine.setMonitor(micOn ? 1 : 0, echo, false); // jack: only the echo, never the dry voice
    monEcho.disabled = false;
    const elsewhere = !sim && !micFeedsHeadphones() && outDev?.label && micIdentity();
    monNote.textContent = elsewhere ? (ON_MAC
      ? `Music plays through ${outDev.label}. If your headphones are plugged in there, not into your mic, choose Mac’s jack.`
      : `Music plays through ${outDev.label}. If your headphones are plugged in there, not into your mic, you’ll hear only Pitchline’s echo: plug them into your mic to hear yourself.`)
      : !micOn ? 'Your mic’s jack plays your voice with no delay. Pitchline adds a soft echo while the mic is on.'
        : echo > 0 ? 'Your mic’s jack plays your voice with no delay; Pitchline adds only the echo.'
          : 'You hear yourself through your mic’s headphone jack, with no delay.';
    renderNat();
  }
  function saveMonitor() {
    api.saveSettings({ monitor_mode: monMode, monitor_volume: +monVol.value, monitor_reverb: +monEcho.value }).then(refreshSettings).catch(() => {});
  }
  monVol.addEventListener('input', applyMonitor);
  monEcho.addEventListener('input', applyMonitor);
  monVol.addEventListener('change', saveMonitor);
  monEcho.addEventListener('change', saveMonitor);
  const onDevices = () => setTimeout(fillOutSel, 300); // after main.js has re-applied the output
  navigator.mediaDevices?.addEventListener?.('devicechange', onDevices);
  fillOutSel();
  if (monMode === 'mac') nativeCheck();

  async function toggleMic(force) {
    const want = force ?? !micOn;
    nat.failed = false; // a fresh try each time the mic turns on (an unplugged jack may be back)
    nat.msg = '';
    nat.silent = false;
    if (!want) {
      engine.stopMic();
      micOn = false;
      renderMic();
      applyMonitor();
      return;
    }
    try {
      if (sim) {
        await engine.useSimulatedInput(sim);
        micLabel = 'Simulated singer';
      } else {
        micLabel = await engine.startMic(app.micDeviceId);
      }
      if (destroyed) return; // you left while it was opening (engine.startMic closed it): nothing to turn on
      micOn = true;
      updateLatency();
      showHeadphoneTip();
      await fillOutSel(); // device names are only known once the mic is allowed; applies monitoring
    } catch (e) {
      micOn = false;
      showBanner(e.name === 'NotAllowedError'
        ? 'Microphone access is blocked. Allow it in System Settings → Privacy & Security → Microphone (and for this app), then click “Mic off” to retry.'
        : `Microphone unavailable: ${e.message}`, 'warn');
    }
    renderMic();
  }

  function renderMic() {
    clear(micBtn).append(icon(micOn ? 'mic' : 'micOff', 15), micOn ? 'On' : 'Mic off');
    micBtn.classList.toggle('on', micOn);
    micBtn.title = micOn ? micLabel : 'Turn on the microphone';
  }

  function showBanner(msg, kind = 'info', actions = []) {
    clear(banner).append(h('div', { class: 'banner-msg' }, msg), ...actions,
      h('button', { class: 'icon-btn', onclick: () => banner.classList.add('hidden') }, icon('x', 16)));
    banner.className = `banner ${kind}`;
  }

  function showHeadphoneTip() {
    if (sim || localStorage.getItem('pitchline.tip.headphones')) return;
    showBanner('Wear headphones so the mic only hears you, not the music.', 'info',
      [h('button', { class: 'btn sm', onclick: () => { localStorage.setItem('pitchline.tip.headphones', '1'); banner.classList.add('hidden'); } }, 'Got it')]);
  }

  // ---------- live pitch ----------
  function onPitch(fr) {
    const shown = shownPitch.push(fr.midi, fr.t);
    live = { midi: fr.midi, shown, db: fr.db, at: performance.now() };
    if (!fr.playing || !take || listening || fixMode) return; // fixing lyric timing never records
    spots.pitch(fr, !!loop);
    const idx = Math.round(fr.songT / song.hop);
    if (idx < 0 || idx >= song.n) return;
    const write = (i) => {
      take.midi[i] = fr.midi;
      take.rms[i] = fr.db;
      take.sung[i] = 1;
      trace.set(i, shown);
    };
    if (lastIdx >= 0 && idx > lastIdx + 1 && idx - lastIdx <= 4) {
      for (let i = lastIdx + 1; i < idx; i++) write(i);
    }
    write(idx);
    lastIdx = idx;
  }

  function onLoopWrap() {
    if (!loop || !take) return;
    if (listening) {
      listening = false;
      applyGuide();
      const a0 = Math.max(0, Math.floor((loop.a - loop.lead) / song.hop)), b0 = Math.min(song.n, Math.ceil(loop.b / song.hop) + 1);
      take.midi.fill(NaN, a0, b0);
      take.sung.fill(0, a0, b0);
      trace.clear(a0, b0);
      engine.resetRecording();
      lastIdx = -1;
      if (ladder && loop.spot) ladderWrap(null);
      renderPasses();
      return;
    }
    const r = scoreTake(song, take, { octaveFlexible: flexible, range: [loop.a, loop.b], latencyCalibrated: calibrated, voice: app.settings.vocal_range });
    if (r.overall != null) {
      passes.push(r.overall);
      passModes.push(fbSeen || effectiveMode());
    }
    let landed = null;
    if (loop.spot) {
      const fr = focusResult(r.errs, song.hop, loop.spot);
      if (fr) { spotHist.push(fr.landed); landed = fr.landed; spots.pass(parseFloat(speedSel.value) >= 0.9 ? landed : null, loop.spot); }
      if (fr && ladder) ladderWrap(fr.landed);
    }
    const clean = passIsClean({ overall: r.overall, landed, spot: !!loop.spot });
    if (clean != null) cleanHist.push(clean);
    fbSeen = null;
    if (r.overall != null || loop.spot) renderPasses();
    // Remember this complete pass (finishing mid-pass scores it), then clear for the next one.
    const a = Math.max(0, Math.floor((loop.a - loop.lead) / song.hop)), b = Math.min(song.n, Math.ceil(loop.b / song.hop) + 1);
    if (r.overall != null) {
      lastPass = { a, b, midi: take.midi.slice(a, b), rms: take.rms.slice(a, b), sung: take.sung.slice(a, b),
        rec: engine.recChunks };
    }
    engine.resetRecording(); // each pass gets its own recording
    take.midi.fill(NaN, a, b);
    take.sung.fill(0, a, b);
    trace.clear(a, b);
    lastIdx = -1;
  }

  function renderPasses() {
    clear(passesEl);
    if (!loop) {
      passesEl.append(h('div', { class: 'dim small' }, 'Press L (or drag on the song strip) to loop a line. Each pass gets scored.'));
      return;
    }
    if (listening && ladder && loop.spot) { passesEl.append(...ladderEls()); return; }
    if (listening) {
      passesEl.append(h('div', { class: 'small listen-note' }, '🎧 Listen to how it goes — you sing from the next pass.'));
      return;
    }
    if (loop.spot) renderSpot();
    if (!passes.length) {
      if (loop.spot) return;
      passesEl.append(h('div', { class: 'dim small' }, `Looping ${fmtTime(loop.a)}–${fmtTime(loop.b)}. Sing it through.`));
      return;
    }
    const best = Math.max(...passes);
    passesEl.append(h('div', { class: 'pass-row' }, passes.slice(-8).map((p, i, arr) => {
      const k = passes.length - arr.length + i, m = passModes[k] || 'full';
      return h('div', { class: `pass fb ${p === best ? 'best' : ''}`, style: { '--c': scoreColor(p) }, title: `Pass ${k + 1} · shown: ${MODE_LABEL[m]}` },
        p, h('span', { class: 'pm' }, MODE_LABEL[m].replace(' only', '')));
    })));
    if (passes.length >= 2) {
      const d = passes[passes.length - 1] - passes[0];
      passesEl.append(h('div', { class: 'small dim' }, d > 0 ? `+${d} since your first pass` : d < 0 ? `${d} since your first pass` : 'Same as your first pass'));
    }
  }

  // Drilling one spot: the running tally of passes that landed it, and one gentle nudge to speed up.
  // The spot may come from a take sung in another key: name its note as the highway shows it now.
  function spotLabel(sp) {
    const base = loop.label || sp.label || 'this spot';
    let best = null, ov = 0;
    for (const nt of song.notes) {
      if (nt.s > sp.e) break;
      const o = Math.min(nt.e, sp.e) - Math.max(nt.s, sp.s);
      if (o > ov) { ov = o; best = nt; }
    }
    return best ? base.replace(/to [A-G][#b\u266f\u266d]?-?\d+$/, `to ${noteName(best.n)}`) : base;
  }

  function renderSpot() {
    const sp = loop.spot;
    passesEl.append(h('div', { class: 'spot-head' }, `Drilling ${sp.ps != null ? 'the ' : ''}${spotLabel(sp)}`));
    if (ladder) passesEl.append(...ladderEls().slice(1));
    if (!spotHist.length) {
      passesEl.append(h('div', { class: 'dim small' }, `Looping ${fmtTime(loop.a)}–${fmtTime(loop.b)}. Each pass is scored on this spot only.`));
      return;
    }
    const tl = tally(spotHist);
    passesEl.append(h('div', { class: 'spot-dots' }, spotHist.slice(-8).map((ok) => h('i', { class: ok ? 'hit' : 'miss', title: ok ? 'Landed' : 'Missed' }))),
      h('div', { class: 'spot-tally' }, tl.text));
    const sug = speedSuggestion(spotHist, speed);
    if (sug && !spotAdvice) {
      passesEl.append(h('div', { class: 'spot-advice small' }, sug.text,
        sug.speed ? h('button', { class: 'btn sm', onclick: () => {
          spotAdvice = true; spotHist = []; speedSel.value = String(sug.speed); changeSpeed(sug.speed); renderPasses();
        } }, sug.button) : null));
    }
  }

  // The jump ladder (drill.js): listen, then 70%, full speed and the phrase around the jump; a step moves
  // on once the spot lands twice in a row. Speed and loop changes wait until the wrap has finished.
  function startLadder(step) {
    ladder = { step, hist: [], done: false };
    spotAdvice = true; // the ladder sets the speed: no speed-up nudge
    if (LADDER[step].key === 'listen') { listening = true; applyGuide(); }
    if (LADDER[step].key === 'phrase') setTimeout(ladderGo, 0); // its speed comes with the link
    renderPasses();
  }
  function ladderWrap(landed) {
    const prev = ladder.step;
    ladder = ladderAfterPass(ladder, landed);
    if (ladder.step !== prev) setTimeout(ladderGo, 0);
  }
  function ladderGo() {
    if (destroyed || !ladder || !loop?.spot) return;
    const st = LADDER[ladder.step];
    if (st.key === 'phrase' && !loop.phrase) {
      setLoop({ ...loop, ...phraseLoop(loop.spot, song.lines, song.duration), phrase: true });
      spotAdvice = true;
      engine.seek(loop.a - loop.lead);
    }
    if (Math.abs(st.speed - speed) > 1e-6) { speedSel.value = String(st.speed); changeSpeed(st.speed); }
    renderPasses();
  }
  function ladderEls() {
    const v = ladderView(ladder);
    return [h('div', { class: 'spot-head' }, `Drilling the ${spotLabel(loop.spot)}`),
      h('div', { class: 'ladder' }, v.steps.map((s) => h('span', { class: `ladder-step ${s.state}` }, s.state === 'done' ? `✓ ${s.title}` : s.title))),
      h('div', { class: 'ladder-text' }, v.text, v.run ? h('span', { class: 'dim' }, ` · ${v.run}`) : null)];
  }

  // ---------- transport ----------
  async function togglePlay() {
    if (!engine.playing && stemLoads > 0) { setStatus(stemLoadMsg); return; }
    await engine.resume();
    if (engine.playing) {
      engine.pause();
    } else {
      if (!micOn && !fixMode) await toggleMic(true);
      updateLatency();
      if (engine.pausedSong >= song.duration - 0.5) engine.pausedSong = 0;
      engine.play();
    }
    renderPlay();
  }

  function renderPlay() {
    clear(playBtn).append(icon(engine.playing ? 'pause' : 'play', 26));
    playBtn.classList.toggle('playing', engine.playing);
  }

  function restart() {
    if (fixMode) return;
    passes = [];
    passModes = [];
    cleanHist = [];
    lastPass = null;
    spotHist = [];
    renderPasses();
    newTake();
    engine.seek(loop ? loop.a - loop.lead : 0);
    if (!engine.playing) togglePlay();
  }

  function setLoop(l) {
    loop = l;
    passes = [];
    passModes = [];
    cleanHist = [];
    fbSeen = null;
    lastPass = null;
    spotHist = [];
    spotAdvice = false;
    listening = !!(l && listenFirst);
    applyGuide();
    engine.setLoop(l && !fixMode ? { a: l.a, b: l.b, lead: l.lead } : null); // fix mode suspends it (toggleFix)
    loopBtn.classList.toggle('active', !!l);
    renderPasses();
  }

  function toggleLoop() {
    if (loop) { setLoop(null); return; }
    const t = engine.songTime();
    let li = lineAt(song, t);
    if (li < 0) li = 0;
    const ln = song.lines[li];
    if (!ln) {
      setLoop({ a: Math.max(0, t - 2), b: Math.min(song.duration, t + 6), lead: 1.0, line: null });
      return;
    }
    setLoop({ a: Math.max(0, ln.t - 0.15), b: Math.min(song.duration, (ln.end ?? ln.t + 4) + 0.35), lead: 1.0, line: li });
  }

  function onEnded() {
    renderPlay();
    if (fixMode) return;
    const sungSeconds = take ? take.sung.reduce((s, v) => s + v, 0) * song.hop : 0;
    if (sungSeconds > 20) finish();
  }

  // Rapid +/− clicks add up; the new key loads once you stop clicking.
  let targetShift = 0;
  let shiftTimer = null;
  function bumpShift(delta) {
    targetShift = Math.max(-7, Math.min(7, targetShift + delta));
    shiftVal.textContent = `${targetShift === 0 ? 'original' : `${targetShift > 0 ? '+' : ''}${targetShift}`}…`;
    clearTimeout(shiftTimer);
    shiftTimer = setTimeout(() => changeShift(targetShift), 450);
  }

  async function changeShift(next, nextSpeed = speed) {
    if (destroyed) return;
    next = Math.max(-7, Math.min(7, next));
    targetShift = next;
    if (next === shift) { shiftVal.textContent = shift === 0 ? 'original' : `${shift > 0 ? '+' : ''}${shift}`; return; }
    const wasPlaying = engine.playing;
    if (wasPlaying) engine.pause();
    // A key render (a session or key-ladder step opens in its key) is not a speed change: name the key (review7).
    stemLoads++; stemLoadMsg = next === 0 ? 'Preparing the original key…' : `Preparing the song ${next > 0 ? 'up' : 'down'} ${Math.abs(next)} semitone${Math.abs(next) === 1 ? '' : 's'}…`;
    try {
      await engine.loadStems(songId, next, nextSpeed, setStatus);
      if (destroyed) return;
      shift = next;
      speed = nextSpeed;
      song = buildSongModel(analysis, shift);
      applySong();
      setStatus('');
      refreshGuide();
      toast(shift === 0 ? 'Back to the original key' : `Key moved ${shift > 0 ? 'up' : 'down'} ${Math.abs(shift)} semitone${Math.abs(shift) > 1 ? 's' : ''}: ${kinfo.name}`);
    } catch (e) {
      if (e.name === 'StaleLoad') return;
      setStatus('');
      toast(e.message, 'error');
      targetShift = shift;
      shiftVal.textContent = shift === 0 ? 'original' : `${shift > 0 ? '+' : ''}${shift}`;
    } finally { stemLoads--; }
    renderPlay();
  }

  // A speed (or key) render still loading: Play is held, because the old 100% stems would otherwise
  // play the ladder's "Listen (70%)" pass at full speed, then switch mid-pass when the render arrived.
  let stemLoads = 0, stemLoadMsg = '';
  async function changeSpeed(next) {
    if (destroyed) return;
    const wasPlaying = engine.playing;
    const at = engine.songTime();
    if (wasPlaying) engine.pause();
    stemLoads++; stemLoadMsg = `Preparing the ${Math.round(next * 100)}% version…`;
    try {
      await engine.loadStems(songId, shift, next, setStatus);
      if (destroyed) return;
      speed = next;
      engine.pausedSong = at;
      setStatus('');
      refreshGuide();
      if (sim && next !== 1) toast('Simulated singer only works at 100% speed.', 'warn');
      if (wasPlaying) engine.play(at);
    } catch (e) {
      if (e.name === 'StaleLoad') return;
      setStatus('');
      toast(e.message, 'error');
      speedSel.value = String(speed);
    } finally { stemLoads--; }
    renderPlay();
  }

  // The guide in your own voice follows the key and speed (rendered once per key/speed by the engine).
  async function refreshGuide(picked = false) {
    selfGuide.mode = guideSel.value;
    try {
      const fit = await selfGuide.refresh(shift, speed, () => setStatus('Tuning your best take to guide you (first time takes a few seconds)…'));
      if (fit.stale) return;
      setStatus('');
      guideSel.title = fit.ok ? fit.note || 'Whose voice guides you' : fit.reason;
      if (!fit.ok) {
        guideSel.value = selfGuide.mode = 'original';
        toast(fit.reason, 'warn', 6000);
      } else if (picked && fit.note) toast(fit.note, 'info', 3500);
    } catch (e) {
      if (e.name === 'StaleLoad' || destroyed) return;
      setStatus('');
      guideSel.value = selfGuide.mode = 'original';
      toast(`Couldn’t use your take as the guide: ${e.message}`, 'error');
    }
  }
  guideSel.addEventListener('change', () => {
    guideSel.blur(); // a focused menu swallows the shortcuts (onKey skips selects): Space would reopen it, not play
    localStorage.setItem('pitchline.guideSrc', guideSel.value);
    if (guideSel.value === 'self' && +vocVol.value < 0.05) { vocVol.value = 0.5; applyGuide(); } // you'd hear nothing
    refreshGuide(true);
  });

  async function editLyrics() {
    const ta = h('textarea', { class: 'lrc-input', rows: 10, placeholder: '[00:12.30] First line of the song\n[00:15.80] Second line…' });
    ta.value = song.hasLyrics ? song.lines.map((l) => `[${fmtLrc(l.t)}] ${l.text}`).join('\n') : '';
    const off = h('input', { type: 'number', step: 0.1, value: 0, class: 'num' });
    const body = h('div', { class: 'col gap' },
      h('p', { class: 'dim' }, song.lyricsSource === 'lrclib' ? 'Lyrics come from LRCLIB.net. If they run early or late, shift them below, or paste your own synced (LRC) lyrics.'
        : 'Paste synced lyrics in LRC format (each line starts with [mm:ss.xx]). You can find these on lrclib.net.'),
      ta,
      h('label', { class: 'row gap' }, 'Shift all lines by', off, 'seconds (negative = earlier)'));
    const ok = await modal('Lyrics', body, [{ label: 'Cancel', value: false }, { label: 'Save lyrics', value: true, primary: true }]);
    if (!ok) return;
    try {
      const res = await api.setLyrics(songId, ta.value.trim(), parseFloat(off.value) || 0);
      analysis.lines = res.lines;
      song = buildSongModel(analysis, shift);
      applySong();
      toast('Lyrics updated', 'success');
    } catch (e) {
      toast(e.message, 'error', 6000);
    }
  }

  // ---------- finish ----------
  async function finish() {
    if (fixMode) return;
    if (engine.playing) engine.pause();
    renderPlay();
    if (!take || !take.sung.some((v) => v)) {
      toast('Press play and sing along first.', 'warn');
      return;
    }
    let usedLast = false;
    if (loop && lastPass) {
      // Mid-pass? Score the last complete pass instead of the one you just started.
      const la = Math.round(loop.a / song.hop), lb = Math.round(loop.b / song.hop);
      let sungNow = 0;
      for (let i = la; i < lb; i++) sungNow += take.sung[i];
      if (sungNow < 0.85 * (lb - la)) {
        take.midi.set(lastPass.midi, lastPass.a);
        take.rms.set(lastPass.rms, lastPass.a);
        take.sung.set(lastPass.sung, lastPass.a);
        engine.recChunks = lastPass.rec;
        usedLast = true;
      }
    }
    let a = 0, b = song.n - 1;
    while (a < song.n && !take.sung[a]) a++;
    while (b > a && !take.sung[b]) b--;
    const range = loop ? [loop.a, loop.b] : [a * song.hop, (b + 1) * song.hop];
    const result = scoreTake(song, take, { octaveFlexible: flexible, range, latencyCalibrated: calibrated, voice: app.settings.vocal_range });
    if (result.insufficient) {
      toast('Not enough singing to score yet — sing along with the melody for a bit longer.', 'warn', 5000);
      return;
    }
    const recording = engine.buildRecording();
    const rec = engine.recordingWav();
    // What was on screen for the scored singing: the last complete pass's mode, else the most shown so far.
    const feedback = loop && usedLast && passModes.length ? passModes.at(-1) : (fbSeen || effectiveMode());
    app.lastResult = { songId, data, analysis, shift, speed, take, result, recording, loop: loop ? { ...loop } : null, passes: [...passes], flexible, feedback };
    try {
      const extra = { shift, speed, loop, passes, feedback, passFeedback: [...passModes] };
      const saved = await api.saveTake(serializeTake(songId, song, take, result, extra));
      app.lastResult.takeId = saved.id;
      // Save the recording and re-measure your pitch from it precisely; results update when ready.
      if (rec) {
        const opts = { octaveFlexible: flexible, range: result.range, latencyCalibrated: calibrated, voice: app.settings.vocal_range };
        app.lastResult.refine = refineTake({ songId, takeId: saved.id, song, take, result, opts, rec, speed, serialize: serializeTake, extra });
      }
    } catch (e) {
      console.warn('save take failed', e);
    }
    navigate(`#/results/${songId}`);
  }

  // ---------- render loop ----------
  function frame() {
    if (destroyed) return;
    raf = requestAnimationFrame(frame);
    const t = engine.songTime();
    const cur = noteAt(song, t);
    const fresh = performance.now() - live.at < 150;
    const liveMidi = fresh ? live.shown : NaN;
    let cls = -1, cents = null;
    if (cur && liveMidi === liveMidi) {
      cents = (flexible ? foldSemis(liveMidi - cur.target) : liveMidi - cur.target) * 100;
      cls = engine.playing && trace && trace.band >= 0 ? trace.band : errClass(cents / bandScale(fbBand));
    }
    const livePos = liveMidi === liveMidi && trace ? trace.peek(liveMidi, Math.round(t / song.hop)) : liveMidi;
    highway.draw(t, { loop, focus: loop?.spot || null, flashes: flashView(t), live: { midi: liveMidi, pos: livePos, cls }, nextNote: nextNoteAfter(song, t), activeNote: cur });
    overview.draw(t, loop);
    timeEl.textContent = `${fmtTime(t)} / ${fmtTime(song.duration)}`;
    renderTuner(cur, liveMidi, cents, cls);
    feedbackFrame(t);
    renderLyrics(t);
    if (fixMode) fixFrame(t);
    renderLive(t);
    levelBar.style.width = `${Math.max(0, Math.min(100, (live.db + 70) * 1.6))}%`;
  }

  // Word by word, on the song time you hear, so seeking, loops, speed and key changes all just work
  // (a new key or edited lyrics give a new song model, which the view picks up). Ad-libs stay dim:
  // they aren't scored, sing them or not.
  function renderLyrics(t) {
    lyricsView.render(song, t);
  }

  function renderTuner(cur, midi, cents, cls) {
    if (cur) {
      tunerTarget.textContent = noteName(cur.n, { flats: kinfo?.flats });
      tunerTarget.classList.remove('dim');
    } else {
      tunerTarget.textContent = engine.playing ? 'rest' : '–';
      tunerTarget.classList.add('dim');
    }
    if (midi === midi) {
      // The needle shows where your note sits over a moment (not every wobble); a new note or a
      // slide moves it at once. Plain tuner when there's no melody note.
      const c = needleCents.push(cents != null ? cents : (midi - Math.round(midi)) * 100, performance.now() / 1000);
      const pos = Math.max(-60, Math.min(60, c)) / 60 * 50;
      needle.style.left = `${50 + pos}%`;
      needle.style.background = cls >= 0 ? ERR_COLORS[cls] : '#e9ecf2';
      needle.style.opacity = '1';
      const now = performance.now();
      // Words change at most 8 times a second so you can read them (at once when the note changes).
      const noteKey = cur ? cur.k : -1;
      if (now - tunerTick >= 125 || noteKey !== tunerNote) {
        tunerTick = now;
        tunerNote = noteKey;
        if (cents == null) {
          tunerYou.textContent = `${noteName(midi, { flats: kinfo?.flats })} ${centsLabel(c)}`;
        } else {
          const off = Math.abs(c) <= 8 ? 'spot on' : c < 0 ? 'flat' : 'sharp';
          tunerYou.textContent = `You: ${noteName(midi, { flats: kinfo?.flats })} · ${centsLabel(c)} ${off}`;
        }
      }
    } else {
      needleCents.reset();
      needle.style.opacity = '0.25';
      tunerYou.textContent = micOn ? (engine.playing ? '…' : 'Sing any note to tune') : 'Microphone is off';
    }
  }

  function renderLive(t) {
    if (performance.now() - liveTick < 250) return;
    liveTick = performance.now();
    const li = lineAt(song, t);
    const ln = song.lines[li];
    if (ln) {
      const r = liveAccuracy(song, take, Math.round(ln.t / song.hop), Math.round(Math.min(t, ln.end ?? ln.t + 5) / song.hop), flexible);
      liveScoreEl.textContent = r.acc == null ? '–' : Math.round(r.acc);
      liveScoreEl.style.color = r.acc == null ? '' : scoreColor(r.acc);
      liveScoreLabel.textContent = song.hasLyrics ? 'This line' : (ln.label || 'This phrase');
    }
    const all = liveAccuracy(song, take, 0, Math.round(t / song.hop), flexible);
    totalScoreEl.textContent = all.acc == null ? 'Pitch accuracy so far: –' : `Pitch accuracy so far: ${Math.round(all.acc)}`;
  }

  // ---------- fix timing ----------
  // A word or line lights at the wrong time: select it, move its start (arrows, or S = "now"), listen
  // (Space). Saved per song on the engine (lyricfix.py) so re-analysis keeps it. While on, nothing is
  // recorded or scored: the mic is off, pitch frames are ignored and Finish does nothing.
  let fixSel = -1;       // selected word of the shown line, or -1 (arrows then shift the whole line)
  let fixLine = -2;      // the shown line (index in song.lines) the selection belongs to
  let micWasOn = false;
  let auditionStop = null;
  let fixQueue = new Map(); // edits not yet sent, newest per word/line
  let fixTimer = null;
  let fixBusy = false;
  let fixNote = '';

  const fixTitle = () => (song.lines[lyricsView.shown.cur]?.words?.length ? '' : 'This line has no word times to fix.');
  function setFixHint(text) { fixHint.textContent = text; }
  function fixStatus() {
    const saving = fixQueue.size || fixBusy;
    setFixHint(fixNote || (saving ? 'Saving…' : `Click a word, then ←/→ move it (Shift: finer), S = start here, Space = listen, Backspace = reset, Esc = done${fixSaved ? ' · Saved' : ''}`));
  }
  let fixSaved = false;

  async function toggleFix(force) {
    const on = force ?? !fixMode;
    if (on === fixMode) return;
    if (on && !song.hasLyrics) { toast('This song has no lyrics to fix.', 'info'); return; }
    if (on) {
      if (engine.playing) { engine.pause(); renderPlay(); }
      micWasOn = micOn;
      if (micOn) await toggleMic(false); // nothing is heard, so nothing can be recorded
      // A loop or drill would wrap a listen (Space) back to its start forever when the line runs past
      // its end, so it waits until Done.
      engine.setLoop(null);
      fixMode = true;
      fixSaved = false;
      fixNote = '';
      applyGuide(); // the original singer up, to hear what is wrong
    } else {
      await fixFlush();
      if (engine.playing) { engine.pause(); renderPlay(); }
      fixMode = false;
      auditionStop = null;
      fixSel = -1;
      if (loop) engine.setLoop({ a: loop.a, b: loop.b, lead: loop.lead });
      applyGuide();
      if (micWasOn) await toggleMic(true);
    }
    lyricsView.fix = { on: fixMode, sel: fixSel };
    lyricsView.markFix();
    lyrics.classList.toggle('fixing', fixMode);
    fixBtn.classList.toggle('active', fixMode);
    fixBtn.textContent = fixMode ? 'Done' : 'Fix timing';
    fixStatus();
  }

  function fixFrame(t) {
    const k = lyricsView.shown.cur;
    if (k !== fixLine) { fixLine = k; fixSel = -1; lyricsView.fix.sel = -1; lyricsView.markFix(); fixNote = ''; fixStatus(); }
    if (auditionStop != null && engine.playing && t >= auditionStop) { engine.pause(); auditionStop = null; renderPlay(); }
  }

  lyricCur.addEventListener('click', (e) => {
    if (!fixMode) return;
    const q = lyricsView.words.findIndex((w) => w.el === e.target.closest('.kw'));
    fixSel = q === fixSel ? -1 : q;
    lyricsView.fix.sel = fixSel;
    lyricsView.markFix();
  });

  // The shown line and (if any) its words, or null when it has none to fix.
  function fixTarget() {
    const k = lyricsView.shown.cur;
    const ln = k >= 0 ? song.lines[k] : null;
    return ln && ln.words?.length === lyricsView.words.length ? { k, ln } : null;
  }

  // Show the change now, queue it for the engine (the newest per word or line wins).
  function fixEdit(k, ln, edit) {
    const aLine = analysis.lines[ln.ai];
    if (edit.word != null) {
      const words = previewWord(ln.words, edit.word, edit.t);
      ln.words = words;
      fixQueue.set(`${ln.ai}:${edit.word}`, { line: ln.ai, word: edit.word, t: edit.t });
    } else if (edit.reset) {
      fixQueue.set(`${ln.ai}:r`, { line: ln.ai, reset: true });
      for (const key of [...fixQueue.keys()]) if (key.startsWith(`${ln.ai}:`) && key !== `${ln.ai}:r`) fixQueue.delete(key);
    } else {
      const sh = Math.round(((ln.sh || 0) + edit.d) * 1000) / 1000;
      ln.words = previewShift(ln.words, edit.d);
      ln.sh = sh;
      fixQueue.set(`${ln.ai}:s`, { line: ln.ai, shift: sh });
    }
    ln.t = ln.words[0].t;
    if (aLine) { aLine.words = ln.words; aLine.t = ln.t; aLine.sh = ln.sh; }
    lyricsView.setSong(song); // re-time the shown line; it redraws on the next frame
    fixSaved = false;
    clearTimeout(fixTimer);
    fixTimer = setTimeout(fixFlush, 350);
    fixStatus();
  }

  async function fixFlush() {
    clearTimeout(fixTimer);
    if (fixBusy) { fixTimer = setTimeout(fixFlush, 150); return; }
    if (!fixQueue.size) return;
    fixBusy = true;
    const batch = [...fixQueue.values()];
    fixQueue = new Map();
    let res = null;
    try {
      for (const b of batch) res = await api.fixWord(songId, b);
      fixNote = '';
      fixSaved = true;
    } catch (e) {
      fixNote = `Could not save: ${e.message}`;
    }
    fixBusy = false;
    // The engine's answer is the truth (squeezed neighbours, confidence), unless newer edits wait.
    if (res && !fixQueue.size && !destroyed) {
      analysis.lines = res.lines;
      song = buildSongModel(analysis, shift);
      highway.setSong(song, kinfo);
      overview.setSong(song);
      lyricsView.fix.sel = fixSel;
    }
    if (!destroyed) fixStatus();
  }

  function fixKey(e) {
    const k = e.key;
    if (k === 'Escape' || ((k === 't' || k === 'T') && !e.repeat)) { toggleFix(false); return; }
    const tgt = fixTarget();
    const fine = e.shiftKey ? FINE : STEP;
    if (e.code === 'Space') {
      e.preventDefault();
      if (engine.playing) { engine.pause(); auditionStop = null; renderPlay(); return; }
      if (!tgt) return;
      const span = auditionSpan(tgt.ln.words, fixSel, tgt.ln.t, tgt.ln.end);
      auditionStop = span.to;
      engine.seek(span.from);
      togglePlay();
    } else if (k === 'ArrowLeft' || k === 'ArrowRight') {
      e.preventDefault();
      if (!tgt) { fixNote = fixTitle(); fixStatus(); return; }
      const d = (k === 'ArrowLeft' ? -1 : 1) * fine;
      if (fixSel >= 0) fixEdit(tgt.k, tgt.ln, { word: fixSel, t: Math.round((tgt.ln.words[fixSel].t + d) * 1000) / 1000 });
      else fixEdit(tgt.k, tgt.ln, { d });
    } else if ((k === 's' || k === 'S') && tgt && fixSel >= 0) {
      fixEdit(tgt.k, tgt.ln, { word: fixSel, t: Math.round(engine.songTime() * 1000) / 1000 });
    } else if ((k === 'Backspace' || k === 'Delete') && tgt) {
      e.preventDefault();
      if (fixSel >= 0 && tgt.ln.words[fixSel].f) fixResetWord(tgt, fixSel);
      else if (fixSel < 0) fixEdit(tgt.k, tgt.ln, { reset: true });
    } else if (k === 'Tab' && tgt) {
      e.preventDefault();
      const n = tgt.ln.words.length;
      fixSel = fixSel < 0 ? (e.shiftKey ? n - 1 : 0) : (fixSel + (e.shiftKey ? n - 1 : 1)) % n;
      lyricsView.fix.sel = fixSel;
      lyricsView.markFix();
    }
  }

  // One word back to its automatic time: the engine knows it, so ask and take its answer.
  async function fixResetWord(tgt, q) {
    fixQueue.set(`${tgt.ln.ai}:${q}`, { line: tgt.ln.ai, word: q, reset: true });
    fixSaved = false;
    await fixFlush();
  }

  // ---------- feedback fading (feedback.js) ----------
  // Full / Notes only / Blind decide what the lanes, tuner, colours and live score show of your own
  // singing. Scoring and recording never change. With "Fade the line" on, a loop picks the mode per pass.
  // The mode shown now: your pick, or in a loop with the fade on, the schedule's (feedback.js fadeMode).
  function effectiveMode() {
    return loop && fadeLine && !listening ? fadeMode(cleanHist.length, cleanHist) : fbMode;
  }
  function applyView(mode) {
    fbShown = mode;
    const full = mode === 'full';
    highway.view = mode;
    overview.showMelody = mode !== 'blind';
    const hide = (el, on) => { el.style.display = on ? 'none' : ''; };
    const tunerCard = coach.querySelector('.tuner');
    hide(tunerCard, mode === 'blind'); // even the target note's name gives the melody away
    hide(tunerScale, !full);
    hide(tunerYou, !full);
    hide(liveScoreEl.parentElement, !full); // this line / pitch accuracy so far
    for (const c of legendEl.children) hide(c, !full && c !== legendNote);
    hide(legendNote, full);
    clear(fbBtn).append(`Show: ${MODE_LABEL[fbMode]}${loop && fadeLine ? ` · pass: ${MODE_LABEL[mode]}` : ''}`);
    fbBtn.classList.toggle('accent', mode !== 'full');
    fbBtn.title = `${MODE_HELP[mode]} Press B to change.`;
    hide(bandBtn, !full);
  }
  function cycleFeedback() {
    if (loop && fadeLine) { toast('Fade the line is on: it picks what you see each pass. Turn it off to choose.', 'info', 3500); return; }
    fbMode = nextMode(fbMode);
    localStorage.setItem('pitchline.feedback', fbMode);
    applyView(effectiveMode());
    toast(`${MODE_LABEL[fbMode]}: ${MODE_HELP[fbMode]}`, 'info', 3500);
  }
  fbBtn.addEventListener('click', (e) => { e.currentTarget.blur(); cycleFeedback(); });
  fadeBtn.addEventListener('click', (e) => {
    e.currentTarget.blur();
    fadeLine = !fadeLine;
    localStorage.setItem('pitchline.fadeLine', fadeLine ? '1' : '0');
    renderFadeBtn();
    renderPasses();
  });
  function renderBand() {
    bandBtn.textContent = BAND_LABEL[fbBand];
    bandBtn.classList.toggle('accent', fbBand !== 'learning');
  }
  bandBtn.addEventListener('click', (e) => {
    e.currentTarget.blur();
    fbBand = nextBand(fbBand);
    localStorage.setItem('pitchline.band', fbBand);
    if (trace) trace.scale = bandScale(fbBand);
    renderBand();
  });
  renderBand();
  // Every frame: apply the mode (so a loop wrap, a clean streak or a key press all just work), remember
  // the most revealing mode shown, and flash a line's score as it ends (not in Full: its colours already say).
  function feedbackFrame(t) {
    const mode = effectiveMode();
    // Also re-apply when a loop or the fade starts or stops: the chip's "· pass: …" part depends on them
    // (it used to say just "Show: Full" for a whole faded loop until the first Blind pass).
    const shownKey = `${mode}|${!!(loop && fadeLine)}`;
    if (shownKey !== fbShownKey) { applyView(mode); fbShownKey = shownKey; }
    if (engine.playing && !listening && !fixMode) {
      fbSeen = fbSeen ? moreShown(fbSeen, mode) : mode;
      const li = mode === 'full' ? -1 : lineEndedBetween(song.lines, fbLastT, t);
      if (li >= 0 && take) {
        const ln = song.lines[li], end = ln.end ?? ln.t + 4;
        const r = liveAccuracy(song, take, Math.round(ln.t / song.hop), Math.round(end / song.hop), flexible);
        const rgb = r.frames >= 15 ? flashRgb(r.acc) : null; // too little sung to judge: no flash
        if (rgb) fbFlashes.push({ a: ln.t, b: end, rgb, at: performance.now() });
      }
    }
    fbLastT = t;
  }
  // A line's tint sits over its own span while the clock is past it. If the clock has jumped back (a loop
  // wrapped, you seeked) that span is ahead of you now, so the tint washes the whole lane instead.
  function flashView(t) {
    const now = performance.now();
    fbFlashes = fbFlashes.filter((f) => now - f.at < FLASH_S * 1000);
    return fbFlashes.map((f) => {
      const past = t >= f.b;
      return { a: past ? f.a : t - 100, b: past ? f.b : t + 100, rgb: f.rgb, fade: 1 - (now - f.at) / (FLASH_S * 1000) };
    });
  }

  // ---------- keyboard ----------
  function onKey(e) {
    if (e.metaKey || e.ctrlKey || e.altKey) return; // leave app shortcuts (⌘O, ⌘R…) alone
    const t = e.target;
    if (t instanceof Element && t.closest('input, textarea, select, [contenteditable]')) return;
    if (fixMode) { fixKey(e); return; }
    if ((e.key === 't' || e.key === 'T') && !e.repeat) toggleFix();
    else if (e.code === 'Space') { e.preventDefault(); togglePlay(); }
    else if (e.key === 'ArrowLeft') engine.seek(engine.songTime() - 5);
    else if (e.key === 'ArrowRight') engine.seek(engine.songTime() + 5);
    else if (e.key === 'l' || e.key === 'L') toggleLoop();
    else if (e.key === 'r' || e.key === 'R') restart();
    else if (e.key === 'f' || e.key === 'F') finish();
    else if ((e.key === 'b' || e.key === 'B') && !e.repeat) cycleFeedback();
    else if (e.key === 'Escape' && loop) setLoop(null);
  }
  document.addEventListener('keydown', onKey);

  // Practice a specific line straight away (from the results screen).
  let wantSpeed = null; // applied with the key below: two stem loads at once drop the older one
  const want = sessionStorage.getItem('pitchline.loopLine');
  if (want != null) {
    sessionStorage.removeItem('pitchline.loopLine');
    const ln = song.lines[+want];
    if (ln) setLoop({ a: Math.max(0, ln.t - 0.15), b: Math.min(song.duration, (ln.end ?? ln.t + 4) + 0.35), lead: 1.0, line: +want });
    const sp = sessionStorage.getItem('pitchline.loopSpeed');
    if (sp) { sessionStorage.removeItem('pitchline.loopSpeed'); speedSel.value = sp; wantSpeed = parseFloat(sp); }
  }

  // Drill one spot (the progress card, the plan and the coach's note): a short loop around it, at
  // its speed, scored on that spot. {a, b, focus: {s, e, midi}, label, speed}
  const wantSpan = sessionStorage.getItem('pitchline.loopSpan');
  if (wantSpan != null) {
    sessionStorage.removeItem('pitchline.loopSpan');
    try {
      const sp = JSON.parse(wantSpan);
      if (sp && isFinite(sp.a) && isFinite(sp.b) && sp.b > sp.a && sp.focus && sp.focus.e > sp.focus.s) {
        const a = Math.max(0, sp.a), b = Math.min(song.duration, sp.b);
        setLoop({ a, b, lead: 0.8, line: null, spot: sp.focus, label: typeof sp.label === 'string' ? sp.label.slice(0, 60) : null });
        spots.attach(sp.deck, sp.focus);
        if (Number.isInteger(sp.ladder) && sp.ladder >= 0 && sp.ladder < LADDER.length) { sp.speed = LADDER[sp.ladder].speed; startLadder(sp.ladder); }
        const sps = ['0.7', '0.8', '0.9'].includes(String(sp.speed)) ? String(sp.speed) : null;
        if (sps) { speedSel.value = sps; wantSpeed = parseFloat(sps); }
      }
    } catch { /* a stale link: just open the song */ }
  }

  // Open in a given key (the profile plan's "sing it at key +3").
  const wantShift = parseInt(sessionStorage.getItem('pitchline.shift'), 10);
  sessionStorage.removeItem('pitchline.shift');
  // Key and speed from one link load as one: changeSpeed + changeShift at once made the speed load
  // stale (dropped), so a drill opened at 100% while the menu said 90%.
  if (Number.isInteger(wantShift) && wantShift !== 0) changeShift(wantShift, wantSpeed || speed);
  else if (wantSpeed) changeSpeed(wantSpeed);
  // Today's session (session.js) opens a song in Blind, or with Fade the line on, for this visit only
  // (your own choice in the menu stays as it was).
  const wantView = sessionStorage.getItem('pitchline.view');
  sessionStorage.removeItem('pitchline.view');
  if (wantView === 'blind') fbMode = 'blind';
  else if (wantView === 'fade') { fadeLine = true; renderFadeBtn(); }

  renderMic();
  renderPlay();
  renderPasses();
  if (!song.hasLyrics) renderLyrics(0);
  if (sim) toggleMic(true);

  const onPageHide = () => spots.leaving(); // reload/close lost up to the last 60 s of drill singing
  window.addEventListener('pagehide', onPageHide);
  return () => {
    destroyed = true;
    window.removeEventListener('pagehide', onPageHide);
    spots.end();
    selfGuide.stop();
    cancelAnimationFrame(raf);
    document.removeEventListener('keydown', onKey);
    clearTimeout(fixTimer);
    if (fixQueue.size) { const q = [...fixQueue.values()]; fixQueue = new Map(); q.forEach((b) => api.fixWord(songId, b).catch(() => {})); }
    engine.pause();
    engine.setLoop(null);
    engine.setMonitor(0);
    clearTimeout(shiftTimer); // a key change still waiting would load stems (and toast) after you've left
    // The native monitor stops after any start still on its way (the queue keeps them in order). Sent at once,
    // the stop could reach the engine first, which then started monitoring for a screen you had left; and the
    // start's late reply began a status poll that never ended.
    nat.stopWatch?.();
    nat.chain = nat.chain.then(() => {
      nat.on = false;
      nat.stopWatch?.();
      nat.stopWatch = null;
      return setMonitor({ on: false });
    }).catch(() => {});
    navigator.mediaDevices?.removeEventListener?.('devicechange', onDevices);
    engine.stopMic();
    engine.onPitch = null;
    engine.onEnded = null;
    engine.onWrap = null;
    engine.hintAt = null;
    engine.smoother.setRange(null);
    highway.destroy();
    overview.destroy();
  };
}

function fmtLrc(t) {
  const m = Math.floor(t / 60), s = t - m * 60;
  return `${String(m).padStart(2, '0')}:${s.toFixed(2).padStart(5, '0')}`;
}

// Compact storage of a take: scores, per-line results and your pitch line (for re-viewing later).
export const SHORT_TAKE_FRAC = 0.2; // under this share of the song played, a "full" take is saved as a section
export function serializeTake(songId, song, take, result, extra) {
  const [a, b] = result.range;
  // A few seconds of a full-song take is a section, not a performance of the song: saved as one, it stays out
  // of the song's Best and the averages (review6: a 3.5 s take scored 91 and became the song's Best).
  const played = take.sung.reduce((s, v) => s + v, 0) * song.hop;
  const short = !extra.loop && song.duration > 0 && played < SHORT_TAKE_FRAC * song.duration;
  const first = short ? take.sung.indexOf(1) : -1;
  const span = first >= 0 ? [first * song.hop, (take.sung.lastIndexOf(1) + 1) * song.hop] : result.range;
  const i0 = Math.max(0, Math.floor(a / song.hop)), i1 = Math.min(song.n, Math.ceil(b / song.hop));
  const cents = [];
  for (let i = i0; i < i1; i++) {
    const u = take.midi[i];
    cents.push(take.sung[i] && u === u ? Math.round(u * 100) : 0);
  }
  return {
    song_id: songId,
    overall: result.overall,
    scores: result.scores,
    stats: result.stats,
    insights: result.insights,
    lines: result.lines,
    byNote: result.byNote,
    registers: result.registers,
    vibrato: result.vibrato,
    range: span,
    lag: result.lag,
    octave: result.octave,
    shift: extra.shift,
    speed: extra.speed,
    mode: extra.loop || short ? 'loop' : 'full',
    passes: extra.passes,
    // What was on screen while you sang: 'full' | 'notes' | 'blind' (feedback.js). Scoring ignores it.
    feedback: normMode(extra.feedback),
    ...(extra.passFeedback?.length ? { pass_feedback: extra.passFeedback.map(normMode) } : {}),
    duration_sung: Math.round(take.sung.reduce((s, v) => s + v, 0) * song.hop),
    user: { start: i0, cents },
  };
}
