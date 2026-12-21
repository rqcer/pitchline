// Backend API client.

async function request(method, url, body, isForm = false) {
  const opts = { method, headers: { 'X-Pitchline': '1' } };
  if (body !== undefined) {
    if (isForm) opts.body = body;
    else {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
  }
  const res = await fetch(url, opts);
  let data = null;
  try { data = await res.json(); } catch { data = null; }
  if (!res.ok) {
    const err = new Error((data && data.detail) || `${res.status} ${res.statusText}`);
    err.status = res.status;
    throw err;
  }
  return data;
}

export const api = {
  health: () => request('GET', '/api/health'),
  prepareModels: () => request('POST', '/api/models/prepare', {}),
  settings: () => request('GET', '/api/settings'),
  saveSettings: (s) => request('PUT', '/api/settings', s),
  songs: () => request('GET', '/api/songs'),
  song: (id) => request('GET', `/api/songs/${id}`),
  deleteSong: (id) => request('DELETE', `/api/songs/${id}`),
  reanalyze: (id) => request('POST', `/api/songs/${id}/reanalyze`, {}),
  setLyrics: (id, lrc, offset = 0) => request('PUT', `/api/songs/${id}/lyrics`, { lrc, offset }),
  fixWord: (id, body) => request('PUT', `/api/songs/${id}/wordfix`, body),
  upload: (file, meta = {}) => {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('meta', JSON.stringify(meta));
    return request('POST', '/api/songs/upload', fd, true);
  },
  addLocal: (path, meta = {}) => request('POST', '/api/songs/local', { path, meta }),
  searchYouTube: (q) => request('POST', '/api/youtube/search', { q }),
  addYouTube: (url, meta = {}) => request('POST', '/api/songs/youtube', { url, meta }),
  jobs: () => request('GET', '/api/jobs'),
  cancelJob: (id) => request('DELETE', `/api/jobs/${id}`),
  saveTake: (take) => request('POST', '/api/takes', take),
  takes: (songId) => request('GET', `/api/songs/${songId}/takes`),
  take: (songId, takeId) => request('GET', `/api/takes/${songId}/${takeId}`),
  held: (songId, takeId) => request('GET', `/api/held?song=${songId}&take=${takeId}`), // held-note fit, breath link, coach line
  deleteTake: (songId, takeId) => request('DELETE', `/api/takes/${songId}/${takeId}`),
  updateTake: (songId, takeId, patch) => request('PUT', `/api/takes/${songId}/${takeId}`, patch),
  takeVoice: (songId, takeId, wav, offset, speed) => request('POST', `/api/takes/${songId}/${takeId}/voice?offset=${offset}&speed=${speed}`, wav, true),
  takeVoiceStatus: (songId, takeId) => request('GET', `/api/takes/${songId}/${takeId}/voice`),
  recentTakes: (limit = 40) => request('GET', `/api/takes/recent?limit=${limit}`),
  tuneTake: (songId, takeId, q = '') => request('POST', `/api/takes/${songId}/${takeId}/tuned${q}`),
  tunedStatus: (songId, takeId, q = '') => request('GET', `/api/takes/${songId}/${takeId}/tuned${q}`),
  songBest: (songId) => request('GET', `/api/songs/${songId}/best`),
  buildBest: (songId, shift) => request('POST', `/api/songs/${songId}/best?shift=${shift}`, {}),
  bests: () => request('GET', '/api/best'),
  guideTake: (songId) => request('GET', `/api/songs/${songId}/guide-take`),
  profile: () => request('GET', '/api/profile'),
  high: () => request('GET', '/api/high'), // pitch strip, shift area, per-song key ladders, the weekly passaggio song
  drills: () => request('GET', '/api/drills'),
  saveDrill: (session) => request('POST', '/api/drills', session),
  spots: (limit = 5) => request('GET', `/api/spots?limit=${limit}`),
  spotResult: (id, passed) => request('POST', `/api/spots/${id}/result`, { passed }),
  voiceload: () => request('GET', '/api/voiceload'),
  logVoice: (source, seconds) => request('POST', '/api/voiceload', { source, seconds }),
  // For leaving the page: a keepalive fetch outlives pagehide and, unlike sendBeacon, can carry the
  // X-Pitchline header the engine requires, so no unauthenticated beacon route is needed.
  logVoiceLeaving: (source, seconds) => fetch('/api/voiceload', {
    method: 'POST', keepalive: true,
    headers: { 'X-Pitchline': '1', 'Content-Type': 'application/json' },
    body: JSON.stringify({ source, seconds }),
  }).catch(() => {}),
  setGoal: (minutes) => request('POST', '/api/voiceload', { goal_min: minutes }),
  skillchecks: (trials = false) => request('GET', `/api/skillcheck${trials ? '?trials=true' : ''}`),
  skillcheck: (id) => request('GET', `/api/skillcheck/${id}`),
  saveSkillcheck: (check) => request('POST', '/api/skillcheck', check),
  libraryStatus: () => request('GET', '/api/library/status'),
  scanLibrary: () => request('POST', '/api/library/scan', {}),
  spotifyStatus: () => request('GET', '/api/spotify/status'),
  spotifyLogin: (external) => request('POST', '/api/spotify/login', { external }),
  spotifyLogout: () => request('POST', '/api/spotify/logout', {}),
  spotifyLiked: (refresh = false) => request('GET', `/api/spotify/liked${refresh ? '?refresh=true' : ''}`),
  spotifyTop: (range = 'medium_term') => request('GET', `/api/spotify/top?time_range=${range}`),
  spotifySearch: (q) => request('GET', `/api/spotify/search?q=${encodeURIComponent(q)}`),
  lyrics: (t) => {
    const q = new URLSearchParams({ title: t.title || '', artist: (t.artists || [])[0] || '', album: t.album || '' });
    if (t.duration) q.set('duration', String(Math.round(t.duration)));
    return request('GET', `/api/lyrics?${q}`);
  },
};
