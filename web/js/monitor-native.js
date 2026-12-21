// Hear yourself through the Mac's headphone jack with a few ms of delay: the engine's native CoreAudio monitor
// (backend/pitchline/monitor.py). Chromium's own mic path is 20–40 ms late, too slow to hear your voice dry.

const HEADERS = { 'X-Pitchline': '1', 'Content-Type': 'application/json' };

async function call(method, body) {
  const res = await fetch('/api/monitor', { method, headers: HEADERS, body: body === undefined ? undefined : JSON.stringify(body) });
  let data = null;
  try { data = await res.json(); } catch { data = null; }
  if (!res.ok) {
    const err = new Error((data && data.detail) || `${res.status} ${res.statusText}`);
    err.status = res.status;
    err.state = data; // 409: it couldn't start (e.g. code 'speakers': no headphones in the Mac's jack)
    throw err;
  }
  return data;
}

// {on, running, ready, available, latency_ms, latency, warnings, error, code, not_ready, settings, devices, status}
export const getMonitor = () => call('GET');

// Any of {on, level, echo, output, input, frames}. Resolves to the new state; throws if monitoring couldn't start.
export const setMonitor = (opts) => call('PUT', opts);

// "≈ 7.9 ms" (one decimal below 10 ms), or '' when unknown.
export function formatLatency(ms) {
  if (typeof ms !== 'number' || !Number.isFinite(ms) || ms <= 0) return '';
  return `≈ ${ms < 10 ? ms.toFixed(1) : Math.round(ms)} ms`;
}

// "mic 3.8 + headphones 2.9 + sync 1.3 ms", for a tooltip.
export function latencyDetail(lat) {
  if (!lat || typeof lat.input_ms !== 'number') return '';
  const parts = [`mic ${lat.input_ms.toFixed(1)}`, `headphones ${lat.output_ms.toFixed(1)}`];
  if (lat.ring_ms > 0) parts.push(`sync ${lat.ring_ms.toFixed(1)}`);
  return `${parts.join(' + ')} ms`;
}

// Poll while the card is on screen: live latency, and a stop the helper made itself (headphones unplugged:
// running false, code 'speakers'). Returns a function that stops polling.
export function watchMonitor(onState, intervalMs = 2000) {
  let timer = 0;
  let stopped = false;
  const tick = async () => {
    try { onState(await getMonitor()); } catch { /* engine busy or restarting: next tick */ }
    if (!stopped) timer = setTimeout(tick, intervalMs);
  };
  tick();
  return () => { stopped = true; clearTimeout(timer); };
}
