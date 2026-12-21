// Charts for the results screen.

import { ERR_COLORS, noteName, fmtTime, centsLabel } from '../music.js';
import { driftColor, heldLines, traceForTake } from './trace.js';

function setupCanvas(canvas) {
  const r = canvas.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(r.width * dpr);
  canvas.height = Math.round(r.height * dpr);
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { ctx, w: r.width, h: r.height };
}

// Full-take pitch chart: original notes vs your pitch, zoom with wheel/pinch, drag to pan.
export class PitchChart {
  constructor(canvas, song, take, result, { onPick, flexible = true } = {}) {
    this.canvas = canvas;
    this.song = song;
    this.take = take;
    this.result = result;
    this.onPick = onPick;
    this.flexible = flexible;
    const [a, b] = result.range;
    this.view = [a, Math.min(b, a + Math.max(12, Math.min(40, b - a)))];
    this.full = [a, b];
    this.hover = null;
    this.playhead = null;
    canvas.addEventListener('wheel', (e) => this._wheel(e), { passive: false });
    canvas.addEventListener('pointerdown', (e) => this._down(e));
    canvas.addEventListener('pointermove', (e) => this._move(e));
    canvas.addEventListener('pointerup', (e) => this._up(e));
    canvas.addEventListener('pointerleave', () => { this.hover = null; this.draw(); });
    this._ro = new ResizeObserver(() => this.draw());
    this._ro.observe(canvas);
  }

  destroy() { this._ro.disconnect(); }

  _wheel(e) {
    e.preventDefault();
    const [a, b] = this.view;
    const r = this.canvas.getBoundingClientRect();
    const f = (e.clientX - r.left) / r.width;
    const tm = a + f * (b - a);
    if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
      const d = (e.deltaX / r.width) * (b - a);
      this._setView(a + d, b + d);
    } else {
      const z = Math.exp(e.deltaY * 0.002);
      const len = Math.max(3, Math.min(this.full[1] - this.full[0], (b - a) * z));
      this._setView(tm - f * len, tm + (1 - f) * len);
    }
  }

  _setView(a, b) {
    const len = b - a;
    if (a < this.full[0]) { a = this.full[0]; b = a + len; }
    if (b > this.full[1]) { b = this.full[1]; a = Math.max(this.full[0], b - len); }
    this.view = [a, b];
    this.draw();
  }

  _down(e) {
    this.canvas.setPointerCapture(e.pointerId);
    this.drag = { x: e.clientX, view: [...this.view], moved: false };
  }

  _move(e) {
    const r = this.canvas.getBoundingClientRect();
    if (this.drag) {
      const dx = e.clientX - this.drag.x;
      if (Math.abs(dx) > 3) this.drag.moved = true;
      const [a, b] = this.drag.view;
      const d = -dx / r.width * (b - a);
      this._setView(a + d, b + d);
      return;
    }
    const [a, b] = this.view;
    this.hover = { t: a + (e.clientX - r.left) / r.width * (b - a), x: e.clientX - r.left, y: e.clientY - r.top };
    this.draw();
  }

  _up(e) {
    const d = this.drag;
    this.drag = null;
    if (d && !d.moved && this.onPick) {
      const r = this.canvas.getBoundingClientRect();
      const [a, b] = this.view;
      this.onPick(a + (e.clientX - r.left) / r.width * (b - a));
    }
  }

  // Held-note drift lines (heldLines), once the take's held-note fit is known.
  setHeld(held, lag = 0) {
    if (!this.trace) this.trace = traceForTake(this.song, this.take, { flexible: this.flexible, lag });
    this.held = held?.notes?.length ? heldLines(this.song, this.trace, held, { lag, midi: this.take.midi }) : null;
    this.draw();
  }

  draw() {
    const { ctx, w, h } = setupCanvas(this.canvas);
    const { song, take, result } = this;
    const [a, b] = this.view;
    const x = (t) => (t - a) / (b - a) * w;
    const lo = song.range.lo - 3, hi = song.range.hi + 3;
    const y = (m) => h - 18 - (m - lo) / (hi - lo) * (h - 30);
    ctx.clearRect(0, 0, w, h);
    // grid rows (C notes)
    ctx.font = '10px -apple-system, system-ui, sans-serif';
    for (let m = Math.ceil(lo); m <= hi; m++) {
      if (((m % 12) + 12) % 12 !== 0 && ((m % 12) + 12) % 12 !== 7) continue;
      ctx.fillStyle = 'rgba(255,255,255,0.05)';
      ctx.fillRect(0, y(m), w, 1);
      ctx.fillStyle = 'rgba(154,163,181,0.7)';
      ctx.fillText(noteName(m), 4, y(m) - 3);
    }
    // lyric lines
    for (const lr of result.lines) {
      if ((lr.end ?? lr.t + 3) < a || lr.t > b) continue;
      const lx0 = x(lr.t), lx1 = x(lr.end ?? lr.t + 3);
      ctx.fillStyle = 'rgba(255,255,255,0.03)';
      ctx.fillRect(lx0, 0, lx1 - lx0, h);
      // Label, truncated to the line's width so neighbours never overlap.
      let text = lr.text || lr.label || '';
      const room = lx1 - lx0 - 8;
      if (room > 18) {
        while (text.length > 1 && ctx.measureText(text).width > room) text = text.slice(0, -2);
        if (text !== (lr.text || lr.label || '')) text = text.replace(/\s*\S?$/, '') + '…';
        ctx.fillStyle = 'rgba(154,163,181,0.75)';
        ctx.fillText(text, lx0 + 4, h - 5);
      }
    }
    // notes
    const hop = song.hop;
    for (const nt of song.notes) {
      if (nt.e < a || nt.s > b) continue;
      ctx.fillStyle = 'rgba(255,255,255,0.13)';
      ctx.fillRect(x(nt.s), y(nt.n) - 4, Math.max(1.5, x(nt.e) - x(nt.s)), 8);
    }
    // reference curve
    ctx.strokeStyle = 'rgba(200,205,255,0.35)';
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    let pen = false;
    for (let i = Math.max(0, Math.floor(a / hop)); i < Math.min(song.n, b / hop); i++) {
      const m = song.refMidi[i];
      if (m !== m) { pen = false; continue; }
      if (!pen) { ctx.moveTo(x(i * hop), y(m)); pen = true; } else ctx.lineTo(x(i * hop), y(m));
    }
    ctx.stroke();
    // your pitch, aligned by the detected lag, shown the way the lanes show it: smoothed, kept in
    // one octave through a phrase, steady colours (viz/trace.js)
    ctx.lineWidth = 2.2;
    ctx.lineCap = 'round';
    let prev = null;
    const lag = result.lag || 0;
    if (!this.trace) this.trace = traceForTake(song, take, { flexible: this.flexible, lag });
    const { pos, cls } = this.trace;
    for (let i = Math.max(0, Math.floor(a / hop)); i < Math.min(song.n, b / hop); i++) {
      const dm = pos[i];
      if (dm !== dm) { prev = null; continue; }
      const px = x(i * hop), py = y(dm);
      if (prev && Math.abs(prev[1] - py) < 30) {
        ctx.strokeStyle = cls[i] >= 0 ? ERR_COLORS[cls[i]] : 'rgba(233,236,242,0.6)';
        ctx.beginPath();
        ctx.moveTo(prev[0], prev[1]);
        ctx.lineTo(px, py);
        ctx.stroke();
      }
      prev = [px, py];
    }
    // The thin fitted drift line through each held note (the slope the engine measured; see heldLines)
    if (this.held?.length) {
      ctx.lineCap = 'butt';
      for (const l of this.held) {
        if (l.t1 < a || l.t0 > b) continue;
        ctx.beginPath();
        ctx.moveTo(x(l.t0), y(l.y0));
        ctx.lineTo(x(l.t1), y(l.y1));
        ctx.lineWidth = 3.6;  // a dark edge so the thin line reads over your coloured one
        ctx.strokeStyle = 'rgba(10,12,18,0.75)';
        ctx.stroke();
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = driftColor(l.b);
        ctx.stroke();
      }
    }
    if (this.playhead != null && this.playhead >= a && this.playhead <= b) {
      ctx.fillStyle = '#fff';
      ctx.fillRect(x(this.playhead) - 1, 0, 2, h);
    }
    // hover tooltip
    if (this.hover && !this.drag) {
      const t = this.hover.t;
      const i = Math.round(t / hop);
      ctx.fillStyle = 'rgba(255,255,255,0.35)';
      ctx.fillRect(this.hover.x, 0, 1, h);
      const tg = song.target[i];
      const e = result.errs[i];
      const lines = [fmtTime(t)];
      if (tg === tg) lines.push(`Note ${noteName(tg - song.tune)}`);
      if (e === e) lines.push(`You: ${centsLabel(e)}`);
      else if (tg === tg) lines.push('You: not singing');
      const tw = 110, th = 16 * lines.length + 10;
      let tx = this.hover.x + 10;
      if (tx + tw > w) tx = this.hover.x - tw - 10;
      ctx.fillStyle = 'rgba(18,21,28,0.95)';
      ctx.strokeStyle = 'rgba(255,255,255,0.12)';
      ctx.beginPath();
      ctx.roundRect ? ctx.roundRect(tx, 8, tw, th, 8) : ctx.rect(tx, 8, tw, th);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = '#e9ecf2';
      ctx.font = '12px -apple-system, system-ui, sans-serif';
      lines.forEach((ln, k) => ctx.fillText(ln, tx + 10, 26 + k * 16));
    }
    // view position indicator
    const F = this.full;
    ctx.fillStyle = 'rgba(255,255,255,0.08)';
    ctx.fillRect(0, 0, w, 3);
    ctx.fillStyle = 'rgba(124,108,255,0.8)';
    ctx.fillRect((a - F[0]) / (F[1] - F[0]) * w, 0, Math.max(6, (b - a) / (F[1] - F[0]) * w), 3);
  }
}

// Accuracy by note: bars of average sharp/flat deviation, coloured by in-tune %.
export function drawNoteBias(canvas, byNote) {
  const { ctx, w, h } = setupCanvas(canvas);
  ctx.clearRect(0, 0, w, h);
  if (!byNote.length) return;
  const n = byNote.length;
  const bw = Math.min(42, (w - 40) / n);
  const x0 = (w - bw * n) / 2;
  const mid = (h - 22) / 2 + 4;
  const scale = (h - 40) / 2 / 60; // ±60 cents fills the chart
  ctx.fillStyle = 'rgba(255,255,255,0.12)';
  ctx.fillRect(16, mid, w - 32, 1);
  ctx.font = '10px -apple-system, system-ui, sans-serif';
  ctx.fillStyle = 'rgba(154,163,181,0.7)';
  ctx.textAlign = 'left';
  ctx.fillText('sharp', 2, 12);
  ctx.fillText('flat', 2, h - 26);
  byNote.forEach((r, k) => {
    const bias = Math.max(-60, Math.min(60, r.bias));
    const bh = Math.max(2, Math.abs(bias) * scale);
    const color = r.inTune >= 80 ? '#34d399' : r.inTune >= 60 ? '#a3e635' : r.inTune >= 40 ? '#fbbf24' : '#f87171';
    ctx.fillStyle = color;
    const bx = x0 + k * bw + bw * 0.18;
    ctx.fillRect(bx, bias >= 0 ? mid - bh : mid, bw * 0.64, bh);
    ctx.fillStyle = 'rgba(233,236,242,0.85)';
    ctx.textAlign = 'center';
    ctx.fillText(r.name, x0 + k * bw + bw / 2, h - 6);
  });
}

export function sparkline(canvas, values, { color = '#7c6cff', min = null, max = null } = {}) {
  const { ctx, w, h } = setupCanvas(canvas);
  ctx.clearRect(0, 0, w, h);
  if (values.length < 1) return;
  // Zoom to the scores' range (at least 20 points tall) so small improvements are visible.
  if (min == null || max == null) {
    const lo = Math.min(...values), hi = Math.max(...values);
    const mid = (lo + hi) / 2, half = Math.max(10, (hi - lo) / 2 + 4);
    min = Math.max(0, mid - half);
    max = Math.min(100, min + 2 * half);
    min = Math.max(0, max - 2 * half);
  }
  const x = (i) => values.length === 1 ? w / 2 : 4 + i / (values.length - 1) * (w - 8);
  const y = (v) => h - 4 - (v - min) / (max - min) * (h - 8);
  if (values.length > 1) {
    const grad = ctx.createLinearGradient(0, 0, 0, h);
    grad.addColorStop(0, 'rgba(124,108,255,0.35)');
    grad.addColorStop(1, 'rgba(124,108,255,0)');
    ctx.beginPath();
    ctx.moveTo(x(0), h);
    values.forEach((v, i) => ctx.lineTo(x(i), y(v)));
    ctx.lineTo(x(values.length - 1), h);
    ctx.fillStyle = grad;
    ctx.fill();
    ctx.beginPath();
    values.forEach((v, i) => (i ? ctx.lineTo(x(i), y(v)) : ctx.moveTo(x(i), y(v))));
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.stroke();
  }
  values.forEach((v, i) => {
    ctx.beginPath();
    ctx.arc(x(i), y(v), i === values.length - 1 ? 3.5 : 2, 0, Math.PI * 2);
    ctx.fillStyle = i === values.length - 1 ? '#fff' : color;
    ctx.fill();
  });
}

export function scoreRing(value, size = 132, stroke = 11) {
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  const v = value == null ? 0 : Math.max(0, Math.min(100, value));
  const color = v >= 85 ? 'var(--great)' : v >= 70 ? 'var(--good)' : v >= 55 ? 'var(--ok)' : 'var(--bad)';
  const div = document.createElement('div');
  div.className = 'ring';
  div.style.width = `${size}px`;
  div.style.height = `${size}px`;
  div.innerHTML = `<svg width="${size}" height="${size}" viewBox="0 0 ${size} ${size}">
    <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="rgba(255,255,255,0.08)" stroke-width="${stroke}"/>
    <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="${color}" stroke-width="${stroke}"
      stroke-linecap="round" stroke-dasharray="${c}" stroke-dashoffset="${c * (1 - v / 100)}"
      transform="rotate(-90 ${size / 2} ${size / 2})" style="transition: stroke-dashoffset 1s ease"/>
  </svg><div class="ring-val" style="color:${color}">${value == null ? '–' : Math.round(value)}</div>`;
  return div;
}
