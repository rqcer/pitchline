// Turn the backend's analysis.json into typed arrays the practice screen and scorer use.

// Ad-libs and backing lines: a lyric line that is all in brackets ("(Yeah)") or is only an
// interjection or two ("Yeah", "Uh, hey"). They're lyrics, but not the melody you're asked to sing.
const INTERJECTIONS = new Set(['yeah', 'yea', 'yeh', 'yah', 'ya', 'yuh', 'uh', 'huh', 'hey', 'ay', 'ayy', 'ayo',
  'yo', 'woo', 'whoo', 'ha', 'haha', 'mhm', 'uh-huh', 'mm-hmm', 'skrrt', 'brr']);
export function isAdlib(text) {
  const t = String(text || '').trim();
  if (!t) return false;
  const words = t.replace(/\([^)]*\)|\[[^\]]*\]/g, ' ').toLowerCase().replace(/[’']/g, '')
    .match(/[\p{L}\p{N}]+(?:-[\p{L}\p{N}]+)*/gu) || [];
  if (!words.length) return true; // everything was in brackets
  return words.length <= 2 && words.every((w) => INTERJECTIONS.has(w));
}

export function buildSongModel(analysis, shift = 0) {
  const hop = analysis.hop || 0.01;
  const cents = analysis.ref.cents;
  const n = cents.length;
  const refMidi = new Float32Array(n);
  const refConf = new Float32Array(n);
  const refRms = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    const c = cents[i];
    refMidi[i] = c > 0 ? c / 100 + shift : NaN;
    refConf[i] = (analysis.ref.conf[i] || 0) / 100;
    refRms[i] = analysis.ref.rms[i] ?? -90;
  }
  const tune = (analysis.tuning_cents || 0) / 100;
  const notes = (analysis.notes || []).map((nt, k) => ({
    k, s: nt.s, e: nt.e, p: nt.p + shift, n: nt.n + shift, target: nt.n + shift + tune,
    unsure: !!nt.u, // little trace of this pitch in the vocal track (engine: notes.mark_unsure)
  }));
  const target = new Float32Array(n).fill(NaN);
  const noteIdx = new Int32Array(n).fill(-1);
  for (const nt of notes) {
    const a = Math.max(0, Math.round(nt.s / hop));
    const b = Math.min(n, Math.round(nt.e / hop));
    for (let i = a; i < b; i++) {
      target[i] = nt.target;
      noteIdx[i] = nt.k;
    }
  }
  let lines = (analysis.lines || []).map((l, ai) => ({ ...l, ai })).filter((l) => l.text); // ai: index in analysis.lines (hand timing fixes)
  const hasLyrics = lines.length > 0;
  if (!hasLyrics) {
    lines = (analysis.phrases || []).map((p, i) => ({ t: p.s, end: p.e, text: '', label: `Phrase ${i + 1}` }));
  }
  lines = lines.map((l, i) => ({ ...l, i, label: l.label || l.text, adlib: hasLyrics && isAdlib(l.text) }));
  // Frames an ad-lib line covers aren't judged as melody. Capped by the line's length in words, since
  // an unheard line's end can stretch to the next line.
  const adlibMask = new Uint8Array(n);
  lines.forEach((l, k) => {
    if (!l.adlib) return;
    const words = (String(l.text).match(/[\p{L}\p{N}]+/gu) || []).length;
    const next = lines[k + 1];
    const end = Math.min(l.end ?? l.t + 4, next ? next.t : Infinity, l.t + 1.5 + 0.6 * words);
    for (let i = Math.max(0, Math.round(l.t / hop)); i < Math.min(n, Math.round(end / hop)); i++) adlibMask[i] = 1;
  });
  const lo = analysis.range?.low != null ? analysis.range.low + shift : 55;
  const hi = analysis.range?.high != null ? analysis.range.high + shift : 76;
  return {
    n, hop, shift, tune,
    duration: analysis.duration,
    refMidi, refConf, refRms, target, noteIdx, notes, lines, hasLyrics, adlibMask,
    beats: analysis.beats || [],
    key: analysis.key,
    keyAlternatives: analysis.key_alternatives || [],
    keyChanges: analysis.key_changes || [],
    tempo: analysis.tempo,
    range: { lo, hi },
    lyricsSource: analysis.lyrics?.source || null,
  };
}

export function lineAt(song, t) {
  const lines = song.lines;
  let lo = 0, hi = lines.length - 1, ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (lines[mid].t <= t) { ans = mid; lo = mid + 1; } else hi = mid - 1;
  }
  return ans;
}

export function noteAt(song, t) {
  const i = Math.round(t / song.hop);
  if (i < 0 || i >= song.n) return null;
  const k = song.noteIdx[i];
  return k >= 0 ? song.notes[k] : null;
}

export function nextNoteAfter(song, t) {
  const notes = song.notes;
  let lo = 0, hi = notes.length - 1, ans = null;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (notes[mid].s > t) { ans = notes[mid]; hi = mid - 1; } else lo = mid + 1;
  }
  return ans;
}
