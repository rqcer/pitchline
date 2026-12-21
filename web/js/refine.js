// After a take: the engine re-measures your pitch from the recording with a much stronger model
// (backend voice.py), then the take is rescored here with the same scoring code and saved, keeping
// the live line for comparison. Runs app-wide, so leaving the results page doesn't lose it.

import { api } from './api.js';
import { scoreTake } from './scoring.js';

// The refined line must broadly agree with what was heard live (share of frames within half a semitone,
// voice.py align_lag). The user's real takes agree 0.99+; a broken or mismatched recording agreed 0.04 and
// would silently have dropped a take from about 95 to 27, so below this the live line is kept.
export const MIN_AGREEMENT = 0.5;
const disagrees = (refined) => typeof refined?.agreement === 'number' && refined.agreement < MIN_AGREEMENT;

// job: {status: 'uploading'|'queued'|'running'|'done'|'error', progress, live, result, take, onChange}
export function refineTake({ songId, takeId, song, take, result, opts, rec, speed, serialize, extra }) {
  const job = { status: 'uploading', progress: 0, live: result, result: null, take: null, listeners: new Set() };
  const emit = () => job.listeners.forEach((f) => { try { f(job); } catch (e) { console.warn(e); } });
  job.onChange = (f) => { job.listeners.add(f); return () => job.listeners.delete(f); };
  (async () => {
    try {
      await api.takeVoice(songId, takeId, rec.blob, rec.offset, speed);
      let st;
      for (let k = 0; ; k++) {
        await new Promise((r) => setTimeout(r, 600));
        st = await api.takeVoiceStatus(songId, takeId);
        if (k > 1000 || (st.status === 'none' && k > 20)) throw new Error('the engine lost the job');
        job.status = st.status === 'none' ? 'queued' : st.status === 'done' ? 'scoring' : st.status;
        job.progress = st.progress || 0;
        emit();
        if (st.status === 'done' || st.status === 'error') break;
      }
      if (st.status === 'error') throw new Error(st.error || 'refine failed');
      if (disagrees(st.refined)) throw new Error(`the recording didn’t match the live pitch line (${Math.round(st.refined.agreement * 100)}% agreement), so the live line is kept`);
      const refinedTake = applyRefined(song, take, st.refined);
      const r = scoreTake(song, refinedTake, opts);
      if (r.insufficient || r.overall == null) throw new Error('refined line too sparse to score');
      const liveUser = serialize(songId, song, take, result, extra).user;
      await api.updateTake(songId, takeId, { ...serialize(songId, song, refinedTake, r, extra), user_live: liveUser, pitch_source: 'refined' });
      job.result = r;
      job.take = refinedTake;
      job.status = 'done';
    } catch (e) {
      console.warn('precise pitch pass failed', e);
      job.status = 'error';
      job.error = e.message;
    }
    emit();
  })();
  return job;
}

// The take with its pitch line swapped for the refined one: the same frames count as played
// (`sung`) and the live loudness is kept for the dynamics score.
export function applyRefined(song, take, refined) {
  const midi = new Float32Array(song.n).fill(NaN);
  const start = refined?.start || 0;
  (refined?.cents || []).forEach((c, k) => {
    const i = start + k;
    if (i < song.n && take.sung[i] && c > 0) midi[i] = c / 100;
  });
  return { ...take, midi };
}

// A take is worth rescoring when the engine's refined line exists but the page never got to save it
// (the app closed in between). Takes already refined, or with no engine result, are left alone.
export function needsRecovery(stored, status) {
  return !!stored && stored.pitch_source !== 'refined' && status?.status === 'done'
    && Array.isArray(status.refined?.cents) && status.refined.cents.length > 0 && !disagrees(status.refined);
}

// Rescore a stored take with the refined line the engine kept and save it, as refineTake does.
// Resolves true when the take was updated, false when there was nothing to do (never throws).
export async function recoverRefined({ songId, takeId, stored, song, take, opts, extra, serialize }) {
  try {
    if (stored.pitch_source === 'refined') return false;
    const st = await api.takeVoiceStatus(songId, takeId);
    if (!needsRecovery(stored, st)) return false;
    const refinedTake = applyRefined(song, take, st.refined);
    const r = scoreTake(song, refinedTake, opts);
    if (r.insufficient || r.overall == null) return false;
    const liveUser = stored.user_live || stored.user;
    await api.updateTake(songId, takeId, { ...serialize(songId, song, refinedTake, r, extra), user_live: liveUser, pitch_source: 'refined' });
    return true;
  } catch (e) {
    console.warn('recovering the precise pitch failed', e);
    return false;
  }
}
