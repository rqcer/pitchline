// App shell: sidebar, router, shared state, drag-and-drop, background job polling.

import { api } from './api.js';
import { AudioEngine } from './audio/engine.js';
import { findOutput } from './audio/devices.js';
import { clear, h, icon, toast } from './ui.js';
import * as libraryView from './views/library.js';
import * as practiceView from './views/practice.js';
import * as resultsView from './views/results.js';
import * as historyView from './views/history.js';
import * as profileView from './views/profile.js';
import * as coachView from './views/coach.js';
import * as skillcheckView from './views/skillcheck.js';
import * as settingsView from './views/settings.js';
import * as sessionView from './views/session.js';

export const app = {
  settings: {},
  health: {},
  songs: [],
  jobs: [],
  spotify: null,
  engine: new AudioEngine(),
  lastResult: null,
  listeners: new Set(),
  micDeviceId: localStorage.getItem('pitchline.mic') || null,
};

export function onAppChange(fn) {
  app.listeners.add(fn);
  return () => app.listeners.delete(fn);
}

function emit() {
  for (const fn of app.listeners) {
    try { fn(app); } catch (e) { console.error(e); }
  }
}

export async function refreshSongs() {
  try {
    const [{ songs }, { jobs }] = await Promise.all([api.songs(), api.jobs()]);
    app.songs = songs;
    app.jobs = jobs;
    emit();
    renderJobsBadge();
  } catch (e) {
    console.warn('refresh failed', e);
  }
}

export async function refreshSettings() {
  app.settings = await api.settings();
  emit();
  return app.settings;
}

// ---- audio output (headphones/speakers Pitchline plays through) -------------------------------
// Apply the saved output. With `announce`, say so when it disconnects or comes back.
export async function applyOutputDevice({ announce = false } = {}) {
  const s = app.settings || {};
  const wanted = !!(s.output_device_id || s.output_device_label);
  const dev = wanted ? await findOutput(s.output_device_id, s.output_device_label) : null;
  const was = app.outputDevice;
  app.outputDevice = dev;
  await app.engine.setOutputDevice(dev ? dev.deviceId : '');
  if (announce && wanted) {
    if (!dev && was) toast(`${s.output_device_label || 'Your chosen output'} isn’t connected. Playing through your Mac’s default output.`, 'warn', 6000);
    else if (dev && !was) toast(`Playing through ${dev.label} again.`, 'info');
  }
  emit();
  return dev;
}

// Save a new output choice (null = the Mac's default) and switch to it.
export async function chooseOutput(dev) {
  const patch = { output_device_id: dev ? dev.deviceId : null, output_device_label: dev ? dev.label : null };
  const recalibrate = app.settings?.latency_ms != null;  // a calibration measured the old output
  if (recalibrate) patch.latency_ms = null;
  app.settings = await api.saveSettings(patch);
  await applyOutputDevice();
  emit();
  return { recalibrate };
}

export async function refreshSpotify() {
  try {
    app.spotify = await api.spotifyStatus();
  } catch (e) {
    app.spotify = { configured: false, connected: false, error: e.message };
  }
  emit();
  renderSpotifyBadge();
  return app.spotify;
}

export function navigate(hash) {
  if (location.hash === hash) route();
  else location.hash = hash;
}

// Upload one or more dropped/chosen files.
export async function addFiles(files, meta = null) {
  const list = [...files].filter((f) => /\.(mp3|m4a|aac|flac|wav|aiff?|ogg|opus|alac|mp4|webm)$/i.test(f.name));
  if (!list.length) {
    toast('Drop an audio file (mp3, m4a, flac, wav, ogg…).', 'warn');
    return [];
  }
  const added = [];
  for (const f of list) {
    try {
      toast(`Adding “${f.name}”…`);
      const res = await api.upload(f, meta && list.length === 1 ? meta : {});
      added.push(res.song);
    } catch (e) {
      toast(`Couldn’t add ${f.name}: ${e.message}`, 'error', 6000);
    }
  }
  await refreshSongs();
  if (added.length) toast(`Analysing ${added.length === 1 ? `“${added[0].title}”` : `${added.length} songs`}. This takes about a minute per song.`, 'success', 5000);
  return added;
}

// Add files by path (desktop app: native file dialog / File > Add Songs). Files stay where they are.
export async function addPaths(paths, meta = null) {
  const added = [];
  for (const p of paths) {
    try {
      const res = await api.addLocal(p, meta && paths.length === 1 ? meta : {});
      added.push(res.song);
    } catch (e) {
      toast(`Couldn’t add ${p.split('/').pop()}: ${e.message}`, 'error', 6000);
    }
  }
  await refreshSongs();
  if (added.length) toast(`Analysing ${added.length === 1 ? `“${added[0].title}”` : `${added.length} songs`}. This takes about a minute per song.`, 'success', 5000);
  return added;
}

// ---- layout -----------------------------------------------------------------------------------
const NAV = [
  { hash: '#/library', label: 'Library', icon: 'library' },
  { hash: '#/profile', label: 'Profile', icon: 'mic' },
  { hash: '#/coach', label: 'Coach', icon: 'sparkle' },
  { hash: '#/history', label: 'Progress', icon: 'history' },
  { hash: '#/settings', label: 'Settings', icon: 'settings' },
];

function buildShell() {
  const root = document.getElementById('app');
  clear(root);
  const nav = h('nav', { class: 'nav' },
    NAV.map((n) => h('a', { href: n.hash, class: 'nav-item', 'data-hash': n.hash }, icon(n.icon, 18), h('span', {}, n.label))));
  const sidebar = h('aside', { class: 'sidebar' },
    h('div', { class: 'brand' },
      h('div', { class: 'brand-mark' }, h('span'), h('span'), h('span'), h('span')),
      h('div', { class: 'brand-name' }, 'Pitchline')),
    nav,
    h('div', { class: 'sidebar-spacer' }),
    h('div', { id: 'jobs-badge', class: 'jobs-badge hidden' }),
    h('div', { id: 'spotify-badge', class: 'spotify-badge' }));
  const main = h('main', { id: 'view', class: 'view' });
  const drop = h('div', { id: 'drop', class: 'drop-overlay' },
    h('div', { class: 'drop-card' }, icon('upload', 40), h('div', { class: 'drop-title' }, 'Drop songs to add them'),
      h('div', { class: 'drop-sub' }, 'Pitchline splits the vocals, finds the melody, key and lyrics.')));
  root.append(h('div', { class: 'titlebar-drag' }), sidebar, main, drop);
  setupDragDrop(drop);
}

function setupDragDrop(overlay) {
  let depth = 0;
  window.addEventListener('dragenter', (e) => {
    if (!e.dataTransfer?.types?.includes('Files')) return;
    e.preventDefault();
    depth++;
    overlay.classList.add('show');
  });
  window.addEventListener('dragleave', () => {
    depth = Math.max(0, depth - 1);
    if (!depth) overlay.classList.remove('show');
  });
  window.addEventListener('dragover', (e) => { if (e.dataTransfer?.types?.includes('Files')) e.preventDefault(); });
  window.addEventListener('drop', (e) => {
    if (!e.dataTransfer?.files?.length) return;
    e.preventDefault();
    depth = 0;
    overlay.classList.remove('show');
    addFiles(e.dataTransfer.files);
    if (!location.hash.startsWith('#/library')) navigate('#/library');
  });
}

function renderJobsBadge() {
  const el = document.getElementById('jobs-badge');
  if (!el) return;
  const active = app.jobs.filter((j) => j.status === 'running' || j.status === 'queued');
  if (!active.length) { el.classList.add('hidden'); return; }
  el.classList.remove('hidden');
  const running = active.find((j) => j.status === 'running');
  const song = running && app.songs.find((s) => s.id === running.song_id);
  clear(el).append(
    h('div', { class: 'jobs-title' }, icon('wave', 14), `Analysing ${active.length} song${active.length > 1 ? 's' : ''}`),
    running ? h('div', { class: 'jobs-sub' }, song ? song.title : '', ' · ', running.label) : null,
    running ? h('div', { class: 'bar' }, h('div', { style: { width: `${Math.round(running.progress * 100)}%` } })) : null);
}

function renderSpotifyBadge() {
  const el = document.getElementById('spotify-badge');
  if (!el) return;
  const s = app.spotify;
  clear(el);
  if (s?.connected) {
    el.append(icon('spotify', 16), h('span', {}, s.user?.name || 'Spotify connected'));
    el.classList.add('on');
    el.onclick = () => navigate('#/library/spotify');
  } else {
    el.append(icon('spotify', 16), h('span', {}, 'Connect Spotify'));
    el.classList.remove('on');
    el.onclick = () => navigate(s?.configured ? '#/library/spotify' : '#/settings');
  }
}

// ---- router -----------------------------------------------------------------------------------
let current = null;
let navToken = 0;
const routes = [
  [/^#\/library(?:\/(\w+))?$/, libraryView],
  [/^#\/sing\/([\w-]+)$/, practiceView],
  [/^#\/results\/([\w-]+)(?:\/([a-f0-9]+))?$/, resultsView],
  [/^#\/history$/, historyView],
  [/^#\/profile$/, profileView],
  [/^#\/coach\/check(?:\/([a-f0-9]+))?$/, skillcheckView], // before the Coach's own route, which would take "check"
  [/^#\/coach(?:\/(\w+))?$/, coachView],
  [/^#\/settings$/, settingsView],
  [/^#\/session$/, sessionView], // today's session: the plan, the break and the summary
];

async function route() {
  const hash = location.hash || '#/library';
  let match = null, view = null;
  for (const [re, v] of routes) {
    const m = hash.match(re);
    if (m) { match = m; view = v; break; }
  }
  if (!view) { navigate('#/library'); return; }
  const token = ++navToken;
  if (current?.unmount) {
    const prev = current;
    current = null;
    try { await prev.unmount(); } catch (e) { console.error(e); }
  }
  const container = document.getElementById('view');
  clear(container);
  container.className = `view view-${view.name || 'x'}`;
  document.body.dataset.view = view.name || '';
  for (const a of document.querySelectorAll('.nav-item')) {
    a.classList.toggle('active', hash.startsWith(a.dataset.hash));
  }
  // Each view renders into its own root, so a view that finishes loading after you've left
  // writes into a detached element instead of the current page.
  const viewRoot = h('div', { class: 'view-root' });
  container.append(viewRoot);
  try {
    const unmount = await view.mount(viewRoot, match.slice(1));
    if (token !== navToken) {
      // The user navigated elsewhere while this view was still loading: tear it down.
      try { await unmount?.(); } catch (e) { console.error(e); }
      return;
    }
    current = { unmount };
  } catch (e) {
    if (token !== navToken) return;
    console.error(e);
    // fetch() rejects with a TypeError when the engine can't be reached (stopped or restarting): say so
    // plainly and offer a retry, instead of "Something went wrong / Failed to fetch" (review6).
    if (e instanceof TypeError && /failed to fetch|networkerror|load failed/i.test(e.message)) {
      viewRoot.append(h('div', { class: 'empty' }, h('h2', {}, 'Can’t reach Pitchline’s engine'),
        h('p', {}, 'It may be restarting. Give it a moment, then try again.'),
        h('div', { class: 'row' }, h('button', { class: 'btn primary', onclick: () => route() }, 'Try again'))));
      return;
    }
    viewRoot.append(h('div', { class: 'empty' }, h('h2', {}, 'Something went wrong'), h('p', {}, e.message)));
  }
}

async function boot() {
  if (window.pitchlineDesktop) document.documentElement.classList.add('desktop');
  buildShell();
  try {
    app.health = await api.health();
  } catch (e) {
    document.getElementById('view').append(h('div', { class: 'empty' }, h('h2', {}, 'Pitchline’s engine isn’t running'), h('p', {}, e.message)));
    return;
  }
  await Promise.all([refreshSettings(), refreshSongs()]);
  sessionView.initSessionBar(); // today's session: the sidebar bar, and outcomes from the pages' saves
  applyOutputDevice();
  navigator.mediaDevices?.addEventListener?.('devicechange', () => applyOutputDevice({ announce: true }));
  refreshSpotify();
  window.addEventListener('hashchange', route);
  if (window.pitchlineDesktop?.onAddPaths) {
    window.pitchlineDesktop.onAddPaths((paths) => {
      addPaths(paths);
      if (!location.hash.startsWith('#/library')) navigate('#/library');
    });
  }
  await route();
  // Background polling: fast while songs are analysing, slow otherwise.
  const poll = async () => {
    const busy = app.jobs.some((j) => j.status === 'running' || j.status === 'queued');
    await refreshSongs();
    setTimeout(poll, busy ? 1200 : 5000);
  };
  setTimeout(poll, 1500);
  // Refresh Spotify state when coming back from the browser login.
  window.addEventListener('focus', () => { if (!app.spotify?.connected) refreshSpotify(); });
}

boot();
