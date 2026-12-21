// Real-time monophonic pitch tracker (YIN) used inside the AudioWorklet (and in tests).
//
// Input is low-passed and decimated to ~16 kHz, analysed every 10 ms with a ~32 ms window.
// Frames report {t (seconds, window centre), f0 (Hz, 0 = unvoiced), conf (0-1), db (RMS dBFS)}.

// Live tracking settings, shared by the app and the tests: a reading every 5 ms (faster than any
// screen redraws), median of 3, and a steady new note is shown after 3 agreeing readings. A median of
// 3 still removes single-reading blips; the median of 5 lagged slides and vibrato by ~10 ms, which
// cost 1.3 points within 50 c (3.7 within 25 c) against the precise pass on real vocals.
// shiftMs: the median of 3 shows each change one reading (5 ms) late, so the engine places smoothed
// readings 5 ms earlier on the song timeline (the line you see drawn and the take that is scored). On
// the user's takes this lined the live line up with the precise pass (lag 0.5 -> 0.0 frames).
export const LIVE = { hopMs: 5, median: 3, fastAccept: 3, shiftMs: 5 };

export function liveSmoother() {
  return new MedianSmoother(LIVE.median, { framesPer10ms: 10 / LIVE.hopMs, fastAccept: LIVE.fastAccept });
}

export class PitchTracker {
  constructor(sampleRate, opts = {}) {
    this.inRate = sampleRate;
    this.decim = Math.max(1, Math.round(sampleRate / 16000));
    this.sr = sampleRate / this.decim;
    this.hopMs = opts.hopMs || LIVE.hopMs;  // a new pitch reading every hopMs milliseconds
    this.hop = Math.round(this.sr * this.hopMs / 1000);
    this.tauMin = Math.max(2, Math.floor(this.sr / (opts.fmax || 1300)));
    this.tauMax = Math.ceil(this.sr / (opts.fmin || 62));
    this.win = Math.round(this.sr * 0.032);
    this.need = this.win + this.tauMax + 2;
    this.ring = new Float32Array(this.need);
    this.frame = new Float32Array(this.need);
    this.d = new Float32Array(this.tauMax + 2);
    this.cmnd = new Float32Array(this.tauMax + 2);
    this.pos = 0;
    this.filled = 0;
    this.sinceHop = 0;
    this.decCount = 0;
    this.threshold = opts.threshold || 0.15;
    // With no dip under `threshold`, the deepest dip still counts if it is under 0.28, or under
    // `fallback` when the frame is well above the quietest level of the last few seconds (room noise
    // and music leaking from your headphones): breathy or soft singing (lots of air in the tone) has
    // shallower dips than a clear tone and was being dropped, while leaking music, which never rises
    // far above its own quiet parts, must not start to count as singing.
    this.fallback = opts.fallback ?? 0.42;
    this.relaxDb = opts.relaxDb ?? 12;
    this.floorLen = Math.round(6000 / this.hopMs);  // quietest reading of the last 6 s
    this.levels = new Float32Array(this.floorLen).fill(0);
    this.levelPos = 0;
    this.gateDb = opts.gateDb ?? -58;
    this.octaveCheck = opts.octaveCheck ?? true;  // guard against readings an octave too low
    this.octaveSlack = opts.octaveSlack ?? 0.1;
    // RBJ biquad low-pass at ~0.42 * output Nyquist... applied at the input rate (anti-aliasing).
    const fc = Math.min(5000, this.sr * 0.42);
    const w0 = 2 * Math.PI * fc / sampleRate;
    const alpha = Math.sin(w0) / (2 * Math.SQRT1_2);
    const cos = Math.cos(w0);
    const a0 = 1 + alpha;
    this.b0 = (1 - cos) / 2 / a0;
    this.b1 = (1 - cos) / a0;
    this.b2 = (1 - cos) / 2 / a0;
    this.a1 = -2 * cos / a0;
    this.a2 = (1 - alpha) / a0;
    this.x1 = this.x2 = this.y1 = this.y2 = 0;
    // Time from the newest sample to the centre of what a reading analyses, in seconds. The difference
    // function compares the newest `win` samples with the same span one period earlier, so a reading
    // covers win + period samples ending now; centred for a typical voice (220 Hz), within 2 ms for any
    // sung note. (Comparing the oldest samples instead, as before, showed every change 6-14 ms later.)
    this.centerOffset = (this.win + this.sr / 220) / 2 * this.decim / sampleRate;
    // Bleed gate (see _bleedLevel and _isBleed): what the app plays, fed in next to the mic, low-passed
    // like the sound that escapes closed-back cups and kept on the same 16 kHz clock as the mic.
    this.ra = 1 - Math.exp(-2 * Math.PI * 1000 / sampleRate);
    this.r1 = this.r2 = 0;
    this.refLen = Math.ceil(this.sr * 0.27) + this.need + 4;  // up to 250 ms of latency
    this.refBuf = new Float32Array(this.refLen);
    this.refCum = new Float64Array(this.refLen);  // running sum of squares, for window energies
    this.refN = 0;
    this.refTol = Math.round(this.sr * 0.02);  // the latency is known to about 20 ms
    this.setLatency(opts.refLatency ?? 0.04);
    this.bleedMargin = 10 ** ((opts.bleedMarginDb ?? 4) / 10);
    this.pitchMargin = 10 ** ((opts.bleedPitchDb ?? 10) / 10);
    this.leak = 0;  // mic power / played power when only the leak reaches the mic (0 = unknown)
    this.blockLen = Math.round(2000 / this.hopMs);
    this.blockMin = Infinity;
    this.blockFrames = 0;
    this.blocks = new Float64Array(20).fill(Infinity);  // minima of 2 s blocks, last 40 s
    this.blockPos = 0;
  }

  // Seconds from a sample being played to its leak reaching the mic (output + input latency).
  setLatency(s) {
    this.refLag = Math.max(0, Math.min(Math.round((s || 0) * this.sr), this.refLen - this.need - this.refTol - 2));
  }

  // Feed `n` samples starting at context time `t0`. Calls onFrame(frame) every hopMs.
  // `ref` (optional): the n samples the app played at the same context times (everything it plays,
  // the guide vocal included), for the bleed gate.
  push(samples, n, t0, onFrame, ref) {
    const dec = this.decim, ra = this.ra;
    for (let i = 0; i < n; i++) {
      const x = samples[i];
      const y = this.b0 * x + this.b1 * this.x1 + this.b2 * this.x2 - this.a1 * this.y1 - this.a2 * this.y2;
      this.x2 = this.x1; this.x1 = x;
      this.y2 = this.y1; this.y1 = y;
      if (ref) { this.r1 += ra * (ref[i] - this.r1); this.r2 += ra * (this.r1 - this.r2); }
      if (++this.decCount < dec) continue;
      this.decCount = 0;
      const k = this.refN % this.refLen, rv = ref ? this.r2 : 0;
      this.refBuf[k] = rv;
      this.refCum[k] = (this.refN ? this.refCum[(k || this.refLen) - 1] : 0) + rv * rv;
      this.refN++;
      this.ring[this.pos] = y;
      this.pos = this.pos + 1 === this.need ? 0 : this.pos + 1;
      if (this.filled < this.need) this.filled++;
      if (++this.sinceHop >= this.hop && this.filled >= this.need) {
        this.sinceHop = 0;
        const fr = this.analyze();
        fr.t = t0 + (i + 1) / this.inRate - this.centerOffset;
        onFrame(fr);
      }
    }
  }

  analyze() {
    const N = this.need, W = this.win, f = this.frame, ring = this.ring;
    let p = this.pos;
    let mean = 0;
    for (let k = 0; k < N; k++) {
      const v = ring[p];
      f[k] = v;
      mean += v;
      p = p + 1 === N ? 0 : p + 1;
    }
    mean /= N;
    let energy = 0;
    for (let k = 0; k < N; k++) {
      f[k] -= mean;
      energy += f[k] * f[k];
    }
    const db = 10 * Math.log10(energy / N + 1e-12);
    this.levels[this.levelPos] = db;
    this.levelPos = this.levelPos + 1 === this.floorLen ? 0 : this.levelPos + 1;
    const bleed = this._bleedLevel(energy / N);
    if (db < this.gateDb) return { type: 'pitch', f0: 0, conf: 0, db };
    const tauMax = this.tauMax, d = this.d, c = this.cmnd, B = N - W;
    for (let tau = 1; tau <= tauMax; tau++) {
      let s = 0;
      for (let j = B; j < N; j++) {
        const x = f[j] - f[j - tau];
        s += x * x;
      }
      d[tau] = s;
    }
    c[0] = 1;
    let run = 0;
    for (let tau = 1; tau <= tauMax; tau++) {
      run += d[tau];
      c[tau] = run > 0 ? d[tau] * tau / run : 1;
    }
    let tau = -1;
    for (let t = this.tauMin; t < tauMax; t++) {
      if (c[t] < this.threshold) {
        while (t + 1 < tauMax && c[t + 1] < c[t]) t++;
        tau = t;
        break;
      }
    }
    if (tau < 0) {
      let mi = this.tauMin;
      for (let t = this.tauMin + 1; t < tauMax; t++) if (c[t] < c[mi]) mi = t;
      if (c[mi] < 0.28 || (c[mi] < this.fallback && db >= this._floor() + this.relaxDb)) tau = mi;
      else return { type: 'pitch', f0: 0, conf: 0, db };
    }
    if (this.octaveCheck) {
      for (let prev = -1; prev !== tau;) {
        prev = tau;
        tau = this._shortestPeriod(tau);
      }
      tau = this._longerPeriod(tau);
    }
    // Sub-sample period from the raw difference d(tau), as the YIN paper does: the normalised curve
    // is tilted by its running mean, which biases the parabola's minimum.
    let better = tau;
    if (tau > 1 && tau < tauMax) {
      const a = d[tau - 1], b = d[tau], cc = d[tau + 1];
      const den = a - 2 * b + cc;
      if (den > 0) better = tau + 0.5 * (a - cc) / den;
    }
    if (bleed > 0 && this._isBleed(energy / N, bleed, tau)) return { type: 'pitch', f0: 0, conf: 0, db, bleed: true };
    return { type: 'pitch', f0: this.sr / better, conf: Math.max(0, 1 - c[tau]), db };
  }

  // Mean power of what was played over the window whose leak lands in this frame, `lag` samples back.
  _refPower(lag) {
    const L = this.refLen, end = this.refN - 1 - lag, start = end - this.need;
    if (end < 0) return 0;
    const a = this.refCum[end % L], b = start >= 0 ? this.refCum[start % L] : 0;
    return Math.max(0, a - b) / this.need;
  }

  // Expected power of the music leaking into the mic in this frame (0 = nothing known). Closed-back
  // headphones still leak, and the leak is pitched music the tracker happily reads as singing. The app
  // knows what it plays, so the leak is (what was played one latency ago) x (a leak factor). The factor
  // is learned on the fly as the lowest mic/played power ratio over the last 40 s of music: when you're silent the
  // mic hears only the leak (plus room noise), and singing can only raise the ratio, so no one
  // sings 40 s without a breath. Learned against the quietest of the nearby lags so a misjudged latency
  // at a sudden entry can't drag it down; expected against the loudest, since the timing is uncertain.
  _bleedLevel(P) {
    let mx = 0, mn = Infinity;
    const step = Math.max(1, this.refTol >> 2);
    for (let s = this.refLag - this.refTol; s <= this.refLag + this.refTol; s += step) {
      const e = this._refPower(Math.max(0, s));
      if (e > mx) mx = e;
      if (e < mn) mn = e;
    }
    if (mn > 1e-10 && P / mn < this.blockMin) this.blockMin = P / mn;
    if (++this.blockFrames >= this.blockLen) {
      // Blocks with nothing playing teach nothing: skip them, so what was learned survives a pause.
      if (this.blockMin < Infinity) {
        this.blocks[this.blockPos] = this.blockMin;
        this.blockPos = (this.blockPos + 1) % this.blocks.length;
      }
      this.blockMin = Infinity;
      this.blockFrames = 0;
      let m = Infinity;
      for (const v of this.blocks) if (v < m) m = v;
      this.leak = m < Infinity ? m : 0;
    }
    return this.leak * mx;
  }

  // A reading is the leak, not you, when the mic is not clearly louder than the expected leak, or when
  // it is only moderately louder and the music itself is strongly periodic at this very period (the
  // leak is a filtered copy of the music, so it keeps the music's pitch; the guide vocal included).
  // A leak no louder than the room's quietest moments can't be what the tracker locked onto, and
  // the guide vocal follows your own pitch, so the pitch test is skipped there to keep soft singing.
  _isBleed(P, bleed, tau) {
    if (P < this.bleedMargin * bleed) return true;
    if (P >= this.pitchMargin * bleed || bleed <= 10 ** (this._floor() / 10)) return false;
    let best = 0;
    for (const s of [this.refLag - this.refTol, this.refLag, this.refLag + this.refTol]) best = Math.max(best, this._refPeriodicity(tau, Math.max(0, s)));
    return best >= 0.7;
  }

  // Normalised autocorrelation (1 = perfectly periodic) of what was played, at period `tau`.
  _refPeriodicity(tau, lag) {
    const L = this.refLen, buf = this.refBuf, W = this.win;
    const start = this.refN - lag - W - tau;  // the span the mic reading analysed, one latency back
    if (start < 0) return 0;
    let xy = 0, xx = 0, yy = 0;
    for (let j = 0, a = start % L, b = (start + tau) % L; j < W; j++) {
      const u = buf[a], v = buf[b];
      xy += u * v; xx += u * u; yy += v * v;
      if (++a === L) a = 0;
      if (++b === L) b = 0;
    }
    return xx + yy > 1e-12 ? (2 * xy) / (xx + yy) : 0;
  }

  _floor() {
    let m = 0;
    for (let k = 0; k < this.floorLen; k++) if (this.levels[k] < m) m = this.levels[k];
    return m;
  }

  // The normalised difference dips at every multiple of the voice's period, and in breathy or
  // quiet singing the dip at 2× (or 3×) the period can be the deeper one, which reads an octave (or
  // more) too low. If there's a dip at half (or a third) of the chosen lag that is nearly as deep,
  // that shorter lag is the voice's period.
  _shortestPeriod(tau) {
    const c = this.cmnd;
    let best = tau;
    for (const k of [2, 3]) {
      const tc = tau / k;
      if (tc < this.tauMin + 1) continue;
      const lo = Math.max(this.tauMin + 1, Math.floor(tc * 0.96)), hi = Math.min(this.tauMax - 1, Math.ceil(tc * 1.04));
      let m = lo;
      for (let t = lo + 1; t <= hi; t++) if (c[t] < c[m]) m = t;
      if (m < best && c[m] <= c[tau] + this.octaveSlack && c[m] < this.fallback + 0.03 && c[m] <= c[m - 1] && c[m] <= c[m + 1]) best = m;
    }
    return best;
  }

  // The opposite slip: with a weak fundamental (the 2nd or 3rd harmonic louder than the 1st) the
  // dip at a half (or a third) of the voice's period can cross the threshold first, which reads an
  // octave (or an octave and a fifth) too high. When the dip at twice (three times) the chosen lag
  // is clearly deeper (half the depth and 0.06 lower), that longer lag is the voice's period.
  // Clear tones have all these dips near zero, so they never move.
  _longerPeriod(tau) {
    const c = this.cmnd;
    let best = tau;
    for (const k of [2, 3]) {
      const lo = Math.floor(k * tau * 0.97), hi = Math.min(this.tauMax - 1, Math.ceil(k * tau * 1.03));
      if (lo + 1 >= this.tauMax) break;
      let m = lo;
      for (let t = lo + 1; t <= hi; t++) if (c[t] < c[m]) m = t;
      if (c[m] < 0.5 * c[tau] && c[tau] - c[m] > 0.06 && c[m] < c[best] && c[m] <= c[m - 1] && c[m] <= c[m + 1]) best = m;
    }
    return best;
  }
}

// Streaming clean-up of MIDI values (NaN = unvoiced), one call per 10 ms frame:
//  * with your vocal range set (setRange), readings far below your lowest note are lifted an
//    octave: that is the tracker reading below your voice, not you;
//  * octave continuity: inside one sung note a sudden jump of ~12, ~19 or ~24 semitones is almost
//    always the tracker slipping onto a harmonic (or below the voice), so it is folded back. With
//    the melody note as a hint (practice), the side nearer the melody wins; without one, an
//    octave change that lasts 150 ms is believed (often the notes before were the mistake);
//  * median-of-5 removes single-frame blips;
//  * a new note that holds steady for a few readings is taken at once (no median lag).
// `framesPer10ms` keeps the timing rules the same when readings come faster than every 10 ms.
export class MedianSmoother {
  constructor(size = 5, { framesPer10ms = 1, fastAccept = 0, trust = 0.95 } = {}) {
    this.size = size;
    this.f = Math.max(1, Math.round(framesPer10ms));
    this.fastAccept = fastAccept;  // readings that must agree before a new note is taken at once
    // A reading this confident is the voice, never a slip: it is not folded, and it ends a fold. On
    // the user's takes such readings were an octave off 26 times in 320,000, while folding them (to the
    // melody's octave, or the octave learned for the song) put 590 right readings an octave off, in
    // whole notes: an octave leap you really sing, or a phrase sung in another octave than the last.
    this.trust = trust;
    this.reset();
  }

  // Your vocal range ({low, high} MIDI, or null). A reading more than 4 semitones below your lowest
  // note is the tracker reading an octave (or two) too low, so it is lifted back into your range.
  setRange(range) {
    const ok = range && Number.isFinite(range.low) && Number.isFinite(range.high) && range.high > range.low;
    this.floor = ok ? range.low - 4 : NaN;
    this.ceil = ok ? range.high + 7 : NaN;
  }

  // raw: MIDI pitch (NaN = unvoiced); conf: the tracker's confidence for this reading (optional);
  // hint: the melody note you are meant to be singing now (MIDI, optional).
  push(raw, conf = NaN, hint = NaN) {
    if (raw === raw && this.floor === this.floor) {
      while (raw < this.floor && raw + 12 <= this.ceil) raw += 12;
    }
    // Move the hint into the octave you have been singing the melody in, so singing a song an
    // octave down (or up) gets the same help instead of being pulled to the original octave.
    const melody = hint;
    if (hint === hint) hint += 12 * this.octave;
    if (raw === raw && conf === conf) {
      // A reading caught between two notes (the window holds both) is less confident than the
      // notes around it and often lands an octave off: skip it rather than let it mislead.
      const jumpy = this.prevRaw === this.prevRaw && Math.abs(raw - this.prevRaw) >= 1.5;
      if (jumpy && this.confAvg === this.confAvg && conf < this.confAvg - 0.12 && this.unsure < 6 * this.f) {
        this.unsure++;
        return this._median(NaN);
      }
      this.confAvg = this.confAvg === this.confAvg ? this.confAvg + (0.2 / this.f) * (conf - this.confAvg) : conf;
    }
    this.unsure = 0;
    const sure = conf === conf && conf >= this.trust;
    if (raw !== raw) {
      this.gap++;
      if (this.gap > 4 * this.f) { this.prevRaw = NaN; this.fold = 0; this.foldFrames = 0; this.hist = []; this.agree = 0; }
      return this._median(NaN);
    }
    if (this.prevRaw === this.prevRaw) {
      const jump = raw - this.prevRaw;
      const aj = Math.abs(jump);
      if (aj > 14 && this.wild < 2 * this.f) {
        this.wild++; // a wild single frame (e.g. 3rd harmonic): ignore it
        return this._median(NaN);
      }
      // A jump of an octave, an octave and a fifth, or two octaves inside a note is the tracker
      // slipping onto a harmonic (or below the voice), not you.
      const slip = sure ? 0 : aj >= 10.5 && aj <= 13.5 ? 12 : aj >= 18 && aj <= 20 ? 19 : aj >= 22.5 && aj <= 25.5 ? 24 : 0;
      if (slip) {
        // Fold it back unless this frame is the plausible one (then the previous frame was the
        // outlier).
        const ref = this._ref();
        const cand = this.fold - slip * Math.sign(jump);
        const dKeep = Math.abs(raw + this.fold - ref);
        const hKeep = Math.abs(raw + this.fold - hint), hFold = Math.abs(raw + cand - hint);
        let keep;
        if (hint === hint && Math.abs(hKeep - hFold) >= 6) {
          keep = hKeep < hFold;  // the melody settles which octave this is
        } else {
          keep = ref === ref && dKeep <= 8.5 && dKeep <= Math.abs(raw + cand - ref);
          // Between notes (the previous reading was itself new, not a held note), a plausible
          // jump is the next note, not an octave slip.
          if (!keep && ref === ref && dKeep <= 8.5 && this.stable < 2 * this.f) keep = true;
        }
        if (!keep) { this.fold = cand; this.foldFrames = 0; }
      } else if (aj >= 1.5 && this.fold !== 0) {
        // A real note change while folding: keep the fold only if the raw pitch is implausible.
        const ref = this._ref();
        if (ref === ref && Math.abs(raw - ref) <= 8.5) this.fold = 0;
      }
    }
    this.wild = 0;
    if (this.fold !== 0 && (sure || ++this.foldFrames > this._foldLimit(raw, hint))) {
      // A slip that lasts isn't a slip: the readings on the far side are the voice (often the
      // notes before were the mistake). Move the history over so the line follows at once.
      const f = this.fold;
      this.hist = this.hist.map((h) => h - f);
      this.buf = this.buf.map((b) => (b === b ? b - f : b));
      if (this.shown === this.shown) this.shown -= f;
      if (this.lastV === this.lastV) this.lastV -= f;
      this.fold = 0;
      this.foldFrames = 0;
    }
    this.stable = this.prevRaw === this.prevRaw && Math.abs(raw - this.prevRaw) <= 0.5 ? this.stable + 1 : 0;
    this.prevRaw = raw;
    this.gap = 0;
    const v = raw + this.fold;
    if (melody === melody) this._learnOctave(v - melody);
    this.hist.push(v);
    if (this.hist.length > 5 * this.f) this.hist.shift();
    if (this.fastAccept) {
      // Same pitch (within 0.4 semitones) for `fastAccept` readings in a row, but far from what we
      // are showing: it's a real new note, so show it now instead of waiting for the median.
      this.agree = this.lastV === this.lastV && Math.abs(v - this.lastV) <= 0.4 ? this.agree + 1 : 1;
      this.lastV = v;
      if (this.agree >= this.fastAccept && this.shown === this.shown && Math.abs(v - this.shown) >= 0.8) {
        this.buf = this.buf.slice(-(this.fastAccept - 1)).map(() => v);
      }
    }
    const out = this._median(v);
    this.shown = out;
    return out;
  }

  // How many readings a fold may last before the far side is believed. With a melody hint: the
  // side nearer the melody is believed after 30 ms, the other only after 1.5 s. Without one: an
  // octave change after 150 ms, a harmonic jump (19, 24 semitones) after 300 ms.
  _foldLimit(raw, hint) {
    if (hint === hint) {
      const foldedNearer = Math.abs(raw + this.fold - hint) <= Math.abs(raw - hint);
      return (foldedNearer ? 150 : 3) * this.f;
    }
    return (Math.abs(this.fold) > 13.5 ? 30 : 15) * this.f;
  }

  // Which octave (relative to the melody) you've sung in over the last few seconds: readings on
  // the melody in some octave vote, older votes fade (about 3 s).
  _learnOctave(d) {
    const o = Math.round(d / 12);
    if (o < -2 || o > 2 || Math.abs(d - 12 * o) > 2) return;
    const keep = 1 - 1 / (300 * this.f);
    for (let k = 0; k < 5; k++) this.votes[k] *= keep;
    this.votes[o + 2] += 1;
    const best = this.votes.indexOf(Math.max(...this.votes)) - 2;
    // About 0.3 s of singing in another octave (and clearly more than in this one) to switch.
    if (best !== this.octave && this.votes[best + 2] > 1.25 * this.votes[this.octave + 2] + 30 * this.f) this.octave = best;
  }

  _ref() {
    if (!this.hist.length) return NaN;
    const s = [...this.hist].sort((a, b) => a - b);
    return s[s.length >> 1];
  }

  _median(v) {
    this.buf.push(v);
    if (this.buf.length > this.size) this.buf.shift();
    if (v !== v) return NaN;
    const voiced = this.buf.filter((x) => x === x);
    if (voiced.length < 3) return v;
    voiced.sort((a, b) => a - b);
    return voiced[voiced.length >> 1];
  }

  reset() {
    if (this.floor === undefined) this.setRange(null);
    this.votes = [0, 0, 0, 0, 0];  // see _learnOctave
    this.octave = 0;
    this.buf = [];
    this.hist = [];
    this.agree = 0;
    this.lastV = NaN;
    this.shown = NaN;
    this.confAvg = NaN;
    this.unsure = 0;
    this.stable = 0;
    this.prevRaw = NaN;
    this.gap = 99;
    this.fold = 0;
    this.foldFrames = 0;
    this.wild = 0;
  }
}


