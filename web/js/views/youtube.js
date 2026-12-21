// A single, explicit choice imports audio. Search and preview never queue a song.
import { api } from '../api.js';
import { fmtTime } from '../music.js';
import { clear, coverFor, h, icon, openExternal, toast } from '../ui.js';

export function importYouTube(track, onAdded) {
  const artist = track?.artists?.[0] || '';
  const input = h('input', { class: 'input', type: 'search', autofocus: true, autocomplete: 'off',
    'aria-label': 'Song, artist or YouTube link', placeholder: 'Search for a song or paste a YouTube link',
    maxlength: 2048, value: track ? [track.title, artist].filter(Boolean).join(' ') : '' });
  const submit = h('button', { class: 'btn primary', type: 'submit' });
  const feedback = h('div', { class: 'yt-feedback dim small', role: 'status' });
  const results = h('div', { class: 'yt-results' });
  const dialog = h('dialog', { class: 'modal yt-import', 'aria-labelledby': 'yt-heading' },
    h('div', { class: 'row between' },
      h('h3', { id: 'yt-heading', class: 'row gap' }, icon('youtube', 24), 'Import from YouTube'),
      h('button', { class: 'icon-btn sm', 'aria-label': 'Close', onclick: () => dialog.close() }, icon('x', 18))),
    track ? h('div', { class: 'row gap yt-target' }, coverFor(track, 40),
      h('div', { class: 'grow' }, h('div', { class: 'card-title' }, track.title),
        h('div', { class: 'track-artist' }, track.artists.join(', '), track.duration ? ' · ' + fmtTime(track.duration) : ''))) : null,
    h('form', { class: 'row gap', onsubmit: run }, input, submit),
    feedback, results,
    h('p', { class: 'dim small yt-foot' }, 'Choose a recording with vocals, up to 20 minutes long. Only import audio you have permission to download.'));
  let busy = false;
  const isLink = () => /^(?:[a-z]+:\/\/|(?:[\w-]+\.)*(?:youtube\.com|youtube-nocookie\.com|youtu\.be)\/)/i.test(input.value.trim());

  function controls() {
    input.disabled = busy;
    submit.disabled = busy || !input.value.trim();
    submit.textContent = isLink() ? 'Import' : 'Search';
    for (const b of results.querySelectorAll('button')) b.disabled = busy;
  }

  function message(text = '', error = false) {
    clear(feedback);
    feedback.classList.toggle('error-text', error);
    if (busy && !error) feedback.append(h('div', { class: 'spinner sm' }));
    feedback.append(text);
  }

  async function add(url, result) {
    if (busy) return;
    busy = true;
    controls();
    message('Adding to My songs…');
    try {
      const meta = track ? { spotify_id: track.id, title: track.title, artists: track.artists,
        album: track.album, image: track.image } : { title: result?.title, artists: result?.channel ? [result.channel] : [] };
      const { song, duplicate } = await api.addYouTube(url, meta);
      dialog.close();
      toast(duplicate ? '“' + song.title + '” is already in My songs.' : 'Added to My songs. Pitchline will prepare the audio in the background.', 'success');
      onAdded();
    } catch (err) {
      message(err.message, true);
      busy = false;
      controls();
      input.focus();
    }
  }

  function resultRow(r) {
    const url = 'https://www.youtube.com/watch?v=' + r.id;
    return h('div', { class: 'row gap yt-result' },
      h('button', { class: 'yt-preview', title: 'Open on YouTube', 'aria-label': 'Open ' + r.title + ' on YouTube',
        onclick: () => openExternal(url) },
        h('img', { src: 'https://i.ytimg.com/vi/' + r.id + '/mqdefault.jpg', alt: '', referrerpolicy: 'no-referrer' }),
        h('span', {}, fmtTime(r.duration))),
      h('div', { class: 'grow' }, h('div', { class: 'yt-title', title: r.title }, r.title),
        h('div', { class: 'track-artist' }, r.channel)),
      h('button', { class: 'btn sm', onclick: () => add(url, r) }, icon('plus', 14), 'Import'));
  }

  async function run(e) {
    e.preventDefault();
    const value = input.value.trim();
    if (!value || busy) return;
    if (isLink()) return add(value);
    clear(results);
    busy = true;
    controls();
    message('Searching YouTube…');
    try {
      const data = await api.searchYouTube(value);
      if (!dialog.open) return;
      busy = false;
      message(data.results.length ? '' : 'No recordings found. Try another title or paste a direct link.');
      results.append(...data.results.map(resultRow));
    } catch (err) {
      message(err.message, true);
    } finally {
      busy = false;
      controls();
      input.focus();
    }
  }

  input.addEventListener('input', () => { clear(results); message(); controls(); });
  dialog.addEventListener('close', () => dialog.remove(), { once: true });
  document.body.append(dialog);
  controls();
  dialog.showModal();
  input.select();
}
