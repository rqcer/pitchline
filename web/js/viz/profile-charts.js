// Charts for the singing profile: skills radar, voice map (accuracy on each note of your range)
// and progress over your takes.

import { noteName } from '../music.js';
import { LEVELS, LEVEL_COLORS, levelOf, radarPoints, rolling } from '../skills.js';
import { SIZE_HINTS, SIZE_NAMES, cellColor, cellMain, cellSub, cellTone } from '../jumps.js';

const FONT = '-apple-system, system-ui, sans-serif';
const MUTED = 'rgba(154,163,181,0.85)';

function setupCanvas(canvas) {
  const r = canvas.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(r.width * dpr);
  canvas.height = Math.round(r.height * dpr);
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { ctx, w: r.width, h: r.height };
}

function inTuneColor(v) {
  return v >= 80 ? '#34d399' : v >= 60 ? '#a3e635' : v >= 40 ? '#fbbf24' : '#f87171';
}

// A chart that redraws when its canvas resizes and shows a readout under the pointer.
class Chart {
  constructor(canvas) {
    this.canvas = canvas;
    this.hover = null;
    canvas.addEventListener('pointermove', (e) => {
      const r = canvas.getBoundingClientRect();
      this.hover = { x: e.clientX - r.left, y: e.clientY - r.top };
      this.draw();
    });
    canvas.addEventListener('pointerleave', () => { this.hover = null; this.draw(); });
    this._ro = new ResizeObserver(() => this.draw());
    this._ro.observe(canvas);
  }

  destroy() { this._ro.disconnect(); }

  tip(ctx, w, x, y, lines) {
    ctx.font = `12px ${FONT}`;
    const pad = 7, lh = 16;
    const tw = Math.max(...lines.map((l) => ctx.measureText(l).width)) + pad * 2;
    const th = lines.length * lh + pad * 2 - 4;
    const tx = Math.min(w - tw - 2, Math.max(2, x + 12)), ty = Math.max(2, y - th - 8);
    ctx.fillStyle = 'rgba(20,24,33,0.95)';
    ctx.strokeStyle = 'rgba(255,255,255,0.14)';
    ctx.beginPath();
    ctx.roundRect(tx, ty, tw, th, 7);
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = '#e9ecf2';
    ctx.textAlign = 'left';
    lines.forEach((l, i) => ctx.fillText(l, tx + pad, ty + pad + 10 + i * lh));
  }
}

// Skills on one radar, with rings where each level starts.
export class SkillRadar extends Chart {
  constructor(canvas, skills) {
    super(canvas);
    this.skills = skills;
  }

  draw() {
    const { ctx, w, h } = setupCanvas(this.canvas);
    ctx.clearRect(0, 0, w, h);
    const n = this.skills.length;
    if (n < 3) return;
    const cx = w / 2, cy = h / 2 + 6, R = Math.max(40, Math.min(w / 2 - 74, h / 2 - 30));
    // level bands
    for (let ring = 4; ring >= 1; ring--) {
      const pts = radarPoints(new Array(n).fill(ring), cx, cy, R);
      ctx.beginPath();
      pts.forEach((p, i) => (i ? ctx.lineTo(p.x, p.y) : ctx.moveTo(p.x, p.y)));
      ctx.closePath();
      ctx.fillStyle = ring % 2 ? 'rgba(255,255,255,0.025)' : 'rgba(255,255,255,0.045)';
      ctx.fill();
      ctx.strokeStyle = 'rgba(255,255,255,0.09)';
      ctx.lineWidth = 1;
      ctx.stroke();
    }
    const axes = radarPoints(new Array(n).fill(4), cx, cy, R);
    ctx.strokeStyle = 'rgba(255,255,255,0.07)';
    for (const p of axes) { ctx.beginPath(); ctx.moveTo(cx, cy); ctx.lineTo(p.x, p.y); ctx.stroke(); }
    // ring labels: where Developing, Intermediate and Advanced start
    ctx.font = `10px ${FONT}`;
    ctx.textAlign = 'left';
    for (let ring = 1; ring <= 3; ring++) {
      ctx.fillStyle = LEVEL_COLORS[ring];
      ctx.globalAlpha = 0.75;
      ctx.fillText(LEVELS[ring], cx + 4, cy - R * ring / 4 + 11);
    }
    ctx.globalAlpha = 1;
    // your skills
    const pts = radarPoints(this.skills.map((s) => s.index), cx, cy, R);
    ctx.beginPath();
    pts.forEach((p, i) => (i ? ctx.lineTo(p.x, p.y) : ctx.moveTo(p.x, p.y)));
    ctx.closePath();
    ctx.fillStyle = 'rgba(124,108,255,0.28)';
    ctx.fill();
    ctx.strokeStyle = '#a99fff';
    ctx.lineWidth = 2;
    ctx.stroke();
    let near = null;
    pts.forEach((p, i) => {
      const s = this.skills[i];
      ctx.beginPath();
      ctx.arc(p.x, p.y, 4, 0, Math.PI * 2);
      ctx.fillStyle = s.index == null ? 'rgba(255,255,255,0.3)' : levelOf(s.index).color;
      ctx.fill();
      if (this.hover && Math.hypot(this.hover.x - p.x, this.hover.y - p.y) < 14) near = { p, s };
    });
    // axis labels
    ctx.font = `600 12px ${FONT}`;
    axes.forEach((p, i) => {
      const s = this.skills[i];
      const c = Math.cos(p.angle), sn = Math.sin(p.angle);
      ctx.textAlign = Math.abs(c) < 0.25 ? 'center' : c > 0 ? 'left' : 'right';
      const lx = cx + (R + 12) * c, ly = cy + (R + 12) * sn + (sn > 0.25 ? 10 : sn < -0.25 ? -4 : 4);
      ctx.fillStyle = s.inLevel ? '#e9ecf2' : '#c3c9d6';
      ctx.fillText(s.label, lx, ly);
      ctx.font = `11px ${FONT}`;
      ctx.fillStyle = MUTED;
      ctx.fillText(s.display || '', lx, ly + 14);
      ctx.font = `600 12px ${FONT}`;
    });
    if (near) this.tip(ctx, w, near.p.x, near.p.y, [near.s.label, near.s.index == null ? 'Not enough singing yet' : `${levelOf(near.s.index).name} · ${near.s.display}`]);
  }
}

// How often you're in tune on each note you aim at, across your range.
export class VoiceMap extends Chart {
  constructor(canvas, notes, voice) {
    super(canvas);
    this.notes = notes;
    this.voice = voice;
  }

  draw() {
    const { ctx, w, h } = setupCanvas(this.canvas);
    ctx.clearRect(0, 0, w, h);
    const notes = this.notes;
    if (!notes.length) return;
    const v = this.voice || {};
    const lo = Math.min(notes[0].midi, v.low ?? Infinity) - 1;
    const hi = Math.max(notes[notes.length - 1].midi, v.high ?? -Infinity) + 1;
    const count = hi - lo + 1;
    const left = 30, right = 8, top = 16, bottom = 34;
    const bw = (w - left - right) / count;
    const x = (m) => left + (m - lo) * bw;
    const y = (pct) => top + (1 - pct / 100) * (h - top - bottom);
    // your measured range and its comfortable middle
    if (v.low != null && v.high != null) {
      ctx.fillStyle = 'rgba(124,108,255,0.07)';
      ctx.fillRect(x(v.low), top - 6, (v.high - v.low + 1) * bw, h - top - bottom + 6);
      if (v.zone) {
        ctx.fillStyle = 'rgba(124,108,255,0.08)';
        ctx.fillRect(x(v.zone.lo), top - 6, (v.zone.hi - v.zone.lo + 1) * bw, h - top - bottom + 6);
      }
      ctx.font = `10px ${FONT}`;
      ctx.fillStyle = '#b3a9ff';
      ctx.textAlign = 'left';
      ctx.fillText(v.measured ? 'your range' : 'what you sing', x(v.low) + 3, top + 2);
    }
    // grid
    ctx.font = `10px ${FONT}`;
    ctx.textAlign = 'right';
    for (const p of [0, 50, 100]) {
      ctx.fillStyle = 'rgba(255,255,255,0.07)';
      ctx.fillRect(left, y(p), w - left - right, 1);
      ctx.fillStyle = MUTED;
      ctx.fillText(`${p}%`, left - 4, y(p) + 3);
    }
    const maxF = Math.max(...notes.map((n) => n.frames));
    let near = null;
    for (const n of notes) {
      const bx = x(n.midi) + bw * 0.15, bwid = Math.max(2, bw * 0.7);
      ctx.globalAlpha = 0.35 + 0.65 * Math.min(1, Math.sqrt(n.frames / Math.max(1, maxF * 0.25)));
      ctx.fillStyle = inTuneColor(n.inTune);
      ctx.beginPath();
      ctx.roundRect(bx, y(n.inTune), bwid, Math.max(2, y(0) - y(n.inTune)), [3, 3, 0, 0]);
      ctx.fill();
      ctx.globalAlpha = 1;
      if (this.hover && this.hover.x >= x(n.midi) && this.hover.x < x(n.midi) + bw) near = n;
    }
    // note names: every C and the edges of your range
    ctx.textAlign = 'center';
    for (let m = lo; m <= hi; m++) {
      const edge = m === v.low || m === v.high;
      if (m % 12 !== 0 && !edge && !(bw >= 26)) continue;
      ctx.fillStyle = edge ? '#cdc6ff' : MUTED;
      ctx.fillText(noteName(m), x(m) + bw / 2, h - bottom + 14);
    }
    if (near) {
      const secs = Math.round(near.frames / 100);
      this.tip(ctx, w, x(near.midi) + bw / 2, y(near.inTune), [
        `${near.name}: ${Math.round(near.inTune)}% in tune`,
        `${Math.abs(near.bias) < 5 ? 'centred' : `${Math.round(Math.abs(near.bias))}¢ ${near.bias > 0 ? 'sharp' : 'flat'}`} · ${secs} s · ${near.songs} song${near.songs > 1 ? 's' : ''}`]);
    }
  }
}

// In tune % over your takes, with a running average and lines where the levels start.
export class TrendChart extends Chart {
  constructor(canvas, points, anchors, titles) {
    super(canvas);
    this.points = points;
    this.anchors = anchors; // in-tune % where Developing, Intermediate, Advanced start
    this.titles = titles; // song id -> title
  }

  draw() {
    const { ctx, w, h } = setupCanvas(this.canvas);
    ctx.clearRect(0, 0, w, h);
    const pts = this.points;
    if (!pts.length) return;
    const vals = pts.map((p) => p.inTune);
    const lo = Math.max(0, Math.min(...vals, this.anchors[0]) - 6), hi = Math.min(100, Math.max(...vals, this.anchors[1]) + 6);
    const left = 34, right = 84, top = 10, bottom = 22;
    const x = (i) => left + (pts.length === 1 ? 0.5 : i / (pts.length - 1)) * (w - left - right);
    const y = (v) => top + (1 - (v - lo) / (hi - lo)) * (h - top - bottom);
    ctx.font = `10px ${FONT}`;
    this.anchors.forEach((a, k) => {
      if (a < lo || a > hi) return;
      ctx.strokeStyle = LEVEL_COLORS[k + 1];
      ctx.globalAlpha = 0.45;
      ctx.setLineDash([4, 4]);
      ctx.beginPath(); ctx.moveTo(left, y(a)); ctx.lineTo(w - right, y(a)); ctx.stroke();
      ctx.setLineDash([]);
      ctx.globalAlpha = 0.9;
      ctx.fillStyle = LEVEL_COLORS[k + 1];
      ctx.textAlign = 'left';
      ctx.fillText(`${LEVELS[k + 1]} ${a}%`, w - right + 6, y(a) + 3);
      ctx.globalAlpha = 1;
    });
    ctx.fillStyle = MUTED;
    ctx.textAlign = 'right';
    for (const v of [Math.ceil(lo / 10) * 10, Math.floor(hi / 10) * 10]) ctx.fillText(`${v}%`, left - 4, y(v) + 3);
    // sessions: a gap of a few hours starts a new one
    for (let i = 1; i < pts.length; i++) {
      if (pts[i].t - pts[i - 1].t > 3 * 3600) {
        ctx.fillStyle = 'rgba(255,255,255,0.08)';
        ctx.fillRect((x(i - 1) + x(i)) / 2, top, 1, h - top - bottom);
      }
    }
    const avg = rolling(vals, 5);
    if (pts.length > 1) {
      ctx.beginPath();
      avg.forEach((v, i) => (i ? ctx.lineTo(x(i), y(v)) : ctx.moveTo(x(i), y(v))));
      ctx.strokeStyle = '#a99fff';
      ctx.lineWidth = 2.5;
      ctx.stroke();
    }
    let near = null;
    pts.forEach((p, i) => {
      ctx.beginPath();
      ctx.arc(x(i), y(p.inTune), 3.2, 0, Math.PI * 2);
      ctx.fillStyle = 'rgba(233,236,242,0.55)';
      ctx.fill();
      if (this.hover && Math.abs(this.hover.x - x(i)) < Math.max(5, (w - left - right) / pts.length / 2)) near = { p, i };
    });
    ctx.fillStyle = MUTED;
    ctx.textAlign = 'left';
    ctx.fillText('first take', left, h - 6);
    ctx.textAlign = 'right';
    ctx.fillText('latest', w - right, h - 6);
    if (near) {
      const d = new Date(near.p.t * 1000);
      ctx.beginPath();
      ctx.arc(x(near.i), y(near.p.inTune), 5, 0, Math.PI * 2);
      ctx.strokeStyle = '#fff';
      ctx.lineWidth = 1.5;
      ctx.stroke();
      this.tip(ctx, w, x(near.i), y(near.p.inTune), [
        `${Math.round(near.p.inTune)}% in tune`,
        `${this.titles[near.p.song_id] || 'Song'}`,
        d.toLocaleDateString([], { month: 'short', day: 'numeric' }) + ' ' + d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })]);
    }
  }
}

// ---- Your jumps: a 2 x 4 map (up / down x size), each cell coloured by how far that size of jump lands
// from the right distance (jumps.js). DOM buttons rather than a canvas: each cell is clickable.
export function jumpMap(jumps, onPick) {
  const cells = [];
  const grid = document.createElement('div');
  grid.className = 'pf-jmap';
  const add = (cls, text, title) => {
    const d = document.createElement('div');
    d.className = cls;
    d.textContent = text;
    if (title) d.title = title;
    grid.append(d);
  };
  add('pf-jmap-corner', '');
  SIZE_NAMES.forEach((n, i) => add('pf-jmap-col', n, SIZE_HINTS[i]));
  for (const dir of ['up', 'down']) {
    add('pf-jmap-row', dir === 'up' ? 'Up' : 'Down');
    for (let i = 0; i < SIZE_NAMES.length; i++) {
      const bin = (jumps.bins || []).find((b) => b.dir === dir && b.size === i) || { dir, size: i, n: 0 };
      const tone = cellTone(bin);
      const b = document.createElement('button');
      b.className = `pf-jcell ${tone.kind}${tone.strength > 0.55 ? ' strong' : ''}`; // dark text on a strong fill
      b.style.background = cellColor(bin);
      b.dataset.dir = dir;
      b.dataset.size = String(i);
      const main = document.createElement('div');
      main.className = 'pf-jcell-main';
      main.textContent = cellMain(bin);
      const sub = document.createElement('div');
      sub.className = 'pf-jcell-sub';
      sub.textContent = cellSub(bin);
      b.append(main, sub);
      if (tone.kind !== 'none') {
        const n = document.createElement('div');
        n.className = 'pf-jcell-n';
        n.textContent = `${bin.n} jump${bin.n === 1 ? '' : 's'}`;
        b.append(n);
      }
      b.title = `${SIZE_NAMES[i]} ${dir} (${SIZE_HINTS[i]})` + (bin.landed != null ? `: ${Math.round(bin.landed)}% of them are the right size within 50¢` : '');
      b.disabled = tone.kind === 'none';
      b.addEventListener('click', () => {
        cells.forEach((c) => c.classList.toggle('on', c === b));
        onPick(bin);
      });
      cells.push(b);
      grid.append(b);
    }
  }
  return grid;
}
