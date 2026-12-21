// Tiny DOM helpers, icons, toasts and modals.

export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'style' && typeof v === 'object') {
      for (const [sk, sv] of Object.entries(v)) {
        if (sk.startsWith('--')) el.style.setProperty(sk, sv);
        else el.style[sk] = sv;
      }
    }
    else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === 'html') el.innerHTML = v;
    else if (v === true) el.setAttribute(k, '');
    else el.setAttribute(k, v);
  }
  for (const c of children.flat(Infinity)) {
    if (c == null || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

export function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
  return el;
}

const PATHS = {
  play: '<path d="M8 5.5v13a1 1 0 0 0 1.52.85l10.4-6.5a1 1 0 0 0 0-1.7L9.52 4.65A1 1 0 0 0 8 5.5z" fill="currentColor"/>',
  pause: '<rect x="6.5" y="5" width="4" height="14" rx="1.2" fill="currentColor"/><rect x="13.5" y="5" width="4" height="14" rx="1.2" fill="currentColor"/>',
  restart: '<path d="M4 12a8 8 0 1 0 2.4-5.7M4 4v4.5h4.5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
  back5: '<path d="M11 6 5 12l6 6M19 6l-6 6 6 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
  fwd5: '<path d="m13 6 6 6-6 6M5 6l6 6-6 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
  loop: '<path d="M17 2l4 4-4 4M3 11V9a3 3 0 0 1 3-3h15M7 22l-4-4 4-4M21 13v2a3 3 0 0 1-3 3H3" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
  mic: '<rect x="9" y="3" width="6" height="11" rx="3" fill="none" stroke="currentColor" stroke-width="2"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
  micOff: '<path d="M3 3l18 18M9 9v2a3 3 0 0 0 5.1 2.1M15 9.3V6a3 3 0 0 0-5.7-1.3M5 11a7 7 0 0 0 11.5 5.4M19 11a7 7 0 0 1-.6 2.8M12 18v3" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
  library: '<path d="M4 5h4v14H4zM10 5h4v14h-4zM16.5 5.5l3.8-1 3 13.6-3.8 1z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>',
  history: '<path d="M3 12a9 9 0 1 0 3-6.7M3 4v4h4M12 7v5l3 2" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>',
  settings: '<circle cx="12" cy="12" r="3" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z" fill="none" stroke="currentColor" stroke-width="1.6"/>',
  sing: '<path d="M9 18V5l12-2v13" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/><circle cx="6" cy="18" r="3" fill="none" stroke="currentColor" stroke-width="1.8"/><circle cx="18" cy="16" r="3" fill="none" stroke="currentColor" stroke-width="1.8"/>',
  plus: '<path d="M12 5v14M5 12h14" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
  upload: '<path d="M12 16V4M7 9l5-5 5 5M5 20h14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
  search: '<circle cx="11" cy="11" r="7" fill="none" stroke="currentColor" stroke-width="2"/><path d="m20 20-4-4" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
  check: '<path d="M5 12.5 10 17 19 7" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>',
  x: '<path d="M6 6l12 12M18 6 6 18" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
  trash: '<path d="M4 7h16M10 11v6M14 11v6M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M9 7V4h6v3" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>',
  arrowLeft: '<path d="M15 18l-6-6 6-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
  spotify: '<circle cx="12" cy="12" r="10" fill="currentColor"/><path d="M7 9.5c3.5-1 7.5-.7 10.5 1M7.6 12.6c2.8-.8 6-.5 8.5.9M8.3 15.4c2.2-.5 4.5-.3 6.4.7" fill="none" stroke="#0d0f14" stroke-width="1.6" stroke-linecap="round"/>',
  lyrics: '<path d="M4 6h16M4 10h11M4 14h13M4 18h8" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/>',
  youtube: '<rect x="2.5" y="5.5" width="19" height="13" rx="4" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M10 9.3v5.4l4.6-2.7z" fill="currentColor"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>',
  wave: '<path d="M3 12h2M7 8v8M11 5v14M15 9v6M19 7v10M21 12h0" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
  key: '<path d="M9 18V6l10-2v12" fill="none" stroke="currentColor" stroke-width="1.8"/><circle cx="6.5" cy="18" r="2.5" fill="currentColor"/><circle cx="16.5" cy="16" r="2.5" fill="currentColor"/>',
  speed: '<path d="M12 21a9 9 0 1 1 9-9M12 12l4-3" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
  flag: '<path d="M5 21V4M5 4h11l-2 4 2 4H5" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/>',
  sparkle: '<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z" fill="currentColor"/>',
  refresh: '<path d="M20 11a8 8 0 0 0-14.9-3M4 4v4h4M4 13a8 8 0 0 0 14.9 3M20 20v-4h-4" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
  headphones: '<path d="M4 15v-3a8 8 0 0 1 16 0v3" fill="none" stroke="currentColor" stroke-width="1.8"/><rect x="3" y="14" width="4.5" height="7" rx="1.5" fill="none" stroke="currentColor" stroke-width="1.8"/><rect x="16.5" y="14" width="4.5" height="7" rx="1.5" fill="none" stroke="currentColor" stroke-width="1.8"/>',
};

export function icon(name, size = 20) {
  const span = document.createElement('span');
  span.className = 'icon';
  span.innerHTML = `<svg width="${size}" height="${size}" viewBox="0 0 24 24" aria-hidden="true">${PATHS[name] || ''}</svg>`;
  return span;
}

let toastHost = null;
export function toast(msg, kind = 'info', ms = 3800) {
  if (!toastHost) {
    toastHost = h('div', { class: 'toasts' });
    document.body.append(toastHost);
  }
  const el = h('div', { class: `toast ${kind}` }, msg);
  toastHost.append(el);
  requestAnimationFrame(() => el.classList.add('show'));
  setTimeout(() => {
    el.classList.remove('show');
    setTimeout(() => el.remove(), 300);
  }, ms);
}

export function modal(title, body, actions = []) {
  return new Promise((resolve) => {
    const close = (v) => {
      wrap.classList.remove('show');
      setTimeout(() => wrap.remove(), 200);
      document.removeEventListener('keydown', onKey);
      resolve(v);
    };
    const onKey = (e) => { if (e.key === 'Escape') close(null); };
    const wrap = h('div', { class: 'modal-wrap', onclick: (e) => { if (e.target === wrap) close(null); } },
      h('div', { class: 'modal' },
        h('h3', {}, title),
        h('div', { class: 'modal-body' }, body),
        h('div', { class: 'modal-actions' },
          actions.map((a) => h('button', { class: `btn ${a.primary ? 'primary' : ''} ${a.danger ? 'danger' : ''}`, onclick: () => close(a.value) }, a.label)))));
    document.body.append(wrap);
    document.addEventListener('keydown', onKey);
    requestAnimationFrame(() => wrap.classList.add('show'));
  });
}

// Days in a row with a take, from unix times. Today isn't over: before today's first take it counts back
// from yesterday (as the Coach's streak does), so the morning Progress page doesn't say 0 for a run you
// haven't broken yet. Walks calendar dates, so DST days count once.
export function dayStreak(times, now = new Date()) {
  const days = new Set(times.map((t) => new Date(t * 1000).toDateString()));
  const d = new Date(now);
  if (!days.has(d.toDateString())) d.setDate(d.getDate() - 1);
  let n = 0;
  for (; days.has(d.toDateString()); d.setDate(d.getDate() - 1)) n++;
  return n;
}

export function fmtDate(ts) {
  const d = new Date(ts * 1000);
  const now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  const time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  if (sameDay) return `Today ${time}`;
  const y = new Date(now); y.setDate(now.getDate() - 1);
  if (d.toDateString() === y.toDateString()) return `Yesterday ${time}`;
  return d.toLocaleDateString([], { month: 'short', day: 'numeric' }) + ` ${time}`;
}

// Deterministic gradient "cover art" for songs without album art.
export function coverFor(song, size = 56) {
  if (song.image) {
    return h('img', { class: 'cover', src: song.image, width: size, height: size, alt: '', loading: 'lazy', referrerpolicy: 'no-referrer' });
  }
  const s = `${song.title || ''}${(song.artists || []).join('')}`;
  let hash = 0;
  for (let i = 0; i < s.length; i++) hash = (hash * 31 + s.charCodeAt(i)) >>> 0;
  const h1 = hash % 360, h2 = (h1 + 50 + (hash >> 8) % 80) % 360;
  const initials = (song.title || '?').replace(/[^\p{L}\p{N} ]/gu, '').split(' ').filter(Boolean).slice(0, 2).map((w) => w[0]).join('').toUpperCase();
  return h('div', { class: 'cover gen', style: { width: `${size}px`, height: `${size}px`,
    background: `linear-gradient(135deg, hsl(${h1} 70% 45%), hsl(${h2} 75% 35%))` } }, initials || '♪');
}

export function scoreColor(v) {
  if (v == null) return 'var(--muted)';
  if (v >= 85) return 'var(--great)';
  if (v >= 70) return 'var(--good)';
  if (v >= 55) return 'var(--ok)';
  return 'var(--bad)';
}

export function isDesktop() { return !!window.pitchlineDesktop; }

/** Open a web page in your browser (desktop app) or a new tab (browser mode). */
export function openExternal(url) {
  if (isDesktop()) window.pitchlineDesktop.openExternal(url);
  else window.open(url, '_blank', 'noopener');
}

/** YouTube search for a song's music video, an instrumental or a karaoke version. */
export function youtubeSearchUrl(title, artists, kind = 'video') {
  const clean = String(title || '')
    .replace(/\s*[([][^)\]]*remaster[^)\]]*[)\]]/gi, '')   // "(Remastered 2011)"
    .replace(/\s+[-–]\s+.*remaster.*$/i, '')                   // " - Remastered 2011"
    .trim();
  const extra = { video: '', instrumental: ' instrumental', karaoke: ' karaoke' }[kind] ?? '';
  const q = `${clean} ${(artists || [])[0] || ''}${extra}`.replace(/\s+/g, ' ').trim();
  return `https://www.youtube.com/results?search_query=${encodeURIComponent(q)}`;
}

/** A small menu under `anchor`. Closes on choice, outside click, Escape or scroll. */
export function popMenu(anchor, items) {
  document.querySelector('.pop-menu')?.remove();
  const menu = h('div', { class: 'pop-menu', role: 'menu' });
  const buttons = items.map((it) => h('button', { class: 'pop-item', role: 'menuitem',
    onclick: (e) => { e.stopPropagation(); close(); it.onclick(); } },
  it.icon ? icon(it.icon, 15) : null, h('span', {}, it.label), it.hint ? h('span', { class: 'pop-hint' }, it.hint) : null));
  menu.append(...buttons);
  function close() {
    menu.remove();
    document.removeEventListener('pointerdown', onDown, true);
    document.removeEventListener('keydown', onKey, true);
    window.removeEventListener('scroll', close, true);
    window.removeEventListener('resize', close);
  }
  function onDown(e) { if (!menu.contains(e.target) && !anchor.contains(e.target)) close(); }
  function onKey(e) {
    const i = buttons.indexOf(document.activeElement);
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); anchor.focus(); }
    else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault(); e.stopPropagation();
      const n = buttons.length;
      buttons[(i + (e.key === 'ArrowDown' ? 1 : n - 1) + n) % n].focus();
    }
  }
  document.body.append(menu);
  const r = anchor.getBoundingClientRect();
  const left = Math.max(8, Math.min(r.right - menu.offsetWidth, window.innerWidth - menu.offsetWidth - 8));
  const below = r.bottom + 6 + menu.offsetHeight <= window.innerHeight - 8;
  menu.style.left = `${left}px`;
  menu.style.top = `${Math.max(8, below ? r.bottom + 6 : r.top - menu.offsetHeight - 6)}px`;
  setTimeout(() => {
    document.addEventListener('pointerdown', onDown, true);
    document.addEventListener('keydown', onKey, true);
    window.addEventListener('scroll', close, true);
    window.addEventListener('resize', close);
  }, 0);
  buttons[0]?.focus();
  return close;
}

/** Open a recording or search in the browser, with an optional in-app importer. */
export function youtubeButton(song, cls = 'icon-btn sm', onImport = null) {
  const btn = h('button', { class: `${cls} yt-btn`, title: 'Find on YouTube', 'aria-label': 'Find on YouTube', 'aria-haspopup': 'menu',
    onclick: (e) => {
      e.stopPropagation();
      if (document.querySelector('.pop-menu')) { document.querySelector('.pop-menu').remove(); return; }
      const open = (kind) => openExternal(youtubeSearchUrl(song.title, song.artists, kind));
      popMenu(btn, [
        ...(onImport ? [{ label: 'Import from YouTube', icon: 'youtube', onclick: onImport }] : []),
        ...(song.youtube_id ? [{ label: 'Open original', icon: 'youtube',
          onclick: () => openExternal('https://www.youtube.com/watch?v=' + song.youtube_id) }] : []),
        { label: 'Music video', icon: 'play', onclick: () => open('video') },
        { label: 'Instrumental', icon: 'wave', onclick: () => open('instrumental') },
        { label: 'Karaoke version', icon: 'mic', hint: 'with lyrics', onclick: () => open('karaoke') },
      ]);
    } }, icon('youtube', 17));
  return btn;
}
