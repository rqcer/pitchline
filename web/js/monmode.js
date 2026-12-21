// Pure logic for the practice screen's "Hear yourself through" choice (the DOM lives in views/practice.js).

// The browser and the engine run on the same computer, and the engine's native monitor exists only on macOS.
// Generous on purpose: any of the three signals naming a Mac counts, so a Mac never loses Mac's jack.
export const ON_MAC = typeof navigator === 'object' && navigator !== null
  && [navigator.userAgentData?.platform, navigator.platform, navigator.userAgent].some((s) => /mac/i.test(s || ''));

// 'jack': headphones in the mic's own jack (no delay; Pitchline adds only an echo).
// 'mac': the engine's native monitor through the Mac's headphone jack. The old Web Audio 'app' choice was
// too late to sing with, so a saved 'app' (or 'native') becomes 'mac'. Off a Mac (Windows), it's always 'jack'.
export function normMonMode(saved, onMac = ON_MAC) {
  return onMac && (saved === 'mac' || saved === 'app' || saved === 'native') ? 'mac' : 'jack';
}

export const SPEAKERS_MSG = 'Plug your headphones into the Mac’s headphone jack';
export const SILENT_MSG = 'No mic signal: check the mic and Pitchline’s microphone permission';

// Mac's jack mode moves Pitchline's music to the built-in output; the output you had before ({id, label}) is
// put back when you switch to the mic's jack. It's kept in storage, not just in the practice screen, so the
// switch back still restores it after you've left the screen and come back (each visit finds the music
// already on the built-in output, so it can't learn the old one again).
export const PREV_OUT_KEY = 'pitchline.prevOutput';
export function rememberOutput(store, prev) {
  try { store.setItem(PREV_OUT_KEY, JSON.stringify({ id: prev?.id || null, label: prev?.label || null })); } catch { /* storage unavailable */ }
}
// The remembered output, once (it's forgotten as it's read), or null.
export function takeOutput(store) {
  let prev = null;
  try {
    const raw = store.getItem(PREV_OUT_KEY);
    store.removeItem(PREV_OUT_KEY);
    prev = JSON.parse(raw || 'null');
  } catch { prev = null; }
  return prev && typeof prev === 'object' ? { id: typeof prev.id === 'string' ? prev.id : null, label: typeof prev.label === 'string' ? prev.label : null } : null;
}
export function forgetOutput(store) {
  try { store.removeItem(PREV_OUT_KEY); } catch { /* storage unavailable */ }
}

// Why the native monitor couldn't start, in words for the card.
export function startFailure(err) {
  if (err?.state?.code === 'speakers' || err?.state?.not_ready?.code === 'speakers') return SPEAKERS_MSG;
  return err?.message || 'The monitor couldn’t start';
}

// One poll of watchMonitor. `mem` carries what we've seen: since when the input has been silent, and how
// many polls in a row the underrun count rose. Returns the new mem and what to tell the singer.
export function watchStep(mem, state, now, { silentMs = 5000, climbs = 3 } = {}) {
  const m = { quietSince: mem?.quietSince ?? null, lastUnder: mem?.lastUnder ?? null, climbs: mem?.climbs ?? 0 };
  if (state && !state.running && state.code) return { mem: m, lost: true, silent: false, struggling: false };
  const peak = state?.status?.input_peak_db;
  if (typeof peak === 'number' && peak < -90) m.quietSince ??= now; else m.quietSince = null;
  const u = state?.status?.underruns;
  if (typeof u === 'number') {
    m.climbs = m.lastUnder != null && u > m.lastUnder ? m.climbs + 1 : 0;
    m.lastUnder = u;
  }
  const frames = state?.settings?.frames ?? 32;
  return {
    mem: m, lost: false,
    silent: m.quietSince != null && now - m.quietSince >= silentMs,
    struggling: m.climbs >= climbs && frames < 64,
  };
}
