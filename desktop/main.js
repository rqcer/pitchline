// Pitchline desktop shell.
//
// 1. First launch: creates a private Python environment in ~/Library/Application Support/Pitchline
//    and installs the audio engine (Demucs, CREPE, ...), showing progress in the window.
// 2. Starts the engine (a local server on 127.0.0.1) and opens the Pitchline UI in this window.
// 3. Stops the engine when you quit.

const { app, BrowserWindow, Menu, dialog, ipcMain, session, shell } = require('electron');
const { spawn, execFile } = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const http = require('http');
const net = require('net');
const os = require('os');
const path = require('path');

app.setName('Pitchline');
if (process.env.PITCHLINE_HOME) {
  // Testing: keep everything (including Electron's own caches) in a custom folder.
  app.setPath('userData', path.join(process.env.PITCHLINE_HOME, 'electron'));
}

const isDev = !app.isPackaged;
const RES = isDev ? path.resolve(__dirname, '..') : process.resourcesPath;
const BACKEND_DIR = path.join(RES, 'backend');
const WEB_DIR = path.join(RES, 'web');
const REQS = path.join(BACKEND_DIR, 'requirements.txt');
const HOME = process.env.PITCHLINE_HOME || app.getPath('userData');
const VENV = path.join(HOME, 'python');
const DATA = process.env.PITCHLINE_DATA || path.join(HOME, 'data');
const LOGS = path.join(HOME, 'logs');
const STAMP = path.join(VENV, '.pitchline-requirements');
const PREFERRED_PORT = 8765;
const EXTRA_PATH = ['/opt/homebrew/bin', '/usr/local/bin', '/usr/bin', '/bin', '/usr/sbin', '/sbin'];

let win = null;
let backend = null; // child process we own
let port = null;
let quitting = false;
let logStream = null;

// ---------------------------------------------------------------------------------------------
function log(line) {
  try {
    if (!logStream) {
      fs.mkdirSync(LOGS, { recursive: true });
      logStream = fs.createWriteStream(path.join(LOGS, 'pitchline.log'), { flags: 'a' });
    }
    logStream.write(`[${new Date().toISOString()}] ${line}\n`);
  } catch { /* logging must never crash the app */ }
}

function send(state) {
  if (win && !win.isDestroyed()) win.webContents.send('setup', state);
}

function envWithPath(extra = {}) {
  const parts = (process.env.PATH || '').split(':').filter(Boolean);
  for (const p of EXTRA_PATH) if (!parts.includes(p)) parts.push(p);
  return { ...process.env, PATH: parts.join(':'), PYTHONUNBUFFERED: '1', PYTHONDONTWRITEBYTECODE: '1', ...extra };
}

function run(cmd, args, opts = {}) {
  return new Promise((resolve) => {
    execFile(cmd, args, { timeout: opts.timeout || 20000, env: envWithPath() }, (err, stdout, stderr) => {
      resolve({ ok: !err, stdout: String(stdout || ''), stderr: String(stderr || ''), err });
    });
  });
}

function sha256File(p) {
  return crypto.createHash('sha256').update(fs.readFileSync(p)).digest('hex');
}

// ---------------------------------------------------------------------------------------------
// Python discovery and environment setup
async function pythonVersion(py) {
  const r = await run(py, ['-c', 'import sys; print("%d.%d" % sys.version_info[:2])']);
  if (!r.ok) return null;
  const [maj, min] = r.stdout.trim().split('.').map(Number);
  return maj === 3 && min >= 10 ? { maj, min, str: `${maj}.${min}` } : null;
}

async function findPython() {
  const home = os.homedir();
  const cands = [
    process.env.PITCHLINE_PYTHON,
    '/opt/homebrew/bin/python3', '/usr/local/bin/python3',
    `${home}/miniforge3/bin/python3`, `${home}/mambaforge/bin/python3`, `${home}/miniconda3/bin/python3`,
    `${home}/anaconda3/bin/python3`, `${home}/.pyenv/shims/python3`,
  ];
  for (const v of ['3.14', '3.13', '3.12', '3.11']) {
    cands.push(`/Library/Frameworks/Python.framework/Versions/${v}/bin/python3`);
    cands.push(`/opt/homebrew/bin/python${v}`);
  }
  // Whatever the login shell resolves (covers custom setups).
  const shellRes = await run('/bin/zsh', ['-lc', 'command -v python3'], { timeout: 8000 });
  if (shellRes.ok && shellRes.stdout.trim()) cands.push(shellRes.stdout.trim().split('\n').pop());
  cands.push('/usr/bin/python3');
  let best = null;
  for (const c of cands) {
    if (!c || !fs.existsSync(c)) continue;
    const v = await pythonVersion(c);
    if (!v) continue;
    // Prefer the newest version that PyTorch publishes wheels for.
    if (v.min <= 14 && (!best || v.min > best.v.min)) best = { path: c, v };
  }
  return best;
}

function venvPython() {
  return path.join(VENV, 'bin', 'python');
}

async function venvHealthy() {
  if (!fs.existsSync(venvPython())) return false;
  const r = await run(venvPython(), ['-c', 'import torch, demucs, torchcrepe, fastapi, pedalboard'], { timeout: 60000 });
  return r.ok;
}

async function ensurePython() {
  // Development: reuse the repository's .venv if it has everything.
  const repoVenv = path.resolve(__dirname, '..', '.venv', 'bin', 'python');
  if (isDev && process.env.PITCHLINE_FRESH_SETUP !== '1' && fs.existsSync(repoVenv)) {
    const r = await run(repoVenv, ['-c', 'import torch, demucs, torchcrepe, fastapi'], { timeout: 60000 });
    if (r.ok) return repoVenv;
  }
  const want = sha256File(REQS);
  const have = fs.existsSync(STAMP) ? fs.readFileSync(STAMP, 'utf8').trim() : '';
  if (have === want && await venvHealthy()) return venvPython();

  send({ stage: 'python', message: 'Looking for Python on this Mac…' });
  let base = null;
  if (!fs.existsSync(venvPython()) || !(await pythonVersion(venvPython()))) {
    base = await findPython();
    if (!base) {
      const err = new Error('Pitchline needs Python 3.10 or newer to run its audio engine.');
      err.code = 'NO_PYTHON';
      throw err;
    }
    log(`using base python ${base.path} (${base.v.str})`);
    send({ stage: 'venv', message: `Creating a private Python ${base.v.str} environment…` });
    fs.rmSync(VENV, { recursive: true, force: true });
    fs.mkdirSync(HOME, { recursive: true });
    const r = await run(base.path, ['-m', 'venv', VENV], { timeout: 180000 });
    if (!r.ok) throw new Error(`Could not create the Python environment: ${r.stderr.slice(-400)}`);
  }
  await pipInstall();
  fs.writeFileSync(STAMP, want);
  return venvPython();
}

function pipInstall() {
  return new Promise((resolve, reject) => {
    send({ stage: 'install', message: 'Installing the audio engine (first launch only)…', progress: 0.02 });
    const args = ['-m', 'pip', 'install', '--disable-pip-version-check', '--progress-bar', 'off', '--upgrade', 'pip'];
    const upgrade = spawn(venvPython(), args, { env: envWithPath() });
    upgrade.on('close', () => {
      const p = spawn(venvPython(), ['-m', 'pip', 'install', '--disable-pip-version-check', '--progress-bar', 'off', '-r', REQS],
        { env: envWithPath() });
      let collected = 0;
      let tail = [];
      const onData = (buf) => {
        for (const line of String(buf).split('\n')) {
          if (!line.trim()) continue;
          log(`pip: ${line}`);
          tail.push(line);
          if (tail.length > 30) tail.shift();
          let progress;
          if (line.startsWith('Collecting')) { collected++; progress = Math.min(0.6, 0.03 + collected * 0.012); }
          else if (line.startsWith('Downloading')) progress = undefined;
          else if (line.startsWith('Installing collected packages')) progress = 0.8;
          else if (line.startsWith('Successfully installed')) progress = 0.98;
          send({ stage: 'install', message: 'Installing the audio engine (first launch only, ~1.5 GB)…', progress, detail: line.slice(0, 140) });
        }
      };
      p.stdout.on('data', onData);
      p.stderr.on('data', onData);
      p.on('close', (code) => {
        if (code === 0) resolve();
        else reject(new Error(`Installing the audio engine failed (pip exit ${code}).\n${tail.slice(-8).join('\n')}`));
      });
    });
  });
}

// ---------------------------------------------------------------------------------------------
// Engine (local server)
function getJSON(url, timeout = 1500) {
  return new Promise((resolve) => {
    const req = http.get(url, { timeout }, (res) => {
      let body = '';
      res.on('data', (c) => { body += c; });
      res.on('end', () => { try { resolve(JSON.parse(body)); } catch { resolve(null); } });
    });
    req.on('error', () => resolve(null));
    req.on('timeout', () => { req.destroy(); resolve(null); });
  });
}

function postJSON(url) {
  return new Promise((resolve) => {
    const req = http.request(url, { method: 'POST', headers: { 'X-Pitchline': '1', 'Content-Type': 'application/json' }, timeout: 3000 }, (res) => {
      let body = '';
      res.on('data', (c) => { body += c; });
      res.on('end', () => { try { resolve(JSON.parse(body)); } catch { resolve(null); } });
    });
    req.on('error', () => resolve(null));
    req.end('{}');
  });
}

function portFree(p) {
  return new Promise((resolve) => {
    const srv = net.createServer();
    srv.once('error', () => resolve(false));
    srv.once('listening', () => srv.close(() => resolve(true)));
    srv.listen(p, '127.0.0.1');
  });
}

async function startBackend(py) {
  // Reuse an engine that's already running (e.g. a second copy or the dev server).
  const existing = await getJSON(`http://127.0.0.1:${PREFERRED_PORT}/api/health`);
  if (existing && existing.app === 'pitchline') {
    log(`reusing running engine on ${PREFERRED_PORT}`);
    return PREFERRED_PORT;
  }
  let p = PREFERRED_PORT;
  while (!(await portFree(p)) && p < PREFERRED_PORT + 25) p++;
  send({ stage: 'start', message: 'Starting the audio engine…' });
  fs.mkdirSync(DATA, { recursive: true });
  const args = ['-m', 'pitchline', '--port', String(p), '--data', DATA, '--web', WEB_DIR];
  log(`starting engine: ${py} ${args.join(' ')}`);
  backend = spawn(py, args, { env: envWithPath({ PYTHONPATH: BACKEND_DIR }), cwd: HOME });
  const tail = [];
  const onOut = (buf) => {
    for (const line of String(buf).split('\n')) {
      if (!line.trim()) continue;
      log(`engine: ${line}`);
      tail.push(line);
      if (tail.length > 40) tail.shift();
    }
  };
  backend.stdout.on('data', onOut);
  backend.stderr.on('data', onOut);
  const child = backend;
  child.on('exit', (code, sig) => {
    log(`engine exited code=${code} signal=${sig}`);
    if (backend === child) backend = null;
    if (!quitting) {
      send({ stage: 'error', message: 'The audio engine stopped unexpectedly.', detail: tail.slice(-12).join('\n') });
      if (win && !win.isDestroyed() && !win.webContents.getURL().startsWith('file:')) {
        win.loadFile(path.join(__dirname, 'setup.html')).then(() => send({ stage: 'error', message: 'The audio engine stopped unexpectedly.', detail: tail.slice(-12).join('\n') }));
      }
    }
  });
  const started = Date.now();
  while (Date.now() - started < 90000) {
    if (!backend) throw new Error(`The audio engine failed to start.\n${tail.slice(-10).join('\n')}`);
    const h = await getJSON(`http://127.0.0.1:${p}/api/health`, 800);
    if (h && h.app === 'pitchline') return p;
    await new Promise((r) => setTimeout(r, 300));
  }
  throw new Error('The audio engine took too long to start.');
}

async function prepareModel(p) {
  const h = await getJSON(`http://127.0.0.1:${p}/api/health`);
  if (!h || h.model_status === 'ready') return;
  send({ stage: 'model', message: 'Downloading the vocal-splitting model (one time, ~300 MB)…' });
  await postJSON(`http://127.0.0.1:${p}/api/models/prepare`);
  const started = Date.now();
  while (Date.now() - started < 15 * 60 * 1000) {
    const s = await getJSON(`http://127.0.0.1:${p}/api/health`);
    if (s && s.model_status === 'ready') return;
    if (s && s.model_status === 'error') {
      log(`model download failed: ${s.model_error}`);
      return; // not fatal: it will retry when the first song is analysed
    }
    await new Promise((r) => setTimeout(r, 1000));
  }
}

// ---------------------------------------------------------------------------------------------
async function boot() {
  try {
    const py = await ensurePython();
    port = await startBackend(py);
    await prepareModel(port);
    send({ stage: 'ready', message: 'Ready' });
    await win.loadURL(`http://127.0.0.1:${port}/#/library`);
  } catch (e) {
    log(`boot failed: ${e.stack || e}`);
    send({ stage: 'error', code: e.code, message: e.message.split('\n')[0], detail: e.message.split('\n').slice(1).join('\n') });
  }
}

function createWindow() {
  win = new BrowserWindow({
    width: 1320,
    height: 860,
    minWidth: 980,
    minHeight: 640,
    title: 'Pitchline',
    backgroundColor: '#0b0d12',
    titleBarStyle: 'hiddenInset',
    trafficLightPosition: { x: 16, y: 14 },
    show: false,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      backgroundThrottling: false,
    },
  });
  win.once('ready-to-show', () => win.show());
  win.on('closed', () => { win = null; });
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\//.test(url)) shell.openExternal(url);
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (e, url) => {
    const local = url.startsWith(`http://127.0.0.1:${port}`) || url.startsWith('file:');
    if (!local) {
      e.preventDefault();
      if (/^https?:\/\//.test(url)) shell.openExternal(url);
    }
  });
  win.loadFile(path.join(__dirname, 'setup.html'));
  return win;
}

function setupPermissions() {
  const isLocal = (u) => /^http:\/\/(127\.0\.0\.1|localhost):\d+\//.test(u || '');
  session.defaultSession.setPermissionRequestHandler((wc, permission, callback, details) => {
    const url = details.requestingUrl || wc.getURL();
    if (permission === 'media') {
      const types = details.mediaTypes || [];
      return callback(isLocal(url) && !types.includes('video'));
    }
    callback(isLocal(url) && ['clipboard-sanitized-write', 'fullscreen', 'speaker-selection'].includes(permission));
  });
  session.defaultSession.setPermissionCheckHandler((wc, permission, origin) => isLocal(`${origin}/`) && ['media', 'clipboard-sanitized-write', 'speaker-selection'].includes(permission));
}

function buildMenu() {
  const template = [
    { role: 'appMenu' },
    { label: 'File', submenu: [
      { label: 'Add Songs…', accelerator: 'CmdOrCtrl+O', click: async () => {
        if (!win) return;
        const r = await dialog.showOpenDialog(win, { properties: ['openFile', 'multiSelections'],
          filters: [{ name: 'Audio', extensions: ['mp3', 'm4a', 'aac', 'flac', 'wav', 'aif', 'aiff', 'ogg', 'opus'] }] });
        if (!r.canceled) win.webContents.send('add-paths', r.filePaths);
      } },
      { type: 'separator' },
      { label: 'Show Data Folder', click: () => shell.openPath(HOME) },
      { label: 'Show Logs', click: () => shell.openPath(path.join(LOGS, 'pitchline.log')) },
      { type: 'separator' },
      { role: 'close' },
    ] },
    { role: 'editMenu' },
    { label: 'View', submenu: [{ role: 'reload' }, { role: 'toggleDevTools' }, { type: 'separator' }, { role: 'resetZoom' }, { role: 'zoomIn' }, { role: 'zoomOut' }, { type: 'separator' }, { role: 'togglefullscreen' }] },
    { role: 'windowMenu' },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

ipcMain.handle('open-external', (_e, url) => {
  if (/^https?:\/\//.test(String(url))) shell.openExternal(String(url));
});
ipcMain.handle('choose-folder', async () => {
  const r = await dialog.showOpenDialog(win, { properties: ['openDirectory'] });
  return r.canceled ? null : r.filePaths[0];
});
ipcMain.handle('choose-files', async () => {
  const r = await dialog.showOpenDialog(win, { properties: ['openFile', 'multiSelections'],
    filters: [{ name: 'Audio', extensions: ['mp3', 'm4a', 'aac', 'flac', 'wav', 'aif', 'aiff', 'ogg', 'opus'] }] });
  return r.canceled ? [] : r.filePaths;
});
ipcMain.handle('retry', () => { boot(); });
ipcMain.handle('show-logs', () => shell.openPath(path.join(LOGS, 'pitchline.log')));

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (win) { if (win.isMinimized()) win.restore(); win.focus(); }
  });
  app.whenReady().then(() => {
    log(`--- Pitchline ${app.getVersion()} starting (dev=${isDev}) resources=${RES}`);
    buildMenu();
    setupPermissions();
    createWindow();
    win.webContents.once('did-finish-load', () => boot());
  });
  app.on('activate', () => {
    if (!win) {
      createWindow();
      if (port) win.webContents.once('did-finish-load', () => win.loadURL(`http://127.0.0.1:${port}/#/library`));
      else win.webContents.once('did-finish-load', () => boot());
    }
  });
  app.on('window-all-closed', () => {
    if (process.platform !== 'darwin') app.quit();
  });
  app.on('before-quit', () => {
    quitting = true;
    if (backend) {
      const child = backend;
      child.kill('SIGTERM');
      setTimeout(() => { try { child.kill('SIGKILL'); } catch { /* gone */ } }, 3000);
    }
  });
}
