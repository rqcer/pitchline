// Music helpers: note names, conversions, keys and scales.

export const SHARP_NAMES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B'];
export const FLAT_NAMES = ['C', 'Db', 'D', 'Eb', 'E', 'F', 'Gb', 'G', 'Ab', 'A', 'Bb', 'B'];
const FLAT_KEYS = new Set(['F major', 'Bb major', 'Eb major', 'Ab major', 'Db major', 'Gb major',
  'D minor', 'G minor', 'C minor', 'F minor', 'Bb minor', 'Eb minor']);

export const MAJOR_STEPS = [0, 2, 4, 5, 7, 9, 11];
export const MINOR_STEPS = [0, 2, 3, 5, 7, 8, 10];

export function hzToMidi(hz) {
  return 69 + 12 * Math.log2(hz / 440);
}

export function midiToHz(m) {
  return 440 * Math.pow(2, (m - 69) / 12);
}

export function noteName(midi, { octave = true, flats = false } = {}) {
  if (midi == null || !isFinite(midi)) return '–';
  const n = Math.round(midi);
  const names = flats ? FLAT_NAMES : SHARP_NAMES;
  const pc = ((n % 12) + 12) % 12;
  return octave ? `${names[pc]}${Math.floor(n / 12) - 1}` : names[pc];
}

export function keyInfo(key, shift = 0) {
  // key: {tonic, mode, name} from the analysis. Returns the (transposed) key and its scale pitch classes.
  if (!key) return null;
  const tonic = (((key.tonic + shift) % 12) + 12) % 12;
  const mode = key.mode;
  const steps = mode === 'major' ? MAJOR_STEPS : MINOR_STEPS;
  const pcs = new Set(steps.map((s) => (tonic + s) % 12));
  const baseNames = mode === 'major'
    ? ['C', 'Db', 'D', 'Eb', 'E', 'F', 'F#', 'G', 'Ab', 'A', 'Bb', 'B']
    : ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'Bb', 'B'];
  const name = `${baseNames[tonic]} ${mode}`;
  const relTonic = mode === 'major' ? (tonic + 9) % 12 : (tonic + 3) % 12;
  const relName = mode === 'major'
    ? `${['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'Bb', 'B'][relTonic]} minor`
    : `${['C', 'Db', 'D', 'Eb', 'E', 'F', 'F#', 'G', 'Ab', 'A', 'Bb', 'B'][relTonic]} major`;
  return { tonic, mode, name, relative: relName, pcs, flats: FLAT_KEYS.has(name) };
}

export function centsLabel(c) {
  if (c == null || !isFinite(c)) return '';
  const r = Math.round(c);
  if (r === 0) return '±0¢';
  return `${r > 0 ? '+' : '−'}${Math.abs(r)}¢`;
}

export function fmtTime(s) {
  if (s == null || !isFinite(s)) return '0:00';
  s = Math.max(0, s);
  const m = Math.floor(s / 60);
  const sec = Math.floor(s % 60);
  return `${m}:${sec.toString().padStart(2, '0')}`;
}

// Fold a pitch difference (semitones) into [-6, 6).
export function foldSemis(d) {
  return d - 12 * Math.round(d / 12);
}

// Error classes used for colouring: 0 great (<=25c), 1 good (<=50c), 2 off (<=100c), 3 way off.
export function errClass(cents) {
  const a = Math.abs(cents);
  if (a <= 25) return 0;
  if (a <= 50) return 1;
  if (a <= 100) return 2;
  return 3;
}

export const ERR_COLORS = ['#34d399', '#a3e635', '#fbbf24', '#f87171'];
export const ERR_LABELS = ['Spot on', 'Close', 'Off', 'Way off'];

// Where a melody spends its time: its notes weighted by how long each lasts (original key).
// A song can touch your range at both ends and still sit mostly near your top; this sees that.
export function melodyProfile(notes) {
  const pts = [];
  for (const nt of notes || []) {
    const d = nt.e - nt.s;
    if (d >= 0.08 && Number.isFinite(nt.p)) pts.push([nt.p, d]);
  }
  if (pts.length < 8) return null;
  pts.sort((a, b) => a[0] - b[0]);
  const total = pts.reduce((s, x) => s + x[1], 0);
  const at = (f) => {
    let acc = 0;
    for (const [p, d] of pts) { acc += d; if (acc >= f * total) return p; }
    return pts[pts.length - 1][0];
  };
  return { pts, total, p10: at(0.1), p50: at(0.5), p90: at(0.9) };
}

// The part of your range you can sing a whole song in: a little above your lowest note and well
// below your top (the top few notes are fine for a moment, tiring for a whole song).
export function steadyZone(voice) {
  const span = Math.max(8, voice.high - voice.low);
  return { lo: voice.low + Math.max(1, Math.round(span * 0.05)), hi: voice.high - Math.max(3, Math.round(span * 0.28)) };
}

// Best key change (-7..+7 semitones) and octave for a melody and your voice: as much of the melody
// as possible inside your steady zone, nothing outside your range, and small key changes (they
// colour the backing track). With octave-flexible scoring you may sing an octave down or up.
// preferOctave: the octave you sang this song in last time; habitOctave: the one you usually pick.
export function suggestKey(profile, voice, { allowOctave = true, preferOctave = null, habitOctave = null } = {}) {
  if (!profile || !voice || voice.low == null || voice.high == null) return null;
  const zone = steadyZone(voice);
  const centre = (zone.lo + zone.hi) / 2;
  const outside = (lo, hi, off) => {
    let out = 0;
    for (const [p, d] of profile.pts) {
      const x = p + off;
      if (x < lo - 0.5 || x > hi + 0.5) out += d;
    }
    return out / profile.total;
  };
  let best = null;
  for (const k of allowOctave ? [-1, 0, 1] : [0]) {
    for (let s = -7; s <= 7; s++) {
      const off = s + 12 * k;
      const outRange = outside(voice.low, voice.high, off);
      const outZone = outside(zone.lo, zone.hi, off);
      let cost = 12 * outRange + 4 * outZone + 0.05 * Math.abs(profile.p50 + off - centre)
        + 0.12 * Math.abs(s) + 0.3 * Math.max(0, Math.abs(s) - 4);
      if (preferOctave != null) { if (k !== preferOctave) cost += 0.35; } else if (habitOctave != null && k !== habitOctave) cost += 0.08;
      if (k !== 0) cost += 0.04; // all else equal, sing it where it was written
      if (!best || cost < best.cost - 1e-9) {
        best = { shift: s, octave: k, cost, outRange, outZone, p10: profile.p10 + off, p50: profile.p50 + off, p90: profile.p90 + off };
      }
    }
  }
  best.zone = zone;
  return best;
}
