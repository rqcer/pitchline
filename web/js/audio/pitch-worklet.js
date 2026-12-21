// AudioWorklet: real-time pitch tracking + take recording, off the main thread.
import { PitchTracker } from './yin.js';

class PitchProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this.tracker = new PitchTracker(sampleRate, (options && options.processorOptions) || {});
    this.recording = false;
    this.recChunk = new Float32Array(Math.round(sampleRate * 0.1));
    this.recFill = 0;
    this.recStart = 0;
    this.mix = null;
    this.port.onmessage = (e) => {
      const m = e.data || {};
      if (m.type === 'record') {
        this.flush();
        this.recording = !!m.on;
      } else if (m.type === 'gate') {
        this.tracker.gateDb = m.db;
      } else if (m.type === 'latency') {
        this.tracker.setLatency(m.s);
      }
    };
    this.post = (fr) => this.port.postMessage(fr);
  }

  flush() {
    if (this.recFill > 0) {
      const data = this.recChunk.slice(0, this.recFill);
      this.port.postMessage({ type: 'rec', t: this.recStart, data }, [data.buffer]);
      this.recFill = 0;
    }
  }

  playedMono(inp, n) {
    if (!inp || inp.length === 0 || !inp[0] || inp[0].length !== n) return undefined;
    if (inp.length === 1 || !inp[1]) return inp[0];
    if (!this.refMix || this.refMix.length !== n) this.refMix = new Float32Array(n);
    for (let i = 0; i < n; i++) this.refMix[i] = 0.5 * (inp[0][i] + inp[1][i]);
    return this.refMix;
  }

  process(inputs, outputs) {
    const input = inputs[0];
    if (!input || input.length === 0 || !input[0]) return true;
    const n = input[0].length;
    let mono = input[0];
    if (input.length > 1 && input[1]) {
      if (!this.mix || this.mix.length !== n) this.mix = new Float32Array(n);
      for (let i = 0; i < n; i++) this.mix[i] = 0.5 * (input[0][i] + input[1][i]);
      mono = this.mix;
    }
    const t0 = currentTime;
    // Input 1 is everything the app plays (engine.js), for the tracker's headphone-bleed gate.
    this.tracker.push(mono, n, t0, this.post, this.playedMono(inputs[1], n));
    if (this.recording) {
      for (let i = 0; i < n; i++) {
        if (this.recFill === 0) this.recStart = t0 + i / sampleRate;
        this.recChunk[this.recFill++] = mono[i];
        if (this.recFill === this.recChunk.length) this.flush();
      }
    }
    // Output silence (the node is connected to a muted gain so it keeps running).
    const out = outputs[0];
    if (out) for (const ch of out) ch.fill(0);
    return true;
  }
}

registerProcessor('pitch-processor', PitchProcessor);
