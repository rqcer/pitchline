// Settings: Spotify, music folders, microphone + latency, scoring and analysis quality.

import { api } from '../api.js';
import { app, chooseOutput, refreshSettings, refreshSpotify } from '../main.js';
import { defaultDevice, findOutput, listDevices, sameHardware } from '../audio/devices.js';
import { noteName as noteNameLocal } from '../music.js';
import { clear, h, icon, isDesktop, toast } from '../ui.js';

export const name = 'settings';

export async function mount(root) {
  const engine = app.engine;
  let settings = await refreshSettings();
  const sp = await refreshSpotify();
  const health = await api.health().catch(() => app.health);
  const lib = await api.libraryStatus().catch(() => ({ count: 0 }));

  root.append(h('header', { class: 'page-head' }, h('div', {}, h('h1', {}, 'Settings'), h('p', { class: 'sub' }, 'Everything runs on this Mac. Nothing is uploaded anywhere.'))));
  const save = async (patch, msg = 'Saved') => {
    try {
      settings = await api.saveSettings(patch);
      app.settings = settings;
      toast(msg, 'success', 2000);
    } catch (e) { toast(e.message, 'error'); }
  };

  // ---------- Spotify ----------
  const redirect = sp.redirect_uri || `http://127.0.0.1:${health.port || 8765}/callback`;
  const clientInput = h('input', { class: 'input mono', placeholder: 'Paste your Spotify app Client ID', value: settings.spotify_client_id || '', spellcheck: 'false' });
  const spStatus = h('div', { class: 'row gap' });
  const renderSp = (s) => {
    clear(spStatus);
    if (s.connected) {
      spStatus.append(h('span', { class: 'pill good' }, icon('check', 12), `Connected${s.user?.name ? ` as ${s.user.name}` : ''}`),
        h('button', { class: 'btn sm ghost', onclick: async () => { await api.spotifyLogout(); renderSp(await refreshSpotify()); } }, 'Disconnect'));
    } else if (s.configured) {
      spStatus.append(h('button', { class: 'btn primary sm', onclick: connect }, icon('spotify', 14), 'Connect Spotify'),
        s.error ? h('span', { class: 'error-text small' }, s.error) : null);
    } else {
      spStatus.append(h('span', { class: 'dim small' }, 'Save your Client ID first, then a Connect button appears here.'));
    }
  };
  async function connect() {
    try {
      const { url } = await api.spotifyLogin(isDesktop());
      if (isDesktop()) {
        window.pitchlineDesktop.openExternal(url);
        toast('Finish signing in to Spotify in your browser.', 'info', 6000);
        const started = Date.now();
        const poll = async () => {
          const s = await refreshSpotify();
          renderSp(s);
          if (!s.connected && Date.now() - started < 300000) setTimeout(poll, 2000);
          else if (s.connected) toast('Spotify connected!', 'success');
        };
        setTimeout(poll, 2000);
      } else location.href = url;
    } catch (e) { toast(e.message, 'error', 6000); }
  }
  renderSp(sp);
  const copyBtn = h('button', { class: 'btn sm', onclick: () => { navigator.clipboard.writeText(redirect); toast('Copied redirect URI'); } }, 'Copy');
  const spotifyCard = section('Spotify', 'Shows your Liked Songs and Top Tracks so you can prepare them in one click.',
    h('ol', { class: 'steps' },
      h('li', {}, 'Open ', link('https://developer.spotify.com/dashboard', 'developer.spotify.com/dashboard'), ' and log in with your Spotify account (Spotify requires Premium for this).'),
      h('li', {}, 'Click ', h('b', {}, 'Create app'), '. Any name and description work (e.g. “Pitchline”, “Singing practice”). Under ', h('b', {}, 'Redirect URIs'), ' paste this and click ', h('b', {}, 'Add'), ':',
        h('div', { class: 'row gap copy-row' }, h('code', {}, redirect), copyBtn),
        'If it asks which APIs you’ll use, tick ', h('b', {}, 'Web API'), '. Agree to the terms and click ', h('b', {}, 'Save'), '.'),
      h('li', {}, 'Copy the ', h('b', {}, 'Client ID'), ' shown on your new app’s page (not the Client Secret) and paste it here:',
        h('div', { class: 'row gap' }, clientInput, h('button', { class: 'btn', onclick: async () => { await save({ spotify_client_id: clientInput.value.trim() }); renderSp(await refreshSpotify()); } }, 'Save'))),
      h('li', {}, 'Connect your account:', spStatus)),
    h('p', { class: 'fine' }, 'Spotify supplies your song list. Pitchline matches songs to local files. Choose Add audio to attach a file or import a recording from YouTube.'));

  // ---------- Music folders ----------
  const folderList = h('div', { class: 'folder-list' });
  const folderInput = h('input', { class: 'input mono', placeholder: '/Users/you/Music' });
  const libInfo = h('div', { class: 'dim small' });
  const renderFolders = () => {
    clear(folderList);
    for (const f of settings.music_folders || []) {
      folderList.append(h('div', { class: 'folder' }, icon('folder', 15), h('span', { class: 'mono grow' }, f),
        h('button', { class: 'icon-btn sm', title: 'Remove', onclick: async () => { await save({ music_folders: settings.music_folders.filter((x) => x !== f) }); renderFolders(); } }, icon('x', 14))));
    }
    if (!(settings.music_folders || []).length) folderList.append(h('div', { class: 'dim small' }, 'No folders yet.'));
  };
  const renderLib = (st) => { libInfo.textContent = st.scanning ? `Scanning… ${st.progress || 0} files` : `${st.count} audio files indexed${st.scanned_at ? ` · last scan ${new Date(st.scanned_at * 1000).toLocaleString()}` : ''}`; };
  renderFolders();
  renderLib(lib);
  const addFolder = async (path) => {
    if (!path) return;
    await save({ music_folders: [...new Set([...(settings.music_folders || []), path])] }, 'Folder added');
    renderFolders();
    scan();
  };
  const scan = async () => {
    renderLib(await api.scanLibrary());
    const poll = async () => { const st = await api.libraryStatus(); renderLib(st); if (st.scanning) setTimeout(poll, 800); };
    setTimeout(poll, 800);
  };
  const autoToggle = toggle(!!settings.auto_prepare_matches, (v) => save({ auto_prepare_matches: v }, v ? 'Liked songs found in your music will be prepared automatically' : 'Auto-prepare off'));
  const foldersCard = section('Music folders', 'Pitchline looks here for audio files matching your Spotify songs (by title, artist and length).',
    folderList,
    h('div', { class: 'row gap' },
      isDesktop() ? h('button', { class: 'btn', onclick: async () => addFolder(await window.pitchlineDesktop.chooseFolder()) }, icon('folder', 15), 'Add folder…')
        : [folderInput, h('button', { class: 'btn', onclick: () => addFolder(folderInput.value.trim()) }, 'Add')],
      h('button', { class: 'btn ghost', onclick: scan }, icon('refresh', 15), 'Scan now')),
    libInfo,
    h('div', { class: 'setting-row' }, h('div', {}, h('div', { class: 'strong' }, 'Prepare liked songs automatically'),
      h('div', { class: 'dim small' }, 'When a Spotify Liked Song matches a file here, split and analyse it in the background (up to 25 at a time).')), autoToggle));

  // ---------- Microphone & latency ----------
  const micSelect = h('select', { class: 'select' }, h('option', { value: '' }, 'System default'));
  const meter = h('div', { class: 'level big' }, h('div', { class: 'level-fill' }));
  const calStatus = h('div', { class: 'small' });
  const latencyLabel = () => (settings.latency_ms != null ? `Calibrated: ${Math.round(settings.latency_ms)} ms` : `Automatic (estimated ${Math.round(engine.estimatedLatency() * 1000)} ms)`);
  const latencyInfo = h('div', { class: 'dim small' }, latencyLabel());
  let meterRaf = 0;
  let testing = false;
  const fillDevices = async () => {
    try {
      const devs = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === 'audioinput');
      clear(micSelect).append(h('option', { value: '' }, 'System default'),
        ...devs.filter((d) => d.deviceId && d.deviceId !== 'default').map((d) => h('option', { value: d.deviceId }, d.label || 'Microphone')));
      micSelect.value = app.micDeviceId || '';
    } catch { /* ignore */ }
  };
  micSelect.addEventListener('change', async () => {
    app.micDeviceId = micSelect.value || null;
    if (app.micDeviceId) localStorage.setItem('pitchline.mic', app.micDeviceId); else localStorage.removeItem('pitchline.mic');
    if (testing) await startTest();
  });
  const testBtn = h('button', { class: 'btn' }, icon('mic', 15), 'Test microphone');
  async function startTest() {
    try {
      await engine.startMic(app.micDeviceId);
      testing = true;
      await fillDevices();
      engine.onPitch = (fr) => { meter.firstChild.style.width = `${Math.max(0, Math.min(100, (fr.db + 70) * 1.6))}%`; };
      clear(testBtn).append(icon('micOff', 15), 'Stop test');
    } catch (e) { toast(`Microphone: ${e.message}`, 'error'); }
  }
  function stopTest() {
    engine.stopMic();
    engine.onPitch = null;
    testing = false;
    meter.firstChild.style.width = '0%';
    clear(testBtn).append(icon('mic', 15), 'Test microphone');
  }
  testBtn.addEventListener('click', () => (testing ? stopTest() : startTest()));
  const calBtn = h('button', { class: 'btn primary' }, 'Calibrate latency');
  calBtn.addEventListener('click', async () => {
    calBtn.disabled = true;
    try {
      if (!testing) await startTest();
      calStatus.textContent = 'Listen: 10 clicks. Hold your headphones up to the mic (or use speakers) — or clap exactly on each click.';
      const r = await engine.calibrate({ onProgress: (p) => { calStatus.textContent = `Listening… ${Math.round(p * 100)}%`; } });
      const ms = Math.round(r.latency * 1000);
      await save({ latency_ms: ms }, `Latency set to ${ms} ms`);
      calStatus.textContent = `Measured ${ms} ms (heard ${r.hits}/${r.of} clicks, spread ±${Math.round(r.spread * 500)} ms).`;
      latencyInfo.textContent = latencyLabel();
    } catch (e) {
      calStatus.textContent = e.message;
    }
    calBtn.disabled = false;
  });
  // Output: where Pitchline's music and guide vocal play (the rest of the Mac is unaffected).
  const outSelect = h('select', { class: 'select', 'aria-label': 'Output' }, h('option', { value: '' }, 'Mac default output'));
  const outHint = h('p', { class: 'dim small out-hint' });
  let outputs = [];
  const fillOutputs = async () => {
    outputs = await listDevices('audiooutput');
    clear(outSelect).append(h('option', { value: '' }, 'Mac default output'),
      ...outputs.map((d) => h('option', { value: d.deviceId }, d.label || 'Output')));
    const cur = await findOutput(settings.output_device_id, settings.output_device_label);
    outSelect.value = cur ? cur.deviceId : '';
    const mic = (await listDevices('audioinput')).find((d) => d.deviceId === app.micDeviceId) || await defaultDevice('audioinput');
    const used = cur || await defaultDevice('audiooutput');
    if (used && sameHardware(used, mic)) {
      outHint.textContent = `${cur ? 'This is' : 'Your Mac plays through'} your mic’s own headphone jack: you hear yourself through it instantly. In practice, “Hear yourself through: Mic’s jack” adds just a soft echo on top.`;
    } else if (cur) {
      outHint.textContent = `Pitchline plays through ${cur.label}. The rest of your Mac keeps its own output.`;
    } else if (settings.output_device_label) {
      outHint.textContent = `${settings.output_device_label} isn’t connected, so Pitchline uses your Mac’s default output for now.`;
    } else {
      outHint.textContent = 'If your mic has a headphone jack, plug your headphones into it and choose the mic here: you’ll hear yourself with no delay.';
    }
  };
  outSelect.addEventListener('change', async () => {
    const dev = outputs.find((d) => d.deviceId === outSelect.value) || null;
    try {
      const r = await chooseOutput(dev);
      settings = app.settings;
      toast(dev ? `Pitchline now plays through ${dev.label}` : 'Pitchline now uses your Mac’s default output', 'success');
      if (r.recalibrate) toast('Output changed, so timing uses the automatic estimate. Calibrate again for the most accurate timing.', 'info', 7000);
      latencyInfo.textContent = latencyLabel();
      await fillOutputs();
    } catch (e) { toast(e.message, 'error'); }
  });
  const testSoundBtn = h('button', { class: 'btn ghost', onclick: () => engine.playTestSound() }, 'Play test sound');
  const onDevices = () => { fillDevices(); fillOutputs(); };
  navigator.mediaDevices?.addEventListener?.('devicechange', onDevices);

  const micCard = section('Microphone & latency', 'Use headphones while singing so the mic only hears your voice.',
    h('div', { class: 'row gap' }, micSelect, testBtn), meter,
    h('div', { class: 'sub-block' },
      h('div', { class: 'strong' }, 'Output'),
      h('div', { class: 'row gap' }, outSelect, testSoundBtn),
      outHint,
      h('p', { class: 'dim small' }, 'How you hear yourself while singing (Mic’s jack or Mac’s jack) is chosen in the practice screen’s Microphone card.')),
    h('div', { class: 'sub-block' },
      h('div', { class: 'strong' }, 'Latency'),
      h('p', { class: 'dim small' }, 'Bluetooth headphones delay the sound you hear, which makes you look late. Calibrating measures the delay so timing scores stay fair.'),
      h('div', { class: 'row gap' }, calBtn, h('button', { class: 'btn ghost', onclick: async () => { await save({ latency_ms: null }, 'Using automatic latency'); latencyInfo.textContent = latencyLabel(); } }, 'Use automatic')),
      latencyInfo, calStatus));
  fillDevices();
  fillOutputs();

  // ---------- Your voice (range test) ----------
  const rangeInfo = h('div', { class: 'range-info' });
  const rangeStatus = h('div', { class: 'small' });
  const rangeNote = h('div', { class: 'range-live' }, '–');
  const noteOptions = () => Array.from({ length: 49 }, (_, i) => 36 + i).map((m) => h('option', { value: m }, noteNameLocal(m)));
  const lowSel = h('select', { class: 'select' }, noteOptions());
  const highSel = h('select', { class: 'select' }, noteOptions());
  const renderRange = () => {
    const vr = settings.vocal_range;
    clear(rangeInfo);
    if (vr) {
      const span = vr.high - vr.low;
      rangeInfo.append(h('span', { class: 'range-big' }, `${noteNameLocal(vr.low)} – ${noteNameLocal(vr.high)}`),
        h('span', { class: 'dim small' }, `${Math.floor(span / 12) ? `${Math.floor(span / 12)} octave${span >= 24 ? 's' : ''}` : ''}${span % 12 ? ` ${span % 12 ? '+ ' : ''}${span % 12} semitones` : ''}`));
      lowSel.value = String(vr.low);
      highSel.value = String(vr.high);
    } else {
      rangeInfo.append(h('span', { class: 'dim' }, 'Not measured yet.'));
      lowSel.value = '48';
      highSel.value = '67';
    }
  };
  renderRange();
  const saveRange = async (low, high) => {
    if (!(high > low)) { toast('The high note must be above the low note.', 'warn'); return; }
    await save({ vocal_range: { low, high } }, 'Vocal range saved');
    renderRange();
  };
  lowSel.addEventListener('change', () => saveRange(+lowSel.value, +highSel.value));
  highSel.addEventListener('change', () => saveRange(+lowSel.value, +highSel.value));
  async function listenFor(seconds, label) {
    const frames = [];
    const prev = engine.onPitch;
    const mine = (fr) => {
      if (fr.midi === fr.midi) { frames.push(fr.midi); rangeNote.textContent = noteNameLocal(fr.midi); }
      meter.firstChild.style.width = `${Math.max(0, Math.min(100, (fr.db + 70) * 1.6))}%`;
    };
    engine.onPitch = mine;
    const t0 = performance.now();
    await new Promise((resolve) => {
      const tick = () => {
        const left = seconds - (performance.now() - t0) / 1000;
        rangeStatus.textContent = `${label} — ${Math.max(0, Math.ceil(left))}s`;
        if (left <= 0) resolve(); else setTimeout(tick, 100);
      };
      tick();
    });
    // Put the old listener back only if this one is still in place: after you've left Settings, the screen
    // you're on has its own (practice lost its live pitch when this restored Settings' meter over it).
    if (engine.onPitch === mine) engine.onPitch = prev;
    // Keep steady frames only (within half a semitone of their neighbours).
    const steady = frames.filter((m, i) => i > 2 && i < frames.length - 2 && Math.abs(m - frames[i - 2]) < 0.5 && Math.abs(m - frames[i + 2]) < 0.5);
    return steady.length >= 25 ? steady.sort((a, b) => a - b) : null;
  }
  const rangeBtn = h('button', { class: 'btn primary' }, icon('mic', 15), 'Find my range');
  rangeBtn.addEventListener('click', async () => {
    rangeBtn.disabled = true;
    try {
      if (!testing) await startTest();
      const low = await listenFor(5, 'Sing your LOWEST comfortable note and hold it');
      if (!low) throw new Error('I didn’t hear a steady low note. Get closer to the mic and hold one note.');
      const high = await listenFor(5, 'Now your HIGHEST comfortable note (no straining)');
      if (!high) throw new Error('I didn’t hear a steady high note. Try again and hold it a bit longer.');
      const lo = Math.round(low[Math.floor(low.length * 0.1)]);
      const hi = Math.round(high[Math.floor(high.length * 0.9)]);
      if (hi - lo < 5) throw new Error('Those notes were very close together. Try a lower low note and a higher high note.');
      await saveRange(lo, hi);
      rangeStatus.textContent = `Got it: ${noteNameLocal(lo)} to ${noteNameLocal(hi)}. Songs now suggest the key that fits you.`;
    } catch (e) {
      rangeStatus.textContent = e.message;
    }
    rangeNote.textContent = '–';
    rangeBtn.disabled = false;
  });
  const voiceCard = section('Your voice', 'Measure your comfortable range once. Each song then suggests a key that fits your voice (one click to switch).',
    rangeInfo,
    h('div', { class: 'row gap' }, rangeBtn, rangeNote),
    rangeStatus,
    h('div', { class: 'row gap small dim' }, 'Or set it yourself: low', lowSel, 'high', highSel));

  // ---------- Scoring ----------
  const octToggle = toggle(settings.octave_flexible !== false, (v) => save({ octave_flexible: v }));
  const keepSel = h('select', { class: 'select' }, [[0, 'Don’t keep'], [5, 'Last 5'], [20, 'Last 20'], [50, 'Last 50'], [1000, 'All']].map(([v, t]) => h('option', { value: v }, t)));
  keepSel.value = String(settings.take_audio_keep ?? 20);
  keepSel.addEventListener('change', () => save({ take_audio_keep: +keepSel.value }));
  const scoringCard = section('Scoring', null,
    h('div', { class: 'setting-row' }, h('div', {}, h('div', { class: 'strong' }, 'Octave-flexible pitch'),
      h('div', { class: 'dim small' }, 'Judge the note in any octave, so you can sing a song an octave lower or higher than the original.')), octToggle),
    h('div', { class: 'setting-row' }, h('div', {}, h('div', { class: 'strong' }, 'Recordings of your takes'),
      h('div', { class: 'dim small' }, 'Kept per song so you can hear old takes again (your best full take is always kept). Full quality, about 6–10 MB per take.')), keepSel));

  // ---------- Analysis ----------
  const modelSel = h('select', { class: 'select' },
    h('option', { value: 'mel_roformer_kim' }, 'Best: Mel-Band RoFormer (recommended)'),
    h('option', { value: 'htdemucs_ft' }, 'Good: Demucs'),
    h('option', { value: 'htdemucs' }, 'Fast: Demucs'));
  modelSel.value = settings.separation_model || 'mel_roformer_kim';
  const roformer = () => modelSel.value === 'mel_roformer_kim';
  const leadToggle = toggle(settings.lead_vocals === true, async (v) => { await save({ lead_vocals: v }); renderModel(await api.health()); });
  const leadRow = h('div', { class: 'setting-row' }, h('div', {}, h('div', { class: 'strong' }, 'Score against the lead singer (experimental)'),
    h('div', { class: 'dim small' }, 'Takes the melody from the lead singer only, so separate backing singers aren’t scored. Helps songs with a backing choir or harmony singers; can pick the wrong layer when a singer stacks their own voice. What you hear doesn’t change.')), leadToggle);
  const modelInfo = h('div', { class: 'dim small' });
  const renderModel = (hl) => {
    leadRow.style.display = roformer() ? '' : 'none';
    modelInfo.textContent = hl.model_status === 'ready' ? 'Separation models downloaded.' : hl.model_status === 'downloading' ? 'Downloading the separation models…'
      : hl.model_status === 'error' ? `Model download failed: ${hl.model_error}`
        : roformer() ? `The model downloads automatically with your next song (about 0.9 GB${leadToggle.classList.contains('on') ? ', plus 0.9 GB for the lead-singer split' : ''}; one time).`
          : 'The model downloads automatically with your first song (about 80–320 MB, one time).';
  };
  renderModel(health);
  modelSel.addEventListener('change', async () => { await save({ separation_model: modelSel.value }); renderModel(await api.health()); });
  const analysisCard = section('Vocal splitting', 'Pitchline splits the vocals from the music on this Mac’s GPU. Best uses Mel-Band RoFormer (the cleanest open model for vocals); Demucs is Meta’s open-source model.',
    h('div', { class: 'setting-row' }, h('div', {}, h('div', { class: 'strong' }, 'Quality'), h('div', { class: 'dim small' }, 'Best takes about a minute per song, Good about 30 seconds, Fast about 10. Applies to new songs and updates.')), modelSel),
    leadRow,
    modelInfo,
    h('div', { class: 'dim small' }, `Data folder: ${health.data_dir || ''}`));

  root.append(h('div', { class: 'settings-grid' }, spotifyCard, voiceCard, micCard, foldersCard, scoringCard, analysisCard,
    h('div', { class: 'fine center' }, `Pitchline ${health.version || ''} · ffmpeg ${health.ffmpeg ? 'found' : 'not found (MP3/WAV/FLAC still work)'}`,
      h('div', {}, health.youtube_error || 'YouTube import · yt-dlp detected'))));

  return () => {
    cancelAnimationFrame(meterRaf);
    if (testing) stopTest();
    navigator.mediaDevices?.removeEventListener?.('devicechange', onDevices);
  };
}

function section(title, desc, ...children) {
  return h('section', { class: 'card settings-card' }, h('h3', {}, title), desc ? h('p', { class: 'dim' }, desc) : null, ...children);
}

function link(href, text) {
  return h('a', { href, onclick: (e) => { if (isDesktop()) { e.preventDefault(); window.pitchlineDesktop.openExternal(href); } }, target: '_blank', rel: 'noopener' }, text);
}

function toggle(value, onChange) {
  const el = h('button', { class: `toggle ${value ? 'on' : ''}`, role: 'switch', 'aria-checked': String(value) }, h('span'));
  el.addEventListener('click', () => {
    value = !value;
    el.classList.toggle('on', value);
    el.setAttribute('aria-checked', String(value));
    onChange(value);
  });
  return el;
}
