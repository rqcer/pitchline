// Library: your analysed songs + Spotify Liked Songs / Top Tracks with one-click preparation.

import { api } from '../api.js';
import { app, addFiles, addPaths, navigate, onAppChange, refreshSongs, refreshSpotify } from '../main.js';
import { fmtTime } from '../music.js';
import { clear, coverFor, h, icon, isDesktop, modal, openExternal, popMenu, toast, youtubeButton, youtubeSearchUrl } from '../ui.js';
import { practiceStrip } from './progress.js';
import { spareChip } from '../highnotes.js';
import { shouldShowWhatsNew, WHATSNEW_ITEMS, WHATSNEW_KEY, WHATSNEW_VERSION } from '../whatsnew.js';
import { importYouTube } from './youtube.js';
import { sessionEntry } from './session.js';

export const name = 'library';

const TABS = [
  { id: 'songs', label: 'My songs' },
  { id: 'spotify', label: 'Liked on Spotify' },
  { id: 'top', label: 'Top tracks' },
];

export async function mount(root, [tabParam]) {
  let tab = TABS.some((t) => t.id === tabParam) ? tabParam : 'songs';
  let query = '';
  let spotifyTracks = null;
  let spotifyError = null;
  let loadingSpotify = false;
  let libStatus = null;   // music-folder scan: matches Spotify songs to files you own
  let scanTimer = null;
  const scanLine = h('div', { class: 'scan-line' });

  const fileInput = h('input', { type: 'file', accept: 'audio/*,.mp3,.m4a,.flac,.wav,.ogg,.opus,.aiff', multiple: true, style: { display: 'none' } });
  let pendingMeta = null;
  fileInput.addEventListener('change', async () => {
    const meta = pendingMeta;
    pendingMeta = null;
    if (fileInput.files.length) await addFiles(fileInput.files, meta);
    fileInput.value = '';
    if (meta) loadSpotify(false);
  });
  const chooseFile = async (meta = null) => {
    if (isDesktop()) {
      // Native dialog: the file stays where it is (no copy).
      const paths = await window.pitchlineDesktop.chooseFiles();
      if (paths?.length) {
        await addPaths(meta ? paths.slice(0, 1) : paths, meta);
        if (meta) loadSpotify(false);
      }
      return;
    }
    pendingMeta = meta;
    fileInput.click();
  };

  const search = h('input', { class: 'search', type: 'search', placeholder: 'Search songs', oninput: (e) => { query = e.target.value.toLowerCase(); render(); } });
  function fromYouTube(track = null) {
    importYouTube(track, () => {
      if (!track) {
        query = search.value = '';
        tab = 'songs';
        history.replaceState(null, '', '#/library/songs');
        renderTabs();
        render();
      }
      refreshSongs();
    });
  }
  const header = h('header', { class: 'page-head' },
    h('div', {},
      h('h1', {}, 'Library'),
      h('p', { class: 'sub' }, 'Pick a song to practise or add a new recording.')),
    h('div', { class: 'head-actions' },
      h('label', { class: 'search-wrap' }, icon('search', 16), search),
      h('button', { class: 'btn', onclick: () => fromYouTube(), title: 'Search YouTube or paste a link' }, icon('youtube', 18), 'YouTube'),
      h('button', { class: 'btn primary', onclick: () => chooseFile() }, icon('plus', 16), 'Add songs'),
      fileInput));
  const tabsEl = h('div', { class: 'tabs' });
  const body = h('div', { class: 'lib-body' });
  const nextStrip = practiceStrip();
  root.append(header, tabsEl, body);
  header.after(sessionEntry()); // today's session, at the top

  function renderTabs() {
    clear(tabsEl).append(...TABS.map((t) => h('button', {
      class: `tab ${t.id === tab ? 'active' : ''}`,
      onclick: () => { tab = t.id; history.replaceState(null, '', `#/library/${t.id}`); renderTabs(); render(); if (t.id !== 'songs') loadSpotify(false); },
    }, t.label, t.id === 'songs' && app.songs.length ? h('span', { class: 'count' }, app.songs.length) : null)));
  }

  async function loadSpotify(refresh) {
    if (tab === 'songs') return;
    const sp = app.spotify || await refreshSpotify();
    if (!sp.connected) { render(); return; }
    loadingSpotify = true;
    spotifyError = null;
    render();
    try {
      const data = tab === 'spotify' ? await api.spotifyLiked(refresh) : await api.spotifyTop();
      spotifyTracks = data.tracks;
      if (data.library) { libStatus = data.library; watchScan(); }
      if (data.auto_queued) {
        toast(`Preparing ${data.auto_queued} liked song${data.auto_queued > 1 ? 's' : ''} found in your music folder.`, 'success', 5000);
        refreshSongs();
      }
    } catch (e) {
      spotifyError = e.message;
      spotifyTracks = null;
    }
    loadingSpotify = false;
    render();
  }

  function renderScanLine() {
    clear(scanLine);
    if (libStatus?.scanning) {
      scanLine.append(h('div', { class: 'spinner sm' }), h('span', { class: 'dim small' },
        `Looking for these songs in your Music folder… ${libStatus.progress || 0} audio files checked.`,
        libStatus.progress ? '' : ' If macOS asks whether Pitchline may read the folder, answer that to continue.'));
    } else if (libStatus?.error) {
      scanLine.append(h('span', { class: 'error-text small' }, libStatus.error));
    }
  }

  function watchScan() {
    clearTimeout(scanTimer);
    renderScanLine();
    if (!libStatus?.scanning) return;
    scanTimer = setTimeout(async () => {
      try { libStatus = await api.libraryStatus(); } catch { return; }
      if (libStatus.scanning) watchScan();
      else { renderScanLine(); loadSpotify(false); }  // scan finished: refresh the matches
    }, 2000);
  }

  function matchesQuery(s) {
    if (!query) return true;
    return `${s.title} ${(s.artists || []).join(' ')} ${s.album || ''}`.toLowerCase().includes(query);
  }

  function render() {
    clear(body);
    if (tab === 'songs') renderSongs();
    else renderSpotify();
  }

  function renderSongs() {
    const songs = app.songs.filter(matchesQuery);
    if (!app.songs.length) {
      body.append(h('div', { class: 'empty onboarding' },
        h('div', { class: 'empty-art' }, icon('sing', 44)),
        h('h2', {}, 'Add your first song'),
        h('p', {}, 'Drop an audio file here or import a recording from YouTube. Pitchline separates the vocals, maps the melody and looks for synced lyrics.'),
        h('div', { class: 'row gap' },
          h('button', { class: 'btn primary lg', onclick: () => chooseFile() }, icon('upload', 18), 'Choose audio file'),
          h('button', { class: 'btn lg', onclick: () => fromYouTube() }, icon('youtube', 18), 'Import from YouTube')),
        h('button', { class: 'btn ghost', onclick: () => { tab = 'spotify'; renderTabs(); render(); loadSpotify(false); } }, icon('spotify', 18), 'Use my Spotify likes')));
      return;
    }
    whatsNewCard();
    if (!songs.length) { body.append(h('div', { class: 'empty small' }, 'No songs match your search.')); return; }
    // A better analysis is available for older songs: update them all at once. Songs stay singable
    // while they update; each one switches over when its new analysis is ready.
    const stale = app.songs.filter((s) => s.needs_reanalysis);
    if (stale.length >= 2) {
      body.append(h('div', { class: 'card update-banner' },
        h('div', { class: 'grow' }, h('div', { class: 'strong' }, `Improved analysis for ${stale.length} songs`),
          h('div', { class: 'dim small' }, 'A cleaner vocal split (Mel-Band RoFormer) and lyrics timed on more of the words. About a minute per song; you can keep singing meanwhile.')),
        h('button', { class: 'btn primary', onclick: async (e) => {
          e.currentTarget.disabled = true;
          for (const s of stale) { try { await api.reanalyze(s.id); } catch (err) { toast(err.message, 'error'); } }
          refreshSongs();
        } }, icon('refresh', 14), 'Update all')));
    }
    if (!query) body.append(nextStrip);
    const grid = h('div', { class: 'song-grid' });
    for (const s of songs) grid.append(songCard(s));
    body.append(grid);
  }

  // Calm one-time card for features added since the user last looked; dismissal is remembered per version.
  function whatsNewCard() {
    let seen = null;
    try { seen = localStorage.getItem(WHATSNEW_KEY); } catch { /* storage unavailable: show it */ }
    if (!shouldShowWhatsNew(seen)) return;
    const card = h('div', { class: 'card whatsnew' },
      h('div', { class: 'grow' }, h('div', { class: 'strong' }, 'New since you last practised'),
        h('ul', { class: 'whatsnew-list dim small' },
          ...WHATSNEW_ITEMS.map(([lead, rest]) => h('li', {}, h('span', { class: 'strong' }, lead), rest)))),
      h('button', { class: 'btn', onclick: () => {
        try { localStorage.setItem(WHATSNEW_KEY, WHATSNEW_VERSION); } catch { /* ignore */ }
        card.remove();
      } }, 'Got it'));
    body.append(card);
  }

  // The key ladder per song (highnotes.py): "N semitones to spare" and a quiet "step ready" tag.
  let ladders = null;
  api.high().then((hp) => { ladders = hp?.songs || null; if (tab === 'songs') render(); }).catch(() => {});

  function songCard(s) {
    const ready = s.status === 'ready';
    const busy = s.status === 'queued' || s.status === 'processing';
    const job = s.job;
    const upd = s.update_job;
    const card = h('div', { class: `song-card ${ready ? 'ready' : ''} ${s.status}`, tabindex: ready ? 0 : -1,
      onclick: (e) => { if (ready && !e.target.closest('button')) navigate(`#/sing/${s.id}`); },
      onkeydown: (e) => { if (ready && e.key === 'Enter' && e.target === e.currentTarget) navigate(`#/sing/${s.id}`); } },
    h('div', { class: 'card-art' }, coverFor(s, 168),
      ready ? h('div', { class: 'play-hover' }, icon('play', 28)) : null),
    h('div', { class: 'card-meta' },
      h('div', { class: 'card-title', title: s.title }, s.title),
      h('div', { class: 'card-artist' }, (s.artists || []).join(', ') || 'Unknown artist')),
    h('div', { class: 'card-tags' },
      ready && s.key ? h('span', { class: 'tag' }, s.key) : null,
      ready && s.tempo ? h('span', { class: 'tag' }, `${Math.round(s.tempo)} BPM`) : null,
      ready && s.duration ? h('span', { class: 'tag' }, fmtTime(s.duration)) : null,
      ready && !s.has_lyrics ? h('span', { class: 'tag dim', title: 'No synced lyrics found' }, 'no lyrics') : null,
      ...(ready ? ladderTags(ladders?.[s.id]) : []),
      youtubeButton(s, 'icon-btn sm card-yt')),
    busy ? h('div', { class: 'card-progress' },
      h('div', { class: 'bar' }, h('div', { style: { width: `${Math.round((job?.progress || 0) * 100)}%` } })),
      h('div', { class: 'card-status' }, job?.status === 'queued' ? `Waiting${job.position ? ` (#${job.position})` : ''}` : (job?.label || 'Analysing…'),
        job && s.youtube_id ? h('button', { class: 'icon-btn sm', title: 'Cancel import', 'aria-label': 'Cancel import',
          onclick: async () => {
            try { await api.cancelJob(job.id); refreshSongs(); } catch (e) { toast(e.message, 'error'); }
          } }, icon('x', 15)) : null)) : null,
    s.status === 'error' ? h('div', { class: 'card-error' }, s.error || 'Analysis failed',
      h('button', { class: 'btn sm', onclick: async () => { await api.reanalyze(s.id); refreshSongs(); } }, icon('refresh', 14), 'Retry')) : null,
    s.status === 'cancelled' ? h('div', { class: 'card-error' }, 'Cancelled',
      h('button', { class: 'btn sm', onclick: async () => { await api.reanalyze(s.id); refreshSongs(); } }, 'Analyse')) : null,
    s.needs_reanalysis ? h('div', { class: 'card-status warn' }, 'Improved analysis available',
      h('button', { class: 'btn sm', onclick: async () => { await api.reanalyze(s.id); refreshSongs(); } }, 'Update')) : null,
    upd ? h('div', { class: 'card-progress' },
      h('div', { class: 'bar' }, h('div', { style: { width: `${Math.round((upd.progress || 0) * 100)}%` } })),
      h('div', { class: 'card-status' }, upd.status === 'queued' ? `Update waiting${upd.position ? ` (#${upd.position})` : ''}` : `Updating · ${upd.label || '…'}`)) : null,
    ready && !upd && s.update_error ? h('div', { class: 'card-status warn', title: s.update_error }, 'Update failed; kept the previous analysis',
      h('button', { class: 'btn sm', onclick: async () => { await api.reanalyze(s.id); refreshSongs(); } }, 'Retry')) : null,
    h('button', { class: 'card-delete', title: 'Remove song', onclick: async () => {
      const ok = await modal('Remove this song?', s.youtube_id
        ? `Remove “${s.title}”, its downloaded audio and practice history from Pitchline?`
        : `“${s.title}” and its practice history will be removed from Pitchline. Your original audio file is not touched.`,
        [{ label: 'Cancel', value: false }, { label: 'Remove', value: true, danger: true }]);
      if (ok) { await api.deleteSong(s.id); refreshSongs(); }
    } }, icon('trash', 15)));
    return card;
  }

  function ladderTags(l) {
    const spare = spareChip(l);
    return [spare ? h('span', { class: `tag fit-${spare.kind}`, title: spare.title }, spare.text) : null,
      l?.status === 'offer' ? h('span', { class: 'tag fit-step', title: l.text }, 'Key step ready') : null].filter(Boolean);
  }

  function renderSpotify() {
    const sp = app.spotify;
    if (!sp || !sp.configured) {
      body.append(h('div', { class: 'empty' },
        h('div', { class: 'empty-art spotify' }, icon('spotify', 44)),
        h('h2', {}, 'Connect your Spotify'),
        h('p', {}, 'See your Liked Songs here and prepare them for practice in one click. It takes two minutes to set up a free Spotify developer app.'),
        h('button', { class: 'btn primary lg', onclick: () => navigate('#/settings') }, 'Set up Spotify')));
      return;
    }
    if (!sp.connected) {
      body.append(h('div', { class: 'empty' },
        h('div', { class: 'empty-art spotify' }, icon('spotify', 44)),
        h('h2', {}, 'Connect your Spotify account'),
        sp.error ? h('p', { class: 'error-text' }, sp.error) : null,
        h('button', { class: 'btn primary lg', onclick: connectSpotify }, icon('spotify', 18), 'Connect Spotify')));
      return;
    }
    if (loadingSpotify && !spotifyTracks) {
      body.append(h('div', { class: 'empty small' }, h('div', { class: 'spinner' }), 'Loading your Spotify songs…'));
      return;
    }
    if (spotifyError) {
      body.append(h('div', { class: 'empty small' }, h('p', { class: 'error-text' }, spotifyError),
        h('button', { class: 'btn', onclick: () => loadSpotify(true) }, 'Try again')));
      return;
    }
    const tracks = (spotifyTracks || []).filter(matchesQuery);
    const songById = new Map(app.songs.map((s) => [s.id, s]));
    const matched = tracks.filter((t) => t.local && !songById.has(`sp_${t.id}`));
    const bar = h('div', { class: 'sp-bar' },
      h('div', { class: 'sp-info' }, `${tracks.length} songs`,
        app.settings.music_folders?.length ? h('span', { class: 'dim' }, ` · ${tracks.filter((t) => t.local).length} found in your music folder`) : null),
      h('div', { class: 'row gap' },
        matched.length ? h('button', { class: 'btn primary sm', onclick: async () => {
          for (const t of matched) {
            try { await api.addLocal(t.local.path, { ...t, spotify_id: t.id }); } catch (e) { toast(`${t.title}: ${e.message}`, 'error'); }
          }
          toast(`Preparing ${matched.length} songs in the background.`, 'success');
          refreshSongs();
        } }, icon('sparkle', 14), `Prepare all ${matched.length} found`) : null,
        h('button', { class: 'btn sm', onclick: async () => {
          try { libStatus = await api.scanLibrary(); } catch (e) { toast(e.message, 'error'); return; }
          if (libStatus.scanning) watchScan(); else loadSpotify(false);
        } }, icon('folder', 14), 'Rescan music folder'),
        h('button', { class: 'btn sm ghost', onclick: () => loadSpotify(true) }, icon('refresh', 14), 'Refresh')));
    const list = h('div', { class: 'track-list' });
    for (const t of tracks.slice(0, 600)) {
      const song = songById.get(`sp_${t.id}`);
      list.append(trackRow(t, song));
    }
    renderScanLine();
    body.append(bar, scanLine, list);
    if (!tracks.length) body.append(h('div', { class: 'empty small' }, 'No songs here yet.'));
  }

  function trackRow(t, song) {
    const canImport = !song || song.status === 'error' || song.status === 'cancelled';
    let action;
    if (song?.status === 'ready') {
      action = h('button', { class: 'btn primary sm', onclick: () => navigate(`#/sing/${song.id}`) }, icon('play', 14), 'Sing');
    } else if (song && (song.status === 'queued' || song.status === 'processing')) {
      action = h('div', { class: 'row-progress' },
        h('div', { class: 'bar' }, h('div', { style: { width: `${Math.round((song.job?.progress || 0) * 100)}%` } })),
        h('span', {}, song.job?.label || 'Queued'));
    } else if (t.local) {
      action = h('button', { class: 'btn sm', title: t.local.path, onclick: async () => {
        try {
          await api.addLocal(t.local.path, { ...t, spotify_id: t.id });
          toast(`Preparing “${t.title}”.`, 'success');
          refreshSongs();
        } catch (e) { toast(e.message, 'error'); }
      } }, icon('sparkle', 14), 'Prepare');
    } else {
      action = h('button', { class: 'btn sm ghost', title: 'Choose audio for this song', 'aria-haspopup': 'menu',
        onclick: (e) => popMenu(e.currentTarget, [
          { label: 'Import from YouTube', icon: 'youtube', onclick: () => fromYouTube(t) },
          { label: 'Choose audio file', icon: 'upload', onclick: () => chooseFile({ ...t, spotify_id: t.id }) },
        ]) }, icon('plus', 14), 'Add audio');
    }
    return h('div', { class: 'track-row' },
      coverFor(t, 44),
      h('div', { class: 'track-meta' },
        h('div', { class: 'track-title' }, t.title, t.explicit ? h('span', { class: 'explicit' }, 'E') : null),
        h('div', { class: 'track-artist' }, t.artists.join(', '), t.album ? h('span', { class: 'dim' }, ` · ${t.album}`) : null)),
      h('div', { class: 'track-status' },
        song?.status === 'ready' ? h('span', { class: 'pill good' }, icon('check', 12), 'Ready') :
          t.local ? h('span', { class: 'pill', title: t.local.path }, icon('folder', 12), 'In your music') :
            h('span', { class: 'pill dim' }, 'Needs audio')),
      h('div', { class: 'track-dur' }, fmtTime(t.duration)),
      h('div', { class: 'track-action' }, lyricsButton(t), youtubeButton(t, 'icon-btn sm', canImport ? () => fromYouTube(t) : null), action));
  }

  function lyricsButton(t) {
    return h('button', { class: 'icon-btn sm', title: 'Lyrics', 'aria-label': 'Lyrics',
      onclick: (e) => { e.stopPropagation(); showLyrics(t); } }, icon('lyrics', 16));
  }

  async function showLyrics(t) {
    const view = h('div', { class: 'lyrics-view' }, h('div', { class: 'lyrics-loading dim' }, h('div', { class: 'spinner sm' }), 'Looking up the lyrics…'));
    const note = h('div', { class: 'lyrics-note dim small' });
    const choice = modal(`${t.title} · ${(t.artists || []).join(', ')}`, h('div', {}, view, note), [
      { label: 'Instrumental on YouTube', value: 'yt' },
      { label: 'Close', value: null, primary: true },
    ]);
    api.lyrics(t).then((r) => {
      clear(view);
      if (!r.found) {
        view.append(h('p', { class: 'dim' }, 'No lyrics found for this song on LRCLIB.net.'));
        return;
      }
      for (const line of r.lines) view.append(line ? h('p', {}, line) : h('p', { class: 'gap' }));
      note.textContent = r.synced
        ? 'From LRCLIB.net. These lyrics are timed, so they scroll with the music once the song is in Pitchline.'
        : 'From LRCLIB.net.';
    }).catch((e) => { clear(view).append(h('p', { class: 'error-text' }, e.message)); });
    if (await choice === 'yt') openExternal(youtubeSearchUrl(t.title, t.artists, 'instrumental'));
  }

  async function connectSpotify() {
    try {
      const { url } = await api.spotifyLogin(isDesktop());
      if (isDesktop()) {
        window.pitchlineDesktop.openExternal(url);
        toast('Finish signing in to Spotify in your browser, then come back here.', 'info', 7000);
        const started = Date.now();
        const check = async () => {
          const s = await refreshSpotify();
          if (s.connected) { toast('Spotify connected!', 'success'); loadSpotify(false); return; }
          if (Date.now() - started < 5 * 60 * 1000) setTimeout(check, 2000);
        };
        setTimeout(check, 2000);
      } else {
        location.href = url;
      }
    } catch (e) {
      toast(e.message, 'error', 6000);
    }
  }

  renderTabs();
  render();
  if (tab !== 'songs') loadSpotify(false);
  // Re-render only when something visible changed (avoids flicker while polling).
  let sig = '';
  const off = onAppChange(() => {
    const next = app.songs.map((s) => `${s.id}:${s.status}:${Math.round((s.job?.progress || 0) * 100)}:${s.job?.stage || ''}`
      + `:${s.update_job ? `${s.update_job.status}${Math.round((s.update_job.progress || 0) * 100)}${s.update_job.stage}` : ''}:${s.needs_reanalysis ? 1 : 0}:${s.update_error ? 1 : 0}`).join('|')
      + `#${app.spotify?.connected}`;
    if (next === sig) return;
    sig = next;
    renderTabs();
    if (tab === 'songs' || spotifyTracks || !app.spotify?.connected) render();
  });
  return () => { off(); clearTimeout(scanTimer); };
}
