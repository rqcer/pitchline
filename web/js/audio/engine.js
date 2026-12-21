// Audio engine: plays the separated stems, captures the mic through the pitch worklet,
// and maps everything onto the song's timeline.
//
// Timelines:
//   song time    - seconds in the original song (what the analysis uses)
//   buffer time  - seconds in the loaded render (= song time / speed when slowed down)
//   context time - AudioContext clock

import { hzToMidi } from '../music.js';
import { liveSmoother, LIVE } from './yin.js';

export class AudioEngine {
  constructor() {
    this.ctx = null;
    this.buffers = { inst: null, vocal: null };
    this.sources = [];
    this.playing = false;
    this.speed = 1;
    this.startCtx = 0;
    this.startBuf = 0;
    this.pausedSong = 0;
    this.loop = null; // {a, b, lead} in song seconds
    this.micStream = null;
    this.micNode = null;
    this._micGen = 0; // bumped by every stopMic (startMic opens the mic only if none came meanwhile)
    this.worklet = null;
    this.simSource = null;
    this._latency = 0; // see `latency`
    this.onPitch = null; // (frame {t, songT, midi, db, conf})
    this.onEnded = null;
    this.onWrap = null;
    this.recChunks = [];
    this.recording = false;
    this.smoother = liveSmoother();  // a reading every 5 ms (see LIVE in yin.js)
    // (songT) => the melody note (MIDI) you should be singing then, or NaN. Set by the practice
    // screen; it settles which octave a reading is in when the tracker is unsure.
    this.hintAt = null;
    this.lastSongT = 0;
    this.loadedKey = null;
    this.outputDeviceId = '';
    this.monitorLevel = 0; // how loud you hear yourself (setMonitor)
  }

  // One set-up, shared by callers that arrive while it runs (a double click on a first Start): the second
  // used to find the context made but no graph yet (no master, no worklet module) and threw.
  init() {
    if (!this._ready) this._ready = this._setup().catch((e) => { this._ready = null; throw e; });
    return this._ready;
  }

  async _setup() {
    if (this.ctx) return;
    this.ctx = new AudioContext({ latencyHint: 'interactive' });
    if (this.outputDeviceId) await this.setOutputDevice(this.outputDeviceId);
    await this.ctx.audioWorklet.addModule('/js/audio/pitch-worklet.js');
    this.master = this.ctx.createGain();
    this.master.connect(this.ctx.destination);
    this.instGain = this.ctx.createGain();
    this.vocalGain = this.ctx.createGain();
    this.instGain.connect(this.master);
    this.vocalGain.connect(this.master);
    this.sink = this.ctx.createGain();
    this.sink.gain.value = 0;
    this.sink.connect(this.ctx.destination);
  }

  // ---- output device: where Pitchline's sound plays ('' = the Mac's default output) ----------
  async setOutputDevice(deviceId) {
    this.outputDeviceId = deviceId || '';
    if (!this.ctx || typeof this.ctx.setSinkId !== 'function') return true;
    if ((this.ctx.sinkId || '') === this.outputDeviceId) return true;
    try {
      await this.ctx.setSinkId(this.outputDeviceId);
      return true;
    } catch (e) {
      console.warn('Could not switch audio output', e);
      if (this.outputDeviceId) { try { await this.ctx.setSinkId(''); } catch { /* keep playing */ } }
      return false;
    }
  }

  /** A short two-note chime, to check which headphones or speakers Pitchline plays through. */
  async playTestSound() {
    await this.resume();
    const t = this.ctx.currentTime + 0.02;
    for (const [i, f] of [[0, 660], [1, 880]]) {
      const o = this.ctx.createOscillator(), g = this.ctx.createGain();
      o.frequency.value = f;
      g.gain.setValueAtTime(0, t + i * 0.18);
      g.gain.linearRampToValueAtTime(0.25, t + i * 0.18 + 0.01);
      g.gain.exponentialRampToValueAtTime(0.001, t + i * 0.18 + 0.32);
      o.connect(g).connect(this.ctx.destination);
      o.start(t + i * 0.18);
      o.stop(t + i * 0.18 + 0.35);
    }
  }

  async resume() {
    await this.init();
    if (this.ctx.state !== 'running') await this.ctx.resume();
  }

  get sampleRate() { return this.ctx ? this.ctx.sampleRate : 48000; }

  // Seconds subtracted from mic timestamps: the round trip from playing a sample to hearing it in the
  // mic, which is also how late the headphone leak reaches the mic (the worklet's bleed gate uses it).
  get latency() { return this._latency; }
  set latency(s) {
    this._latency = s;
    if (this.worklet) this.worklet.port.postMessage({ type: 'latency', s });
  }

  // ---- loading ------------------------------------------------------------------------------
  async loadStems(songId, shift = 0, speed = 1, onStatus = () => {}) {
    await this.init();
    const key = `${songId}|${shift}|${speed}`;
    if (this.loadedKey === key && this.buffers.inst) return;
    const q = `shift=${shift}&speed=${speed}`;
    const slow = shift !== 0 || speed !== 1;
    onStatus(slow ? 'Preparing the new key/speed (first time takes a few seconds)…' : 'Loading audio…');
    const fetchBuf = async (stem) => {
      const res = await fetch(`/api/songs/${songId}/audio/${stem}?${q}`);
      if (!res.ok) {
        let msg = `Could not load ${stem}`;
        try { msg = (await res.json()).detail || msg; } catch { /* ignore */ }
        throw new Error(msg);
      }
      return this.ctx.decodeAudioData(await res.arrayBuffer());
    };
    const seq = (this.loadSeq = (this.loadSeq || 0) + 1);
    const [inst, vocal] = await Promise.all([fetchBuf('instrumental'), fetchBuf('vocals')]);
    if (seq !== this.loadSeq) {
      // A newer key/speed was requested while this one loaded: drop it.
      const err = new Error('superseded');
      err.name = 'StaleLoad';
      throw err;
    }
    const wasPlaying = this.playing;
    const at = this.songTime();
    this.stopSources();
    this.buffers = { inst, vocal };
    this.guide = null; // placed for the old key/speed: the page sets it again (selftune.js)
    this.speed = speed;
    this.loadedKey = key;
    this.playing = false;
    this.pausedSong = at;
    if (wasPlaying) this.play(at);
  }

  // The guide vocal can be your own take, in tune (selftune.js), placed on the buffer timeline like a
  // recording; null = the original singer. Takebacks keep the original singer either way.
  setGuide(buf) {
    if ((this.guide || null) === (buf || null)) return;
    this.guide = buf || null;
    if (this.playing) this.play(this.songTime());
  }

  get durationSong() {
    return this.buffers.inst ? this.buffers.inst.duration * this.speed : 0;
  }

  // ---- transport ----------------------------------------------------------------------------
  setVolumes(inst, vocal) {
    if (!this.ctx) return;
    const t = this.ctx.currentTime;
    this.instGain.gain.setTargetAtTime(inst, t, 0.03);
    this.vocalGain.gain.setTargetAtTime(vocal, t, 0.03);
  }

  stopSources() {
    for (const s of this.sources) {
      try { s.onended = null; s.stop(); } catch { /* already stopped */ }
      try { s.disconnect(); } catch { /* ignore */ }
    }
    this.sources = [];
    if (this.simSource) {
      try { this.simSource.stop(); } catch { /* ignore */ }
      this.simSource = null;
    }
  }

  play(fromSong = null) {
    if (!this.buffers.inst) return;
    const start = fromSong == null ? this.pausedSong : fromSong;
    this.stopSources();
    const ctx = this.ctx;
    const when = ctx.currentTime + 0.06;
    let offBuf = Math.max(0, Math.min(start / this.speed, this.buffers.inst.duration - 0.05));
    const mk = (buf, gain) => {
      const src = ctx.createBufferSource();
      src.buffer = buf;
      if (this.loop) {
        src.loop = true;
        src.loopStart = Math.max(0, (this.loop.a - this.loop.lead) / this.speed);
        src.loopEnd = Math.min(buf.duration, this.loop.b / this.speed);
      }
      src.connect(gain);
      return src;
    };
    if (this.loop) {
      const ls = Math.max(0, (this.loop.a - this.loop.lead) / this.speed);
      const le = this.loop.b / this.speed;
      if (offBuf < ls || offBuf >= le) offBuf = ls;
    }
    const inst = mk(this.buffers.inst, this.instGain);
    const vocal = mk(this.guide || this.buffers.vocal, this.vocalGain);
    inst.start(when, offBuf);
    vocal.start(when, offBuf);
    inst.onended = () => {
      if (this.sources[0] === inst && this.playing) {
        this.playing = false;
        this.pausedSong = 0;
        if (this.onEnded) this.onEnded();
      }
    };
    this.sources = [inst, vocal];
    this.startCtx = when;
    this.startBuf = offBuf;
    this.playing = true;
    this.lastSongT = offBuf * this.speed;
    if (this.simBuffer) this._startSim(when, offBuf);
    this._setRecording(true);
  }

  pause() {
    if (!this.playing) return;
    this.pausedSong = this.songTime();
    this.playing = false;
    this.stopSources();
    this._setRecording(false);
  }

  seek(songT) {
    const t = Math.max(0, Math.min(songT, this.durationSong - 0.05));
    if (this.playing) this.play(t);
    else this.pausedSong = t;
  }

  setLoop(loop) {
    // loop: {a, b, lead} in song seconds, or null.
    const at = this.songTime();
    this.loop = loop;
    if (this.playing) this.play(loop ? loop.a - loop.lead : at);
    else if (loop) this.pausedSong = Math.max(0, loop.a - loop.lead);
  }

  bufferPosAt(ctxTime) {
    let p = this.startBuf + (ctxTime - this.startCtx);
    if (this.loop && this.sources.length) {
      const src = this.sources[0];
      const ls = src.loopStart, le = src.loopEnd;
      if (le > ls && p >= le) p = ls + ((p - le) % (le - ls));
    }
    return Math.max(0, p);
  }

  songTimeAt(ctxTime) {
    if (!this.playing) return this.pausedSong;
    if (ctxTime < this.startCtx) return this.startBuf * this.speed - (this.startCtx - ctxTime) * this.speed;
    return this.bufferPosAt(ctxTime) * this.speed;
  }

  // Song time of what you are hearing right now (accounts for output latency).
  songTime() {
    if (!this.playing || !this.ctx) return this.pausedSong;
    let ctxNow = this.ctx.currentTime;
    if (this.ctx.getOutputTimestamp) {
      const ts = this.ctx.getOutputTimestamp();
      if (ts.contextTime > 0 && ts.performanceTime > 0) {
        ctxNow = ts.contextTime + (performance.now() - ts.performanceTime) / 1000;
      }
    }
    return this.songTimeAt(ctxNow);
  }

  estimatedLatency() {
    if (!this.ctx) return 0.03;
    const out = (this.ctx.outputLatency || 0) + (this.ctx.baseLatency || 0);
    let input = 0.01;
    const track = this.micStream?.getAudioTracks?.()[0];
    const s = track?.getSettings?.();
    if (s && typeof s.latency === 'number') input = s.latency;
    return out + input;
  }

  // ---- microphone ---------------------------------------------------------------------------
  async startMic(deviceId = null) {
    await this.resume();
    this.stopMic();
    const gen = this._micGen; // stopMic() moves it on: a stop (or a newer start) while the mic opens wins
    const constraints = {
      audio: {
        echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 1,
        ...(deviceId ? { deviceId: { exact: deviceId } } : {}),
      },
    };
    const stream = await navigator.mediaDevices.getUserMedia(constraints);
    if (gen !== this._micGen) {
      // You left the screen (its cleanup stopped the mic) or a double click opened it again meanwhile: close
      // this one, or it stays open (macOS shows the mic in use) with nothing listening.
      stream.getTracks().forEach((t) => t.stop());
      return stream.getAudioTracks()[0]?.label || 'Microphone';
    }
    this.micStream = stream;
    this.micNode = this.ctx.createMediaStreamSource(this.micStream);
    this._attachWorklet(this.micNode);
    if (this.monGain) this.micNode.connect(this.monGain);
    return this.micStream.getAudioTracks()[0]?.label || 'Microphone';
  }

  stopMic() {
    this._micGen++;
    if (this.micStream) this.micStream.getTracks().forEach((t) => t.stop());
    this.micStream = null;
    if (this.micNode) { try { this.micNode.disconnect(); } catch { /* ignore */ } }
    this.micNode = null;
  }

  // Testing aid: feed an audio buffer into the pitch tracker in sync with playback, as if sung.
  async useSimulatedInput(url) {
    await this.init();
    const res = await fetch(url);
    if (!res.ok) throw new Error(`simulate: ${res.status}`);
    this.simBuffer = await this.ctx.decodeAudioData(await res.arrayBuffer());
    this.simGain = this.ctx.createGain();
    this._attachWorklet(this.simGain);
    if (this.monGain) this.simGain.connect(this.monGain);
  }

  // ---- live monitoring: hear your own voice in your headphones --------------------------------
  // mic -> level -> (dry + a little room echo) -> output. Off when the level is 0. With `dry` false
  // only the echo plays: for headphones in the mic's own jack, which already gives you your dry voice
  // with no delay (the echo's pre-delay and tail hide Pitchline's own latency).
  // Straight to the output, never through `master`: master is also the bleed gate's picture of what
  // the app plays (worklet input 1), and your own voice in it would look like headphone leakage and
  // hide your pitch.
  setMonitor(volume, echo = 0, dry = true) {
    if (!this.ctx) return;
    if (!this.monGain) {
      const ctx = this.ctx;
      this.monGain = ctx.createGain();
      this.monGain.gain.value = 0;
      this.monDry = ctx.createGain();
      this.monWet = ctx.createGain();
      this.monVerb = ctx.createConvolver();
      this.monVerb.buffer = roomImpulse(ctx);
      this.monGain.connect(this.monDry).connect(ctx.destination);
      this.monGain.connect(this.monVerb).connect(this.monWet).connect(ctx.destination);
      if (this.micNode) this.micNode.connect(this.monGain);
      if (this.simGain) this.simGain.connect(this.monGain);
    }
    const t = this.ctx.currentTime;
    this.monitorLevel = Math.max(0, Math.min(1, volume || 0));
    this.monGain.gain.setTargetAtTime(this.monitorLevel, t, 0.02);
    this.monDry.gain.setTargetAtTime(dry ? 1 - 0.4 * echo : 0, t, 0.02);
    this.monWet.gain.setTargetAtTime(0.8 * echo, t, 0.02);
  }

  _startSim(when, offBuf) {
    const src = this.ctx.createBufferSource();
    src.buffer = this.simBuffer;
    // The simulated take is on the song timeline (speed 1); loop it with the music like a singer would.
    if (this.loop) {
      src.loop = true;
      src.loopStart = Math.max(0, this.loop.a - this.loop.lead);
      src.loopEnd = Math.min(this.simBuffer.duration, this.loop.b);
    }
    src.connect(this.simGain);
    src.start(when, offBuf * this.speed);
    this.simSource = src;
  }

  get simulated() { return !!this.simBuffer; }

  _attachWorklet(sourceNode) {
    if (!this.worklet) {
      this.worklet = new AudioWorkletNode(this.ctx, 'pitch-processor', {
        numberOfInputs: 2, numberOfOutputs: 1, outputChannelCount: [1],
      });
      this.worklet.connect(this.sink);
      this.worklet.port.onmessage = (e) => this._onWorklet(e.data);
      // Input 1: everything we play (instrumental, guide vocal, takebacks), so the tracker can tell
      // the music leaking from your headphones into the mic apart from your voice.
      this.master.connect(this.worklet, 0, 1);
      this.worklet.port.postMessage({ type: 'latency', s: this._latency });
    }
    sourceNode.connect(this.worklet);
  }

  _onWorklet(m) {
    if (m.type === 'pitch') {
      const lat = this.simulated ? 0 : this.latency;
      const songT = this.songTimeAt(m.t - lat);
      let midi = NaN;
      if (m.f0 > 0 && m.conf >= 0.5) midi = hzToMidi(m.f0);
      const hint = this.playing && this.hintAt ? this.hintAt(songT) : NaN;
      midi = this.smoother.push(midi, m.conf, hint);
      if (this.playing && songT < this.lastSongT - 0.5 && this.onWrap) this.onWrap(this.lastSongT, songT);
      if (this.playing) this.lastSongT = songT;
      // The smoothed line shows each change a little late (see LIVE.shiftMs): place it where it was sung.
      const shownT = this.songTimeAt(m.t - lat - LIVE.shiftMs / 1000);
      if (this.onPitch) this.onPitch({ t: m.t, songT: shownT, midi, db: m.db, conf: m.conf, playing: this.playing });
    } else if (m.type === 'rec') {
      if (this.playing) this.recChunks.push({ t: m.t, data: m.data, bufPos: this.bufferPosAt(m.t - (this.simulated ? 0 : this.latency)) });
    }
  }

  _setRecording(on) {
    if (this.worklet) this.worklet.port.postMessage({ type: 'record', on });
  }

  resetRecording() { this.recChunks = []; }

  // Assemble the recorded voice on the buffer timeline (for playback next to the instrumental).
  buildRecording() {
    if (!this.recChunks.length || !this.buffers.inst) return null;
    const sr = this.ctx.sampleRate;
    const len = Math.ceil(this.buffers.inst.duration * sr);
    const out = new Float32Array(len);
    let any = false;
    for (const c of this.recChunks) {
      const start = Math.round(c.bufPos * sr);
      for (let i = 0; i < c.data.length; i++) {
        const k = start + i;
        if (k >= 0 && k < len) { out[k] = c.data[i]; any = true; }
      }
    }
    if (!any) return null;
    const buf = this.ctx.createBuffer(1, len, sr);
    buf.copyToChannel(out, 0);
    return buf;
  }

  // The recorded voice as 16-bit WAV, from your first to your last recorded sample (buffer timeline),
  // for the precise pitch pass and saving the take. Returns {blob, offset} or null.
  recordingWav() {
    if (!this.recChunks.length || !this.ctx) return null;
    const sr = this.ctx.sampleRate;
    let a = Infinity, b = -Infinity;
    for (const c of this.recChunks) { a = Math.min(a, c.bufPos); b = Math.max(b, c.bufPos + c.data.length / sr); }
    const len = Math.ceil((b - a) * sr);
    if (!(len > sr * 0.2)) return null;
    const pcm = new Int16Array(len);
    for (const c of this.recChunks) {
      const start = Math.round((c.bufPos - a) * sr);
      for (let i = 0; i < c.data.length; i++) {
        const k = start + i;
        if (k >= 0 && k < len) pcm[k] = Math.max(-32768, Math.min(32767, Math.round(c.data[i] * 32767)));
      }
    }
    const head = new DataView(new ArrayBuffer(44));
    const str = (o, s) => { for (let i = 0; i < s.length; i++) head.setUint8(o + i, s.charCodeAt(i)); };
    str(0, 'RIFF'); head.setUint32(4, 36 + len * 2, true); str(8, 'WAVE'); str(12, 'fmt ');
    head.setUint32(16, 16, true); head.setUint16(20, 1, true); head.setUint16(22, 1, true);
    head.setUint32(24, sr, true); head.setUint32(28, sr * 2, true); head.setUint16(32, 2, true);
    head.setUint16(34, 16, true); str(36, 'data'); head.setUint32(40, len * 2, true);
    return { blob: new Blob([head.buffer, pcm.buffer], { type: 'audio/wav' }), offset: a };
  }

  // A saved take's recording (decoded) placed on the buffer timeline, for playTakeback.
  placeRecording(decoded, offset) {
    if (!this.buffers.inst) return null;
    const sr = this.ctx.sampleRate;
    const len = Math.ceil(this.buffers.inst.duration * sr);
    const out = new Float32Array(len);
    const src = decoded.getChannelData(0), at = Math.round(offset * sr);
    for (let i = 0; i < src.length && at + i < len; i++) if (at + i >= 0) out[at + i] = src[i];
    const buf = this.ctx.createBuffer(1, len, sr);
    buf.copyToChannel(out, 0);
    return buf;
  }

  // Play the take back: instrumental (+ optional original vocal) + your recording, from song time t0.
  playTakeback(recBuffer, t0 = 0, withOriginal = false, onEnd = null) {
    this.stopTakeback();
    const ctx = this.ctx;
    const when = ctx.currentTime + 0.05;
    const off = Math.max(0, t0 / this.speed);
    const srcs = [];
    const add = (buf, gainValue) => {
      if (!buf) return;
      const g = ctx.createGain();
      g.gain.value = gainValue;
      g.connect(this.master);
      const s = ctx.createBufferSource();
      s.buffer = buf;
      s.connect(g);
      s.start(when, Math.min(off, buf.duration - 0.01));
      srcs.push(s);
    };
    add(this.buffers.inst, 0.8);
    if (withOriginal) add(this.buffers.vocal, 0.6);
    add(recBuffer, 1.4);
    if (srcs.length && onEnd) srcs[srcs.length - 1].onended = onEnd;
    this.takeback = { srcs, when, off };
  }

  takebackSongTime() {
    if (!this.takeback) return null;
    return (this.takeback.off + (this.ctx.currentTime - this.takeback.when)) * this.speed;
  }

  stopTakeback() {
    if (!this.takeback) return;
    for (const s of this.takeback.srcs) { try { s.onended = null; s.stop(); } catch { /* ignore */ } }
    this.takeback = null;
  }

  // ---- latency calibration: clicks out, onsets in --------------------------------------------
  async calibrate({ clicks = 10, bpm = 90, onProgress = () => {} } = {}) {
    await this.resume();
    if (!this.micStream && !this.simulated) throw new Error('Turn on your microphone first.');
    const ctx = this.ctx;
    const interval = 60 / bpm;
    const t0 = ctx.currentTime + 0.8;
    const times = [];
    for (let k = 0; k < clicks; k++) {
      const t = t0 + k * interval;
      times.push(t);
      const osc = ctx.createOscillator();
      const g = ctx.createGain();
      osc.frequency.value = k % 4 === 0 ? 1500 : 1000;
      g.gain.setValueAtTime(0, t);
      g.gain.linearRampToValueAtTime(0.6, t + 0.002);
      g.gain.exponentialRampToValueAtTime(0.0001, t + 0.06);
      osc.connect(g);
      g.connect(this.master);
      osc.start(t);
      osc.stop(t + 0.08);
    }
    const frames = [];
    const prev = this.onPitch;
    const tap = (fr) => { frames.push(fr); if (prev) prev(fr); };
    this.onPitch = tap;
    const end = t0 + clicks * interval + 0.6;
    await new Promise((resolve) => {
      const tick = () => {
        onProgress(Math.min(1, (ctx.currentTime - t0 + 0.8) / (end - t0 + 0.8)));
        if (ctx.currentTime >= end) resolve(); else setTimeout(tick, 50);
      };
      tick();
    });
    if (this.onPitch === tap) this.onPitch = prev; // not over the listener of a screen opened meanwhile
    // Onsets: frames where level jumps well above the running floor.
    const dbs = frames.map((f) => f.db);
    const floor = dbs.slice().sort((a, b) => a - b)[Math.floor(dbs.length * 0.2)] ?? -70;
    const onsetTimes = [];
    let armed = true;
    for (let i = 1; i < frames.length; i++) {
      const rise = frames[i].db - floor;
      if (armed && rise > 18 && frames[i].db - frames[i - 1].db > 6) {
        onsetTimes.push(frames[i].t);
        armed = false;
      } else if (rise < 8) armed = true;
    }
    const diffs = [];
    for (const ct of times.slice(2)) {
      let best = null;
      for (const ot of onsetTimes) {
        const d = ot - ct;
        if (d > -0.15 && d < 0.6 && (best == null || Math.abs(d) < Math.abs(best))) best = d;
      }
      if (best != null) diffs.push(best);
    }
    if (diffs.length < Math.max(3, (clicks - 2) / 2)) {
      throw new Error('Could not hear the clicks clearly. Turn up the volume, hold your headphones near the mic (or clap along), and try again.');
    }
    diffs.sort((a, b) => a - b);
    const med = diffs[diffs.length >> 1];
    const spread = diffs[Math.floor(diffs.length * 0.8)] - diffs[Math.floor(diffs.length * 0.2)];
    return { latency: med, spread, hits: diffs.length, of: clicks - 2 };
  }
}

// A soft room echo for monitoring: decaying stereo noise after a short pre-delay.
function roomImpulse(ctx, seconds = 1.4, decay = 3) {
  const sr = ctx.sampleRate, pre = Math.round(sr * 0.018), len = Math.round(sr * seconds);
  const buf = ctx.createBuffer(2, len, sr);
  for (let ch = 0; ch < 2; ch++) {
    const d = buf.getChannelData(ch);
    for (let i = pre; i < len; i++) d[i] = (Math.random() * 2 - 1) * Math.pow(1 - (i - pre) / (len - pre), decay) * 0.5;
  }
  return buf;
}
