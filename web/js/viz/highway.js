// The "pitch lanes": a scrolling piano-roll with the original melody (note bars + the singer's
// actual pitch curve) and your live pitch line, coloured by how close you are.

import { ERR_COLORS, errClass, foldSemis, noteName } from '../music.js';

const PAST_S = 2.2;
const FUTURE_S = 5.3;
// Blind mode (feedback.js) leaves the note bars as a ghost: enough to see where the phrases sit, too
// faint to read a pitch from. Set to 0 to hide the lanes completely.
const BLIND_BAR_ALPHA = 0.3;

export class Highway {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.song = null;
    this.take = null;
    this.keyInfo = null;
    this.flexible = true;
    this.view = 'full'; // what is shown of you: 'full' | 'notes' | 'blind' (feedback.js)
    this.dpr = 1;
    this.resize();
    this._ro = new ResizeObserver(() => this.resize());
    this._ro.observe(canvas);
  }

  destroy() { this._ro.disconnect(); }

  resize() {
    const r = this.canvas.getBoundingClientRect();
    this.dpr = window.devicePixelRatio || 1;
    this.w = Math.max(200, r.width);
    this.h = Math.max(120, r.height);
    this.canvas.width = Math.round(this.w * this.dpr);
    this.canvas.height = Math.round(this.h * this.dpr);
  }

  setSong(song, keyInfo) {
    this.song = song;
    this.keyInfo = keyInfo;
    this.lo = Math.floor(song.range.lo) - 3;
    this.hi = Math.ceil(song.range.hi) + 3;
    if (this.hi - this.lo < 14) {
      const mid = (this.hi + this.lo) / 2;
      this.lo = Math.floor(mid - 7);
      this.hi = Math.ceil(mid + 7);
    }
  }

  setTake(take) { this.take = take; }

  y(m) {
    const rows = this.hi - this.lo + 1;
    return this.h - ((m - this.lo + 0.5) / rows) * this.h;
  }

  // Fold a sung pitch into the octave nearest the melody so it overlays the bars.
  displayPitch(u, i) {
    const s = this.song;
    let ref = s.target[i];
    if (ref !== ref) {
      // nearest reference pitch within ±0.6 s
      for (let d = 1; d < 60 && ref !== ref; d++) {
        if (i - d >= 0 && s.target[i - d] === s.target[i - d]) ref = s.target[i - d];
        else if (i + d < s.n && s.target[i + d] === s.target[i + d]) ref = s.target[i + d];
      }
    }
    if (ref !== ref || !this.flexible) return u;
    return ref + foldSemis(u - ref);
  }

  draw(t, opts = {}) {
    const { ctx, song } = this;
    if (!song) return;
    const dpr = this.dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const W = this.w, H = this.h;
    const gutter = 46;
    const nowX = gutter + (W - gutter) * 0.28;
    const pps = (W - gutter) / (PAST_S + FUTURE_S);
    const x = (time) => nowX + (time - t) * pps;
    const t0 = t - (nowX - gutter) / pps;
    const t1 = t + (W - nowX) / pps;
    const rows = this.hi - this.lo + 1;
    const rowH = H / rows;

    ctx.clearRect(0, 0, W, H);
    // Background rows.
    const kpcs = this.keyInfo?.pcs;
    const tonic = this.keyInfo?.tonic;
    for (let m = this.lo; m <= this.hi; m++) {
      const pc = ((m % 12) + 12) % 12;
      const yTop = this.y(m) - rowH / 2;
      const black = [1, 3, 6, 8, 10].includes(pc);
      let fill = black ? 'rgba(255,255,255,0.012)' : 'rgba(255,255,255,0.03)';
      if (kpcs && kpcs.has(pc)) fill = black ? 'rgba(124,108,255,0.06)' : 'rgba(124,108,255,0.08)';
      if (pc === tonic) fill = 'rgba(124,108,255,0.14)';
      ctx.fillStyle = fill;
      ctx.fillRect(gutter, yTop, W - gutter, rowH);
      if (pc === 0) {
        ctx.fillStyle = 'rgba(255,255,255,0.06)';
        ctx.fillRect(gutter, yTop + rowH - 1, W - gutter, 1);
      }
      // Labels.
      const showLabel = rowH >= 13 ? !black || pc === tonic : pc === 0 || pc === tonic;
      if (showLabel) {
        ctx.fillStyle = pc === tonic ? 'rgba(186,176,255,0.95)' : pc === 0 ? 'rgba(233,236,242,0.8)' : 'rgba(154,163,181,0.6)';
        ctx.font = `${pc === 0 || pc === tonic ? 600 : 500} ${Math.min(11, Math.max(9, rowH * 0.62))}px -apple-system, system-ui, sans-serif`;
        ctx.textBaseline = 'middle';
        ctx.textAlign = 'right';
        ctx.fillText(noteName(m, { flats: this.keyInfo?.flats }), gutter - 8, this.y(m));
      }
    }
    ctx.fillStyle = 'rgba(255,255,255,0.06)';
    ctx.fillRect(gutter - 1, 0, 1, H);

    // Everything below stays inside the lanes (never over the note labels).
    ctx.save();
    ctx.beginPath();
    ctx.rect(gutter, 0, W - gutter, H);
    ctx.clip();

    // Beat grid.
    if (song.beats?.length) {
      ctx.lineWidth = 1;
      let k = 0;
      for (const b of song.beats) {
        if (b < t0) { k++; continue; }
        if (b > t1) break;
        const bx = Math.round(x(b)) + 0.5;
        ctx.strokeStyle = k % 4 === 0 ? 'rgba(255,255,255,0.07)' : 'rgba(255,255,255,0.03)';
        ctx.beginPath();
        ctx.moveTo(bx, 0);
        ctx.lineTo(bx, H);
        ctx.stroke();
        k++;
      }
    }

    // Loop region.
    if (opts.loop) {
      const la = x(opts.loop.a), lb = x(opts.loop.b);
      ctx.fillStyle = 'rgba(0,0,0,0.35)';
      if (la > gutter) ctx.fillRect(gutter, 0, Math.min(la, W) - gutter, H);
      if (lb < W) ctx.fillRect(Math.max(gutter, lb), 0, W - Math.max(gutter, lb), H);
      ctx.fillStyle = 'rgba(124,108,255,0.6)';
      if (la > gutter && la < W) ctx.fillRect(la - 1, 0, 2, H);
      if (lb > gutter && lb < W) ctx.fillRect(lb - 1, 0, 2, H);
    }

    // Reference note bars.
    const hop = song.hop;
    const take = this.take;
    const barH = Math.max(6, Math.min(rowH * 0.72, 22));
    for (const nt of song.notes) {
      if (nt.e < t0) continue;
      if (nt.s > t1) break;
      const x0 = Math.max(gutter, x(nt.s));
      const x1 = x(nt.e);
      if (x1 <= gutter) continue;
      const yc = this.y(nt.n);
      const blind = this.view === 'blind';
      const active = !blind && nt.s <= t && t <= nt.e;
      ctx.globalAlpha = blind ? BLIND_BAR_ALPHA : 1;
      // Unsure notes (the tracker barely heard this pitch: overlapping voices, breathy or quiet
      // singing) are drawn faint with a dashed edge instead of as firm targets.
      ctx.fillStyle = nt.unsure ? (active ? 'rgba(255,255,255,0.1)' : 'rgba(255,255,255,0.045)')
        : active ? 'rgba(255,255,255,0.22)' : 'rgba(255,255,255,0.11)';
      roundRect(ctx, x0, yc - barH / 2, Math.max(2, x1 - x0), barH, Math.min(6, barH / 2));
      ctx.fill();
      if (active || nt.unsure) {
        ctx.strokeStyle = active ? 'rgba(255,255,255,0.55)' : 'rgba(255,255,255,0.22)';
        ctx.lineWidth = 1.2;
        if (nt.unsure) ctx.setLineDash([4, 3]);
        ctx.stroke();
        if (nt.unsure) ctx.setLineDash([]);
      }
      // The note you're drilling (drill.js): a soft accent ring so the eye finds it.
      if (!blind && opts.focus && nt.s < opts.focus.e && nt.e > opts.focus.s && Math.abs(nt.s - opts.focus.s) < 0.15) {
        ctx.strokeStyle = 'rgba(124,108,255,0.95)';
        ctx.lineWidth = 2;
        roundRect(ctx, x0 - 2, yc - barH / 2 - 2, Math.max(2, x1 - x0) + 4, barH + 4, Math.min(8, barH / 2 + 2));
        ctx.stroke();
      }
      // Fill the part you've already sung with your accuracy colours.
      ctx.globalAlpha = 1;
      if (take && nt.s < t && this.view === 'full') {
        const a = Math.max(Math.round(nt.s / hop), Math.round(t0 / hop));
        const b = Math.min(Math.round(Math.min(nt.e, t) / hop), song.n);
        let segStart = -1, segCls = -1;
        const flush = (end) => {
          if (segStart < 0 || segCls < 0) return;
          const sx = Math.max(gutter, x(segStart * hop));
          const ex = x(end * hop);
          ctx.fillStyle = ERR_COLORS[segCls];
          ctx.globalAlpha = 0.55;
          ctx.fillRect(sx, yc - barH / 2 + 2, Math.max(1, ex - sx), barH - 4);
          ctx.globalAlpha = 1;
        };
        const view = take.view;  // steady colours from viz/trace.js when practising live
        for (let i = a; i < b; i++) {
          const u = take.midi[i];
          const cls = !take.sung[i] ? -1 : view ? view.cls[i]
            : u === u ? errClass((this.flexible ? foldSemis(u - song.target[i]) : u - song.target[i]) * 100) : -1;
          if (cls !== segCls) { flush(i); segStart = i; segCls = cls; }
        }
        flush(b);
      }
    }

    // The original singer's pitch curve (shows slides and vibrato); not in blind.
    ctx.lineWidth = 1.6;
    ctx.strokeStyle = 'rgba(200,205,255,0.33)';
    ctx.beginPath();
    let pen = false;
    const ia = Math.max(0, Math.floor(t0 / hop)), ib = Math.min(song.n, Math.ceil(t1 / hop));
    for (let i = ia; this.view !== 'blind' && i < ib; i++) {
      const m = song.refMidi[i];
      if (m !== m) { pen = false; continue; }
      const px = x(i * hop), py = this.y(m);
      if (!pen) { ctx.moveTo(px, py); pen = true; } else ctx.lineTo(px, py);
    }
    ctx.stroke();

    // The score of a line that just ended, as a tint over its span (feedback after the line).
    for (const f of opts.flashes || []) {
      const fx0 = Math.max(gutter, x(f.a)), fx1 = Math.min(W, x(f.b));
      if (fx1 <= fx0) continue;
      ctx.fillStyle = `rgba(${f.rgb},${(0.26 * f.fade).toFixed(3)})`;
      ctx.fillRect(fx0, 0, fx1 - fx0, H);
    }

    // Your pitch line (hidden in notes-only and blind).
    if (take && this.view === 'full') {
      ctx.lineWidth = 3.2;
      ctx.lineCap = 'round';
      ctx.lineJoin = 'round';
      const ja = Math.max(0, Math.floor((t - PAST_S - 0.1) / hop));
      const jb = Math.min(song.n, Math.floor(t / hop) + 1);
      let prev = null;
      const view = take.view;
      for (let i = ja; i < jb; i++) {
        const u = take.midi[i];
        if (u !== u || !take.sung[i]) { prev = null; continue; }
        let dm, cls;
        if (view) {
          // Smoothed, kept in one octave, steady colours (viz/trace.js).
          dm = view.pos[i];
          if (dm !== dm) { prev = null; continue; }
          cls = view.cls[i];
        } else {
          dm = this.displayPitch(u, i);
          const tg = song.target[i];
          cls = tg === tg ? errClass((this.flexible ? foldSemis(u - tg) : u - tg) * 100) : -1;
        }
        const px = x(i * hop), py = this.y(dm);
        if (prev && Math.abs(prev.py - py) < rowH * 3) {
          ctx.strokeStyle = cls >= 0 ? ERR_COLORS[cls] : 'rgba(233,236,242,0.7)';
          ctx.beginPath();
          ctx.moveTo(prev.px, prev.py);
          ctx.lineTo(px, py);
          ctx.stroke();
        }
        prev = { px, py };
      }
    }

    // Now line.
    const grad = ctx.createLinearGradient(0, 0, 0, H);
    grad.addColorStop(0, 'rgba(124,108,255,0)');
    grad.addColorStop(0.5, 'rgba(124,108,255,0.85)');
    grad.addColorStop(1, 'rgba(124,108,255,0)');
    ctx.fillStyle = grad;
    ctx.fillRect(nowX - 1, 0, 2, H);

    // Live dot.
    if (this.view === 'full' && opts.live && opts.live.midi === opts.live.midi) {
      const i = Math.round(t / hop);
      const dm = opts.live.pos === opts.live.pos && opts.live.pos != null ? opts.live.pos
        : i >= 0 && i < song.n ? this.displayPitch(opts.live.midi, i) : opts.live.midi;
      const py = this.y(dm);
      const color = opts.live.cls >= 0 ? ERR_COLORS[opts.live.cls] : '#e9ecf2';
      ctx.save();
      ctx.shadowColor = color;
      ctx.shadowBlur = 16;
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(nowX, py, 6.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }

    ctx.restore();

    // "Get ready" hint before the next phrase.
    if (opts.nextNote && opts.nextNote.s - t < 2.2 && opts.nextNote.s - t > 0.15 && !opts.activeNote) {
      const lead = opts.nextNote.s - t;
      ctx.fillStyle = 'rgba(233,236,242,0.55)';
      ctx.font = '600 12px -apple-system, system-ui, sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText(lead > 1.2 ? 'get ready' : 'breathe…', nowX, 18);
    }
  }
}

function roundRect(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

// Whole-song overview: melody sketch, lyric lines, position, loop selection.
export class Overview {
  constructor(canvas, { onSeek, onLoop } = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.onSeek = onSeek;
    this.onLoop = onLoop;
    this.song = null;
    this.lineScores = null;
    this.showMelody = true; // blind mode hides the melody sketch too
    this.drag = null;
    this.resize();
    this._ro = new ResizeObserver(() => this.resize());
    this._ro.observe(canvas);
    canvas.addEventListener('pointerdown', (e) => this._down(e));
    canvas.addEventListener('pointermove', (e) => this._move(e));
    canvas.addEventListener('pointerup', (e) => this._up(e));
  }

  destroy() { this._ro.disconnect(); }

  resize() {
    const r = this.canvas.getBoundingClientRect();
    this.dpr = window.devicePixelRatio || 1;
    this.w = Math.max(100, r.width);
    this.h = Math.max(30, r.height);
    this.canvas.width = Math.round(this.w * this.dpr);
    this.canvas.height = Math.round(this.h * this.dpr);
  }

  setSong(song) { this.song = song; }

  timeAt(e) {
    const r = this.canvas.getBoundingClientRect();
    return Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)) * (this.song?.duration || 0);
  }

  _down(e) {
    if (!this.song) return;
    this.canvas.setPointerCapture(e.pointerId);
    this.drag = { start: this.timeAt(e), cur: this.timeAt(e), moved: false };
  }

  _move(e) {
    if (!this.drag) return;
    this.drag.cur = this.timeAt(e);
    if (Math.abs(this.drag.cur - this.drag.start) > 0.6) this.drag.moved = true;
  }

  _up(e) {
    if (!this.drag) return;
    const d = this.drag;
    this.drag = null;
    if (d.moved && this.onLoop) {
      this.onLoop(Math.min(d.start, d.cur), Math.max(d.start, d.cur));
    } else if (this.onSeek) this.onSeek(this.timeAt(e));
  }

  draw(t, loop = null) {
    const { ctx, song } = this;
    if (!song) return;
    ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    const W = this.w, H = this.h, D = song.duration || 1;
    ctx.clearRect(0, 0, W, H);
    ctx.fillStyle = 'rgba(255,255,255,0.035)';
    ctx.fillRect(0, 0, W, H);
    // lyric line spans
    for (const ln of song.lines) {
      const x0 = ln.t / D * W, x1 = (ln.end ?? ln.t + 3) / D * W;
      const sc = this.lineScores?.get(ln.i);
      ctx.fillStyle = sc == null ? 'rgba(255,255,255,0.04)'
        : sc >= 85 ? 'rgba(52,211,153,0.22)' : sc >= 70 ? 'rgba(163,230,53,0.2)' : sc >= 55 ? 'rgba(251,191,36,0.2)' : 'rgba(248,113,113,0.22)';
      ctx.fillRect(x0, 0, Math.max(1, x1 - x0 - 1), H);
    }
    // melody sketch
    const lo = song.range.lo - 2, hi = song.range.hi + 2;
    ctx.fillStyle = 'rgba(200,205,255,0.55)';
    for (const nt of this.showMelody ? song.notes : []) {
      const x0 = nt.s / D * W, x1 = nt.e / D * W;
      const y = H - 4 - ((nt.n - lo) / Math.max(1, hi - lo)) * (H - 8);
      ctx.fillRect(x0, y - 1, Math.max(1, x1 - x0), 2);
    }
    const sel = this.drag?.moved ? { a: Math.min(this.drag.start, this.drag.cur), b: Math.max(this.drag.start, this.drag.cur) } : loop;
    if (sel) {
      ctx.fillStyle = 'rgba(124,108,255,0.25)';
      ctx.fillRect(sel.a / D * W, 0, (sel.b - sel.a) / D * W, H);
      ctx.fillStyle = 'rgba(124,108,255,0.9)';
      ctx.fillRect(sel.a / D * W - 1, 0, 2, H);
      ctx.fillRect(sel.b / D * W - 1, 0, 2, H);
    }
    const px = t / D * W;
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(px - 1, 0, 2, H);
  }
}
