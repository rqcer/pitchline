// First-run / startup screen.
const ORDER = ['python', 'venv', 'install', 'start', 'model', 'ready'];
const STEP_OF = { python: 'python', venv: 'python', install: 'install', start: 'start', model: 'model' };
const $ = (id) => document.getElementById(id);
const bridge = window.pitchlineDesktop;

function setStage(stage) {
  const idx = ORDER.indexOf(stage);
  for (const li of document.querySelectorAll('#steps li')) {
    const s = li.dataset.stage;
    const sIdx = ORDER.indexOf(s);
    li.classList.toggle('active', STEP_OF[stage] === s);
    li.classList.toggle('done', sIdx < idx && STEP_OF[stage] !== s);
  }
}

bridge.onSetup((st) => {
  const bar = $('bar');
  if (st.stage === 'error') {
    $('error').classList.remove('hidden');
    $('err-title').textContent = st.message || 'Something went wrong';
    $('err-detail').textContent = st.detail || '';
    const noPython = st.code === 'NO_PYTHON';
    $('python').classList.toggle('hidden', !noPython);
    $('err-help').textContent = noPython
      ? 'Install Python from python.org (or run “brew install python” in Terminal), then click Try again.'
      : 'Check your internet connection for the first launch, then try again. The log has the details.';
    bar.classList.remove('indeterminate');
    $('msg').textContent = '';
    for (const li of document.querySelectorAll('#steps li.active')) li.classList.remove('active');
    return;
  }
  $('error').classList.add('hidden');
  setStage(st.stage);
  $('msg').textContent = st.message || '';
  if (st.detail) $('detail').textContent = st.detail;
  if (typeof st.progress === 'number') {
    bar.classList.remove('indeterminate');
    bar.firstElementChild.style.width = `${Math.round(st.progress * 100)}%`;
  } else if (st.stage !== 'install') {
    bar.classList.add('indeterminate');
  }
});

$('retry').addEventListener('click', () => {
  $('error').classList.add('hidden');
  $('msg').textContent = 'Starting…';
  bridge.retry();
});
$('python').addEventListener('click', () => bridge.openExternal('https://www.python.org/downloads/macos/'));
$('logs').addEventListener('click', () => bridge.showLogs());
$('bar').classList.add('indeterminate');
