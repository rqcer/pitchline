// The Coach page: a short daily routine of generated drills aimed at your weak spots (web/js/coach.js has
// the drills, scoring and progression). Guide tones are synthesised here with Web Audio (no samples);
// your pitch comes from the app's usual mic path (engine.js: pitch worklet + bleed gate, the guide tones
// go through `master` so the gate knows them), and you hear yourself the way you chose on the practice
// screen (settings.monitor_mode: the Mac's-jack native monitor, or the mic's jack plus Pitchline's echo).

import { api } from '../api.js';
import { app, navigate } from '../main.js';
import { adapt, buildRep, centsOff, edgeStop, levelName, maxLevel, planRoutine, repText, scoreRep, sessionRecord, sessionStep } from '../coach.js';
import { BAND_TEXT, buildCheck, checkRecord, placements, scoreTrial, simSegments, summarize, trialText, voiceHarmonics } from '../skillcheck.js';
import { midiToHz, noteName } from '../music.js';
import { formatLatency, setMonitor as setNativeMonitor, watchMonitor } from '../monitor-native.js';
import { normMonMode, startFailure, watchStep, SILENT_MSG } from '../monmode.js';
import { clear, h, icon, toast } from '../ui.js';
import { DOCTOR_NOTE, boxText, deckTarget, loadNote, minutesText } from '../spots.js';
import { sessionEntry } from './session.js';

export const name = 'coach';

const GUIDE_VOL = 0.28;
const VOICE_VOL = 0.22; // the skill check's sung targets (a vowel sounds louder than the organ-piano at the same peak)
const MON_FRAMES_KEY = 'pitchline.monFrames'; // the practice screen's remembered buffer size for this Mac
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export async function mount(root, [focus] = []) {
  const engine = app.engine;
  // Test aid (never used by the app): ?coachsim=1 sings each drill with a synthetic voice instead of the mic.
  const simOn = new URLSearchParams(location.search).has('coachsim');
  // Today's session (session.js) asks for a drill to start now. Read at once, so a visit that ends early can't leave it behind.
  const autoStart = sessionStorage.getItem('pitchline.coachStart');
  sessionStorage.removeItem('pitchline.coachStart');
  let destroyed = false, stopFlag = false, running = false, micOn = false, raf = 0;
  let cur = null;        // the rep on screen: {rep, start (ctx time), frames, status, result}
  let nodes = [];        // guide and simulated-voice oscillators, to cut off on stop
  const nat = { on: false, stopWatch: null, mem: null, msg: '', lat: null, silent: false };
  const monMode = normMonMode(app.settings.monitor_mode);

  root.append(h('header', { class: 'page-head' }, h('div', {},
    h('h1', {}, 'Coach'),
    h('p', { class: 'dim' }, 'Short drills for your weak spots, about 10 minutes. Listen to the guide, hear it in your head, then sing it back.'))));
  const body = h('div', { class: 'coach' }, h('p', { class: 'dim small' }, 'Working out your routine…'));
  root.append(body);

  const [profile, saved, savedChecks] = await Promise.all([
    api.profile().catch(() => null),
    api.drills().catch(() => ({ sessions: [] })),
    api.skillchecks().catch(() => ({ checks: [] })),
  ]);
  if (destroyed) return () => {};
  let sessions = saved.sessions || [];
  let plan = planRoutine(profile, sessions, app.settings);
  const voice = plan.voice;

  // ---- runner (shown while a drill runs) ----
  const canvas = h('canvas', { class: 'coach-canvas' });
  const runTitle = h('div', { class: 'coach-run-title' });
  const runLevel = h('div', { class: 'dim small' });
  const runCount = h('span', { class: 'chip' });
  const status = h('div', { class: 'coach-status' });
  const cueList = h('ul', { class: 'coach-cues' });
  const chips = h('div', { class: 'coach-chips' });
  const stopBtn = h('button', { class: 'btn sm', onclick: () => { stopFlag = true; } }, icon('x', 13), 'Stop');
  const skipBtn = h('button', { class: 'btn sm ghost', onclick: () => { skipFlag = true; } }, 'Next drill');
  let skipFlag = false;
  const runner = h('section', { class: 'card coach-run', hidden: true },
    h('div', { class: 'row between' }, h('div', {}, runTitle, runLevel), h('div', { class: 'row gap' }, runCount, skipBtn, stopBtn)),
    canvas, status, cueList, chips);

  // ---- mic and monitoring ----
  const micNote = h('div', { class: 'dim small coach-mic' });
  const monMsg = h('div', { class: 'small coach-warn', hidden: true });
  function renderMon() {
    const how = monMode === 'mac' ? 'You hear yourself through the Mac’s headphone jack' : 'You hear yourself through your mic’s jack';
    const lat = monMode === 'mac' && nat.on ? formatLatency(nat.lat) : '';
    micNote.textContent = `${simOn ? 'Simulated singer' : micOn ? 'Mic on' : 'The mic turns on when you start'} · ${how}${lat ? ` (${lat})` : ''}, as set on the practice screen.`;
    const msgs = [nat.msg, nat.silent ? SILENT_MSG : ''].filter(Boolean);
    monMsg.textContent = msgs.join(' · ');
    monMsg.hidden = !msgs.length;
  }
  async function monitorOn() {
    if (simOn) return; // never start the real monitor for the test singer
    const s = app.settings;
    if (monMode === 'mac') {
      engine.setMonitor(0); // the native helper plays your voice and its echo
      if (nat.on) return;
      const f = +localStorage.getItem(MON_FRAMES_KEY);
      try {
        const st = await setNativeMonitor({ on: true, level: s.monitor_volume || 0.8, echo: s.monitor_reverb ?? 0.3, frames: [16, 32, 64].includes(f) ? f : 16 });
        // Left while it started: the page's cleanup saw it off, so stop it here (it played your voice on).
        if (destroyed) { setNativeMonitor({ on: false }).catch(() => {}); return; }
        nat.on = true; nat.msg = ''; nat.lat = st?.latency_ms ?? null; nat.mem = null;
        nat.stopWatch = watchMonitor(onMonState, 2000);
      } catch (e) { nat.msg = startFailure(e); }
    } else {
      engine.setMonitor(1, s.monitor_reverb ?? 0.3, false); // mic's jack: only Pitchline's echo, never the dry voice
    }
    renderMon();
  }
  function onMonState(st) {
    if (destroyed || !nat.on) return;
    const r = watchStep(nat.mem, st, Date.now());
    nat.mem = r.mem; nat.lat = st?.latency_ms ?? nat.lat; nat.silent = r.silent;
    if (r.lost) { nat.on = false; nat.stopWatch?.(); nat.stopWatch = null; nat.msg = startFailure({ state: st, message: st.error || 'The monitor stopped' }); }
    renderMon();
  }
  async function monitorOff() {
    engine.setMonitor(0);
    nat.stopWatch?.(); nat.stopWatch = null; nat.silent = false;
    if (nat.on) { nat.on = false; await setNativeMonitor({ on: false }).catch(() => {}); }
  }
  // Finished: mic and monitor off (the mic light goes out); ensureMic reopens both for the next drill.
  async function releaseIO() {
    if (!micOn || running) return;
    micOn = false;
    if (!simOn) engine.stopMic();
    await monitorOff();
  }
  async function ensureMic() {
    if (micOn) return true;
    try {
      await engine.resume();
      if (!simOn) await engine.startMic(app.micDeviceId);
      if (destroyed) return false; // you left while the mic opened (engine.startMic closed it)
      const s = app.settings;
      engine.latency = simOn ? 0 : (s.latency_ms != null ? s.latency_ms / 1000 : engine.estimatedLatency());
      micOn = true;
      await monitorOn();
    } catch (e) {
      nat.msg = e.name === 'NotAllowedError' ? 'Microphone access is blocked: allow it in System Settings → Privacy & Security → Microphone.' : `Microphone unavailable: ${e.message}`;
    }
    renderMon();
    return micOn;
  }
  // Voiced seconds while a rep is on, logged for the voice-load meter when the drill is saved.
  let voicedS = 0, lastFrT = null;
  const logVoiced = (leaving = false) => {
    const s = Math.round(voicedS); voicedS = 0;
    if (s < 5) return;
    // Leaving the page (route change or pagehide): keepalive, and no meter redraw on a dead screen.
    if (leaving) api.logVoiceLeaving('coach', s);
    else api.logVoice('coach', s).then(() => renderLoad()).catch(() => {});
  };
  const onPageHide = () => logVoiced(true);
  window.addEventListener('pagehide', onPageHide);
  const onPitch = (fr) => {
    if (!cur) return;
    if (Number.isFinite(fr.midi) && lastFrT != null && fr.t - lastFrT > 0 && fr.t - lastFrT <= 0.25) voicedS += fr.t - lastFrT;
    lastFrT = fr.t;
    const t = fr.t - (simOn ? 0 : engine.latency) - cur.start;
    cur.frames.push({ t, midi: fr.midi, db: fr.db });
  };
  engine.onPitch = onPitch;

  // ---- guide tones: a soft organ-piano (triangle + a quiet octave sine, quick attack, gentle decay) ----
  function tone(ctx, n, start) {
    const t = start + n.t, f = midiToHz(n.midi);
    const g = ctx.createGain(), lp = ctx.createBiquadFilter(), o1 = ctx.createOscillator(), o2 = ctx.createOscillator(), g2 = ctx.createGain();
    lp.type = 'lowpass'; lp.frequency.value = 2600;
    o1.type = 'triangle'; o2.type = 'sine'; g2.gain.value = 0.22;
    o1.frequency.setValueAtTime(f, t); o2.frequency.setValueAtTime(2 * f, t);
    if (n.glide) {
      o1.frequency.exponentialRampToValueAtTime(midiToHz(n.to), t + n.d);
      o2.frequency.exponentialRampToValueAtTime(2 * midiToHz(n.to), t + n.d);
    }
    g.gain.setValueAtTime(0, t);
    g.gain.linearRampToValueAtTime(GUIDE_VOL, t + 0.015);
    g.gain.setTargetAtTime(GUIDE_VOL * (n.glide ? 0.7 : 0.5), t + 0.015, n.glide ? 0.1 : 0.3);
    g.gain.setTargetAtTime(0, t + n.d, 0.05);
    o1.connect(g); o2.connect(g2).connect(g); g.connect(lp).connect(engine.master);
    for (const o of [o1, o2]) { o.start(t); o.stop(t + n.d + 0.4); }
    nodes.push(o1, o2);
  }
  // Test singer: a buzzy tone that sings each judged note back with known mistakes (lands short, scoops,
  // sinks), fed straight into the pitch worklet like a mic. Silent: it never reaches the speakers.
  let simBus = null;
  function simSing(ctx, rep, start, k) {
    if (!simBus) { simBus = ctx.createGain(); engine._attachWorklet(simBus); }
    const g = ctx.createGain(); g.gain.value = 0;
    g.connect(simBus);
    const o = ctx.createOscillator(); o.type = 'sawtooth';
    const lp = ctx.createBiquadFilter(); lp.type = 'lowpass'; lp.frequency.value = 1800;
    o.connect(lp).connect(g);
    const miss = [12, -18, 35, 5, -8, 70, 15, -4][k % 8];
    for (const n of rep.notes) {
      const glide = rep.key === 'siren';
      if (n.guide && !glide) continue;
      const t = start + n.t + 0.08, hz = (m, c = 0) => midiToHz(m + c / 100);
      const off = rep.key === 'onsets' ? ((k + Math.round(n.t * 3)) % 4 === 0 ? -90 : 4) : rep.key === 'edge' && n.midi === rep.top ? -miss : miss;
      o.frequency.setValueAtTime(hz(n.midi, off < -60 ? off : 0), t);
      o.frequency.linearRampToValueAtTime(hz(n.midi, off < -60 ? 0 : off), t + (off < -60 ? 0.15 : 0.06));
      if (glide) o.frequency.exponentialRampToValueAtTime(hz(n.to), t + n.d);
      if (rep.key === 'held') o.frequency.linearRampToValueAtTime(hz(n.midi, off - (k % 2 ? 30 : 5)), t + n.d - 0.1);
      g.gain.setValueAtTime(0, t);
      g.gain.linearRampToValueAtTime(0.5, t + 0.02);
      if (n.messa) { g.gain.linearRampToValueAtTime(0.9, t + n.d / 2); g.gain.linearRampToValueAtTime(0.3, t + n.d - 0.1); }
      g.gain.setValueAtTime(n.messa ? 0.3 : 0.5, t + n.d - 0.08); // (a ramp starts at the previous event)
      g.gain.linearRampToValueAtTime(0, t + n.d - 0.04);
    }
    o.start(start); o.stop(start + rep.dur);
    nodes.push(o);
  }
  function cutNodes() {
    for (const o of nodes) { try { o.stop(); } catch { /* already stopped */ } }
    nodes = [];
  }
  // The skill check's targets: a sung "ah" with no vibrato (skillcheck.js voiceHarmonics), because people
  // match a voice more accurately than a synthetic tone. One PeriodicWave per note, made once.
  const waves = new Map();
  function voiceTone(ctx, n, start) {
    const t = start + n.t, f = midiToHz(n.midi);
    if (!waves.has(n.midi)) {
      const amps = voiceHarmonics(f), real = new Float32Array(amps.length + 1), imag = new Float32Array(amps.length + 1);
      amps.forEach((a, i) => { imag[i + 1] = a; });
      waves.set(n.midi, ctx.createPeriodicWave(real, imag));
    }
    const o = ctx.createOscillator(), g = ctx.createGain();
    o.setPeriodicWave(waves.get(n.midi));
    o.frequency.setValueAtTime(f, t);
    g.gain.setValueAtTime(0, t);
    g.gain.linearRampToValueAtTime(VOICE_VOL, t + 0.06); // a sung onset, not a pluck
    g.gain.setTargetAtTime(VOICE_VOL * 0.85, t + 0.06, 0.4);
    g.gain.setTargetAtTime(0, t + n.d - 0.04, 0.04);
    o.connect(g).connect(engine.master);
    o.start(t); o.stop(t + n.d + 0.3);
    nodes.push(o);
  }
  // Test singer for the skill check: sings skillcheck.js simSegments (known mistakes) into the pitch worklet.
  function simCheck(ctx, rep, start) {
    if (!simBus) { simBus = ctx.createGain(); engine._attachWorklet(simBus); }
    const g = ctx.createGain(); g.gain.value = 0;
    g.connect(simBus);
    const o = ctx.createOscillator(); o.type = 'sawtooth';
    const lp = ctx.createBiquadFilter(); lp.type = 'lowpass'; lp.frequency.value = 1800;
    o.connect(lp).connect(g);
    for (const s of simSegments(rep, voice)) {
      const t = start + s.t;
      o.frequency.setValueAtTime(midiToHz(s.from), t);
      o.frequency.exponentialRampToValueAtTime(midiToHz(s.to), t + s.d);
      g.gain.setValueAtTime(0, t);
      g.gain.linearRampToValueAtTime(0.5, t + 0.02);
      g.gain.setValueAtTime(0.5, t + s.d - 0.04);
      g.gain.linearRampToValueAtTime(0, t + s.d);
    }
    o.start(start); o.stop(start + rep.dur);
    nodes.push(o);
  }

  // ---- one rep: play the guide, collect your pitch until the rep ends ----
  async function playRep(rep, k) {
    const ctx = engine.ctx;
    const start = ctx.currentTime + 0.2;
    cur = { rep, start, frames: [], result: null };
    for (const n of rep.notes) if (n.guide) (n.voice ? voiceTone : tone)(ctx, n, start);
    if (simOn) (rep.check ? simCheck(ctx, rep, start) : simSing(ctx, rep, start, k));
    const endAt = start + rep.dur;
    while (!destroyed && !stopFlag && !skipFlag && ctx.currentTime < endAt) await sleep(50);
    if (stopFlag || skipFlag || destroyed) cutNodes();
    else nodes = []; // everything scheduled for the rep has ended by itself
    return cur.frames;
  }

  // ---- the canvas: target bars (guide faded), ±50¢ bands for your notes, your pitch, a playhead ----
  function draw() {
    raf = requestAnimationFrame(draw);
    const dpr = window.devicePixelRatio || 1, W = canvas.clientWidth, H = canvas.clientHeight;
    if (!W || !H) return;
    if (canvas.width !== Math.round(W * dpr)) { canvas.width = Math.round(W * dpr); canvas.height = Math.round(H * dpr); }
    const g = canvas.getContext('2d');
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, W, H);
    if (!cur) return;
    const { rep, start, frames } = cur;
    const ms = rep.span || rep.notes.flatMap((n) => [n.midi, n.to ?? n.midi]); // span: the skill check's range slides
    const lo = Math.min(...ms) - 2.5, hi = Math.max(...ms) + 2.5;
    const L = 44, R = 12, T = 10, B = 18;
    const x = (t) => L + (t / rep.dur) * (W - L - R), y = (m) => T + ((hi - m) / (hi - lo)) * (H - T - B);
    g.font = '11px -apple-system, system-ui, sans-serif'; g.textBaseline = 'middle';
    const named = [...new Set([...rep.notes.map((n) => n.midi), ...(rep.marks || [])])];
    for (const m of named) {
      g.fillStyle = 'rgba(255,255,255,0.05)'; g.fillRect(L, y(m), W - L - R, 1);
      g.fillStyle = '#9aa3b5'; g.fillText(noteName(m), 6, y(m));
    }
    for (const n of rep.notes) {
      if (n.glide) {
        g.strokeStyle = 'rgba(34,211,238,0.55)'; g.lineWidth = 6; g.lineCap = 'round';
        g.beginPath(); g.moveTo(x(n.t), y(n.midi)); g.lineTo(x(n.t + n.d), y(n.to)); g.stroke();
        continue;
      }
      if (n.free) continue; // a range slide: no target to aim at
      const bh = Math.max(6, (y(n.midi - 0.5) - y(n.midi + 0.5)));
      if (n.guide) { g.fillStyle = 'rgba(255,255,255,0.13)'; g.fillRect(x(n.t), y(n.midi) - 4, x(n.t + n.d) - x(n.t), 8); continue; }
      g.fillStyle = 'rgba(124,108,255,0.18)'; g.fillRect(x(n.t), y(n.midi) - bh / 2, x(n.t + n.d) - x(n.t), bh);
      g.fillStyle = '#7c6cff'; g.fillRect(x(n.t), y(n.midi) - 1.5, x(n.t + n.d) - x(n.t), 3);
      if (n.messa) { // the loudness shape to sing: swell, then fade
        g.strokeStyle = 'rgba(124,108,255,0.6)'; g.lineWidth = 1.5; g.beginPath();
        g.moveTo(x(n.t), y(n.midi) - bh / 2); g.lineTo(x(n.t + n.d / 2), y(n.midi) - bh * 1.6); g.lineTo(x(n.t + n.d), y(n.midi) - bh / 2); g.stroke();
      }
    }
    // Your pitch, folded into the octave of the note you're aiming at (you may sing it an octave down).
    const judged = rep.notes.filter((n) => !n.guide || n.glide);
    for (const f of frames) {
      if (f.midi !== f.midi || f.t < 0 || f.t > rep.dur) continue;
      const n = judged.find((q) => f.t >= q.t - 0.12 && f.t <= q.t + q.d + 0.4);
      const target = n ? (n.glide ? n.midi + ((n.to - n.midi) * Math.min(1, Math.max(0, (f.t - n.t) / n.d))) : n.midi) : (lo + hi) / 2;
      const e = centsOff(f.midi, target), m = n?.free ? f.midi : target + e / 100; // a range slide is drawn as sung
      // The warm-up isn't scored, so it isn't coloured as right or wrong either.
      g.fillStyle = !n ? '#6b7385' : n.glide || n.free ? '#e9ecf2' : Math.abs(e) <= 25 ? '#34d399' : Math.abs(e) <= 50 ? '#a3e635' : '#fbbf24';
      g.fillRect(x(f.t) - 1, y(m) - 1.5, 2.5, 3);
    }
    const now = engine.ctx ? engine.ctx.currentTime - start : 0;
    if (now >= 0 && now <= rep.dur) { g.fillStyle = 'rgba(255,255,255,0.35)'; g.fillRect(x(now), T, 1, H - T - B); }
    const guideEnd = Math.max(...rep.notes.filter((n) => n.guide).map((n) => n.t + n.d));
    const singing = rep.notes.some((n) => !n.guide);
    status.textContent = cur.result ? cur.result : now < guideEnd && singing ? (rep.listen || 'Listen…') : singing ? (rep.sing || 'Your turn: sing it back') : 'Follow the slide';
  }

  // ---- running drills ----
  async function runDrill(idx, chain, next = false) {
    // One drill at a time: `running` is set before the mic opens (a double click started two at once).
    if (running && !next) return false;
    running = true;
    const d = plan.drills[idx];
    if (!(await ensureMic())) { running = false; startAll.disabled = false; renderList(); return false; }
    stopFlag = false; skipFlag = false;
    voicedS = 0; lastFrT = null; // seconds from an earlier stopped drill must not carry into this one
    runner.hidden = false; startAll.disabled = true;
    renderList();
    runTitle.textContent = d.title;
    clear(cueList).append(...d.cues.map((c) => h('li', {}, c)));
    clear(chips);
    runner.scrollIntoView({ behavior: 'smooth', block: 'start' });
    const max = maxLevel(d.key, voice);
    let level = d.level, oks = [];
    const results = [], t0 = Date.now();
    for (let k = 0; k < d.reps && !stopFlag && !skipFlag && !destroyed; k++) {
      runLevel.textContent = `${levelName(d.key, level, voice)}${d.scored ? ` · level ${level + 1} of ${max + 1}` : ''}`;
      runCount.textContent = `Rep ${k + 1} of ${d.reps}`;
      const rep = buildRep(d.key, level, voice, k, { stopAt: d.key === 'edge' ? edgeStop(results) : Infinity });
      const frames = await playRep(rep, k);
      if (stopFlag || skipFlag || destroyed) break;
      const s = { ...scoreRep(rep, frames), level, k };
      results.push(s);
      cur.result = repText(d.key, s);
      chips.append(h('span', { class: `chip coach-chip ${s.unscored ? '' : s.ok ? 'ok' : 'miss'}`, title: `Rep ${k + 1}` }, s.unscored ? (s.ok ? icon('check', 12) : '–') : cur.result));
      if (d.scored && d.key !== 'edge') {
        oks.push(s.ok);
        const step = adapt(oks, level, max);
        if (step) {
          level += step; oks = [];
          cur.result += step > 0 ? ` · Nice: stepping up to ${levelName(d.key, level, voice)}` : ` · Easing off to ${levelName(d.key, level, voice)}`;
        }
      }
      await sleep(900);
    }
    cutNodes();
    cur = null;
    const levelEnd = d.key === 'edge' ? sessionStep(results.map((r) => r.ok), d.level, max) : level;
    if (results.length && !destroyed) {
      try {
        await api.saveDrill(sessionRecord(d.key, d.level, levelEnd, results, t0 / 1000, (Date.now() - t0) / 1000));
        sessions = (await api.drills()).sessions || sessions;
      } catch { /* keep going: the next session starts from the old level */ }
      logVoiced();
      const landed = results.filter((r) => r.ok).length;
      status.textContent = d.scored ? `${landed} of ${results.length} landed. Next time: ${levelName(d.key, levelEnd, voice)}.` : 'Warm-up done.';
    } else logVoiced(destroyed); // Stopped before the first rep ended: the singing still counts toward the voice meter
    plan = planRoutine(profile, sessions, app.settings);
    const go = chain && !stopFlag && !destroyed && idx + 1 < plan.drills.length;
    if (go) {
      // The pause before the next drill still counts as running: Stop pressed now ends the routine (the next
      // drill used to clear it and start anyway), and Start can't begin a second drill alongside.
      renderList();
      await sleep(1500);
      if (!stopFlag && !destroyed) return runDrill(idx + 1, true, true);
    }
    running = false;
    startAll.disabled = false;
    renderList();
    if (!destroyed) { runCount.textContent = 'Done'; await releaseIO(); }
    return true;
  }

  // ---- the skill check: a short standard test placed against published norms (skillcheck.js). It runs
  // in the same runner as the drills (same guide path, mic, monitoring and canvas); results open at
  // #/coach/check/<id>. A stopped check isn't saved: only a complete one is comparable.
  let checks = savedChecks.checks || [];
  const checkCard = h('section', { class: `card coach-card sc-card ${focus === 'skillcheck' ? 'focus' : ''}`, 'data-drill': 'skillcheck' });
  function renderCheckCard() {
    const last = checks[0], p = last ? placements(last.metrics) : null;
    const when = last ? new Date(last.created * 1000).toLocaleDateString([], { month: 'short', day: 'numeric' }) : '';
    const mins = Math.ceil(buildCheck(voice).dur / 60);
    const lastLine = !last ? `Not taken yet. Takes about ${mins} minutes; find a quiet spot.`
      : `Last (${when}): ${last.metrics.matched != null ? `${Math.round(last.metrics.matched)}% of notes matched` : 'incomplete'}${p.overall ? ` · ${BAND_TEXT[p.overall].toLowerCase()} overall` : ''} · ${checks.length} check${checks.length === 1 ? '' : 's'}`;
    clear(checkCard).append(
      h('div', { class: 'coach-num sc-num' }, icon('flag', 14)),
      h('div', { class: 'grow' },
        h('div', { class: 'row between' }, h('div', { class: 'strong' }, 'Skill check: where do you stand?'), h('span', { class: 'chip' }, `${mins} min`)),
        h('div', { class: 'coach-why' }, 'A short standard test (single notes, jumps, new melodies, a long note and your range) compared with published studies of singers. Repeat it every week or two to see your trend.'),
        h('div', { class: 'small coach-prog' }, lastLine)),
      h('div', { class: 'sc-actions' },
        h('button', { class: `btn sm ${focus === 'skillcheck' ? 'primary' : ''}`, disabled: running, onclick: () => runCheck() }, icon('play', 13), 'Start'),
        last ? h('button', { class: 'btn sm ghost', onclick: () => navigate(`#/coach/check/${last.id}`) }, 'Results') : null));
  }
  async function runCheck() {
    // One at a time, as in runDrill: `running` is set before the mic opens. A double click on Start used to
    // run two checks at once (doubled targets, a shared `cur` and a TypeError in playRep).
    if (running) return;
    running = true;
    if (!(await ensureMic())) { running = false; startAll.disabled = false; renderList(); return; }
    const plan = buildCheck(voice);
    stopFlag = false; skipFlag = false;
    voicedS = 0; lastFrT = null; // seconds from an earlier stopped drill must not carry into this one
    runner.hidden = false; startAll.disabled = true; skipBtn.style.display = 'none'; // a check has no "next drill"
    renderList();
    runTitle.textContent = 'Skill check';
    runner.scrollIntoView({ behavior: 'smooth', block: 'start' });
    const results = [], t0 = Date.now();
    let k = 0;
    for (const [ti, task] of plan.tasks.entries()) {
      if (stopFlag || destroyed) break;
      runLevel.textContent = `Part ${ti + 1} of ${plan.tasks.length}: ${task.title}`;
      runCount.textContent = `${task.reps.length} to go`;
      clear(cueList).append(...task.cues.map((c) => h('li', {}, c)));
      clear(chips);
      status.textContent = task.how;
      await sleep(simOn ? 800 : 3000); // time to read what's next
      for (const [i, rep] of task.reps.entries()) {
        if (stopFlag || destroyed) break;
        runCount.textContent = `${i + 1} of ${task.reps.length}`;
        const frames = await playRep(rep, k++);
        if (stopFlag || destroyed) break;
        const r = scoreTrial(rep, frames);
        results.push(r);
        cur.result = trialText(r);
        chips.append(h('span', { class: `chip coach-chip ${r.ok ? 'ok' : 'miss'}`, title: `${task.title} ${i + 1}` }, cur.result));
        await sleep(700);
      }
      cur = null;
    }
    cutNodes();
    cur = null;
    running = false; startAll.disabled = false; skipBtn.style.display = '';
    renderList();
    if (destroyed) return;
    // The check is over (done or stopped): mic and monitor off, as after a drill (releaseIO). A stopped check
    // used to leave the mic open and the Mac's-jack monitor playing your voice until you left the page.
    await releaseIO();
    if (destroyed) return;
    if (stopFlag) { status.textContent = 'Skill check stopped. Nothing was saved: a check only counts when it’s complete.'; runCount.textContent = 'Stopped'; return; }
    status.textContent = 'Saving your results…';
    try {
      logVoiced();
      const saved = await api.saveSkillcheck(checkRecord(plan, results, summarize(plan, results), t0 / 1000, (Date.now() - t0) / 1000));
      navigate(`#/coach/check/${saved.id}`);
    } catch (e) { status.textContent = `Couldn’t save the skill check: ${e.message}`; }
  }

  // ---- today's spots and voice load (spots.js; the deck is backend/pitchline/spots.py) ----
  const todayCard = h('section', { class: 'card spots-card', 'data-card': 'today' }, h('p', { class: 'dim small' }, 'Looking for today’s spots…'));
  const loadCard = h('section', { class: 'card spots-card', 'data-card': 'load' });
  function openSpot(item) {
    // Opening it would leave a drill half-run (and its mic open): say so instead of doing nothing.
    if (running) { toast('A drill is running. Stop it first, then pick a spot to practise.', 'info', 4000); return; }
    const tg = deckTarget(item, app.songs.find((x) => x.id === item.song_id)?.duration);
    if (!tg) return;
    for (const [k, v] of Object.entries(tg.session)) sessionStorage.setItem(k, v);
    navigate(tg.hash);
  }
  async function renderToday() {
    let r;
    try { r = await api.spots(5); } catch { clear(todayCard).append(h('h3', {}, 'Today’s spots'), h('p', { class: 'dim small' }, 'Couldn’t load your spots just now.')); return; }
    if (destroyed) return;
    const c = r.counts || {};
    clear(todayCard).append(
      h('div', { class: 'row between' }, h('h3', {}, 'Today’s spots'),
        h('span', { class: 'chip' }, c.active ? `${c.due || 0} due · ${c.active} in your deck` : 'No spots yet')),
      r.spots.length ? h('p', { class: 'dim small' }, 'Short, spaced practice works best: start with the hardest, sing each until it lands 3 times in a row, then stop.')
        : h('p', { class: 'dim small' }, c.active ? 'Nothing is due today. Your spots come back on their own schedule.' : 'Sing a few songs and the places that need the most work will show up here.'),
      ...r.spots.map((x) => h('div', { class: 'spot-row', 'data-spot': x.id },
        h('div', { class: 'grow' },
          h('div', { class: 'strong' }, x.text),
          h('div', { class: 'dim small' }, `${x.yesterday ? 'From yesterday · ' : ''}${boxText(x.box)}`)),
        h('button', { class: 'btn sm primary', onclick: () => openSpot(x) }, icon('play', 13), 'Practise'))));
  }
  async function renderLoad() {
    let v;
    try { v = await api.voiceload(); } catch { return; }
    if (destroyed) return;
    const top = Math.max(10, ...v.days.map((d) => d.minutes));
    const note = loadNote(v);
    const goal = v.goal_min;
    const input = h('input', { type: 'number', min: 10, max: 1200, step: 5, class: 'spot-goal', value: goal || '', placeholder: 'minutes', 'aria-label': 'Weekly minutes goal' });
    clear(loadCard).append(...[
      h('div', { class: 'row between' }, h('h3', {}, 'Voice load'), h('span', { class: 'chip' }, `Today ${minutesText(v.today_min)} · this week ${minutesText(v.week_min)}`)),
      h('div', { class: 'load-bars', title: 'Minutes sung, last 7 days' }, v.days.map((d) =>
        h('i', { style: `height:${Math.max(3, Math.round(d.minutes / top * 34))}px`, title: `${d.date}: ${minutesText(d.minutes)}` }))),
      h('p', { class: 'dim small' }, `Voiced minutes only (your takes, spot drills and Coach). Last week: ${minutesText(v.last_week_min)}. Short blocks, water, and a rest day now and then keep your voice fresh.`),
      note ? h('p', { class: 'small coach-warn' }, note) : null,
      h('div', { class: 'row gap spot-goal-row' },
        h('span', { class: 'small' }, 'Weekly goal (optional)'), input, h('span', { class: 'dim small' }, 'min'),
        h('button', { class: 'btn sm', onclick: async () => {
          const m = parseFloat(input.value);
          // The engine accepts 10-1200 min (or empty to clear). A value outside it used to fail silently (the
          // message only went into the input's tooltip), so say it here.
          if (Number.isFinite(m) && m > 0 && (m < 10 || m > 1200)) { toast('Pick a weekly goal between 10 and 1200 minutes, or leave it empty for none.', 'error'); return; }
          try { await api.setGoal(Number.isFinite(m) && m > 0 ? m : null); renderLoad(); } catch (e) { toast(e.message, 'error'); }
        } }, 'Save')),
      goal ? h('p', { class: 'small' }, `${minutesText(v.week_min)} of ${goal} min this week${v.goal_met ? ' · goal met, so rest days won’t break your streak' : ''}. ${v.streak_days ? `${v.streak_days}-day streak.` : ''}`) : null,
      h('p', { class: 'dim small' }, `${DOCTOR_NOTE} Stop if anything hurts.`)].filter(Boolean));
  }
  renderToday(); renderLoad();

  // ---- the routine list ----
  const list = h('div', { class: 'coach-list' });
  function renderList() {
    clear(list).append(...plan.drills.map((d, i) => {
      const focused = focus && d.key === focus;
      return h('section', { class: `card coach-card ${focused ? 'focus' : ''}`, 'data-drill': d.key },
        h('div', { class: 'coach-num' }, i + 1),
        h('div', { class: 'grow' },
          h('div', { class: 'row between' }, h('div', { class: 'strong' }, d.title), h('span', { class: 'chip' }, `${d.minutes} min`)),
          d.why ? h('div', { class: 'coach-why' }, d.why) : null,
          h('div', { class: 'dim small' }, `${d.how} ${d.scored ? `Now: ${d.levelName}.` : ''}`),
          h('div', { class: 'small coach-prog' }, d.progress)),
        h('button', { class: `btn sm ${focused ? 'primary' : ''}`, disabled: running, onclick: () => runDrill(i, false) }, icon('play', 13), 'Start'));
    }));
    renderCheckCard();
  }
  renderList();
  const startAll = h('button', { class: 'btn primary', onclick: () => !running && runDrill(0, true) }, icon('play', 14), `Start the routine (${Math.round(plan.minutes)} min)`);
  clear(body).append(
    h('div', { class: 'row between coach-top' }, h('div', {}, micNote, monMsg), startAll),
    runner, todayCard, loadCard, checkCard, list,
    h('p', { class: 'dim small' }, 'Stop if anything hurts or your voice feels tired. Short daily sessions beat long ones.'));
  renderMon();
  if (focus) (focus === 'skillcheck' ? checkCard : list.querySelector(`[data-drill="${focus}"]`))?.scrollIntoView({ block: 'center' });
  draw();
  // Today's session (session.js): its card above the runner, and the drill it asked to start.
  runner.before(sessionEntry());
  const autoIdx = autoStart ? plan.drills.findIndex((d) => d.key === autoStart) : -1;
  if (autoIdx >= 0) runDrill(autoIdx, false);

  return async () => {
    destroyed = true; stopFlag = true;
    window.removeEventListener('pagehide', onPageHide);
    logVoiced(true); // leaving mid-drill used to log nothing
    cancelAnimationFrame(raf);
    cutNodes();
    if (engine.onPitch === onPitch) engine.onPitch = null;
    if (!simOn) engine.stopMic(); // also closes a mic still opening (engine.startMic): micOn isn't set yet then
    await monitorOff();
  };
}
