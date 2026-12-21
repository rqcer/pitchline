// Hear yourself in tune: your own take with each note moved onto the melody (engine: selftune.py).
// You copy a recording of your own voice more accurately than someone else's (Pfordresher & Mantell
// 2014), so the results page lets you hear your take in tune, and practice can use it as the guide.

import { api } from './api.js';
import { fmtTime } from './music.js';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Can this take guide you at the key and speed you're practising in? {ok, reason?, dshift, note}
export function guideFit(guide, shift, speed, maxShift = 5, duration = null) {
  if (!guide) return { ok: false, reason: 'Sing a full take of this song (with Settings → Recordings on) to get a guide in your own voice.' };
  const d = shift - (guide.shift || 0);
  if (Math.abs(d) > maxShift) {
    return { ok: false, dshift: d, reason: `Your best recent take was sung ${Math.abs(d)} semitones from this key, too far to move your voice naturally. Sing a take within ${maxShift} semitones of this key first.` };
  }
  const parts = [`your ${guide.overall != null ? `${guide.overall}-point ` : ''}take`];
  if (d) parts.push(`moved ${d > 0 ? 'up' : 'down'} ${Math.abs(d)} semitone${Math.abs(d) > 1 ? 's' : ''}`);
  if (Math.abs(speed - (guide.speed || 1)) > 1e-3) parts.push(`at ${Math.round(speed * 100)}% speed`);
  // Say so whenever the take covers well under the song (about 80%), not only for loop takes; without the
  // song's length, keep the old loop-only note.
  if (guide.range) {
    const frac = duration > 0 ? (guide.range[1] - guide.range[0]) / duration : null;
    if (frac == null ? guide.mode === 'loop' : frac < 0.8) {
      parts.push(`covers ${fmtTime(guide.range[0])}–${fmtTime(guide.range[1])} only${frac == null ? '' : ` (${Math.round(frac * 100)}% of the song)`}`);
    }
  }
  return { ok: true, dshift: d, note: `You, in tune: ${parts.join(', ')}` };
}

export function tunedQuery(shift, speed) {
  return shift == null ? '' : `?shift=${shift}&speed=${speed}`;
}

// Render (once; the engine keeps it) and decode a take's tuned recording. shift/speed: the key and
// speed it should play at (null = as sung). Returns {decoded, offset, stats}; offset places it on the
// played timeline (engine.placeRecording).
export async function loadTuned(engine, songId, takeId, { shift = null, speed = null, onStatus = () => {}, isStale = () => false } = {}) {
  const q = tunedQuery(shift, speed);
  let st = await api.tuneTake(songId, takeId, q);
  for (let k = 0; st.status !== 'done'; k++) {
    if (st.status === 'error') throw new Error(st.error || 'tuning failed');
    if (isStale()) throw Object.assign(new Error('superseded'), { name: 'StaleLoad' });
    if (k > 900) throw new Error('tuning is taking too long');
    if (st.status === 'none') st = await api.tuneTake(songId, takeId, q); // the engine restarted meanwhile
    onStatus(st.status);
    await sleep(k < 8 ? 250 : 500);
    st = await api.tunedStatus(songId, takeId, q);
  }
  const res = await fetch(`/api/takes/${songId}/${takeId}/tuned/audio${q}`);
  if (!res.ok) throw new Error('the tuned recording is missing');
  const decoded = await engine.ctx.decodeAudioData(await res.arrayBuffer());
  return { decoded, offset: st.offset || 0, stats: st.stats };
}

// The practice page's guide vocal: the original singer, or you (your best recent take, in tune) at
// the key and speed you're practising in. refresh() after every key/speed change.
export class SelfGuide {
  constructor(engine, songId) {
    this.engine = engine;
    this.songId = songId;
    this.mode = 'original';
    this.guide = undefined; // undefined = not looked up yet, null = none
    this.maxShift = 5;
    this.duration = null; // the song's length, for the coverage note (set by the practice screen)
    this.cache = new Map();
    this.seq = 0;
  }

  async find() {
    if (this.guide === undefined) {
      try {
        const r = await api.guideTake(this.songId);
        this.guide = r.take;
        this.maxShift = r.max_shift ?? this.maxShift;
      } catch { this.guide = null; }
    }
    return this.guide;
  }

  // -> {ok, reason?, note?}; ok false (with a reason) leaves the original singer playing.
  async refresh(shift, speed, onStatus = () => {}) {
    const seq = ++this.seq;
    if (this.mode !== 'self') { this.engine.setGuide(null); return { ok: true }; }
    const fit = guideFit(await this.find(), shift, speed, this.maxShift, this.duration);
    if (seq !== this.seq) return { ok: false, stale: true };
    if (!fit.ok) { this.engine.setGuide(null); return fit; }
    const key = `${this.guide.id}|${this.engine.loadedKey}`;
    let buf = this.cache.get(key);
    if (!buf) {
      const { decoded, offset } = await loadTuned(this.engine, this.songId, this.guide.id,
        { shift, speed, onStatus, isStale: () => seq !== this.seq });
      if (seq !== this.seq) return { ok: false, stale: true };
      buf = this.engine.placeRecording(decoded, offset);
      if (this.cache.size >= 2) this.cache.delete(this.cache.keys().next().value);
      this.cache.set(key, buf);
    }
    if (seq !== this.seq || this.mode !== 'self') return { ok: false, stale: true };
    this.engine.setGuide(buf);
    return fit;
  }

  stop() {
    this.seq++;
    this.engine.setGuide(null);
  }
}
