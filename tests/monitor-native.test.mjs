import assert from 'node:assert/strict';
import { formatLatency, latencyDetail, getMonitor, setMonitor } from '../web/js/monitor-native.js';

assert.equal(formatLatency(7.834), '≈ 7.8 ms');
assert.equal(formatLatency(12.6), '≈ 13 ms');
assert.equal(formatLatency(null), '');
assert.equal(formatLatency(NaN), '');
assert.equal(latencyDetail({ input_ms: 3.75, output_ms: 2.92, ring_ms: 1.33 }), 'mic 3.8 + headphones 2.9 + sync 1.3 ms');
assert.equal(latencyDetail({ input_ms: 3, output_ms: 2, ring_ms: 0 }), 'mic 3.0 + headphones 2.0 ms');
assert.equal(latencyDetail(null), '');

const calls = [];
globalThis.fetch = async (url, opts) => {
  calls.push({ url, ...opts });
  if (opts.method === 'PUT' && JSON.parse(opts.body).on) {
    return { ok: false, status: 409, statusText: 'Conflict', json: async () => ({ detail: 'Plug your headphones in', code: 'speakers' }) };
  }
  return { ok: true, status: 200, json: async () => ({ running: false, latency_ms: 7.9 }) };
};
assert.equal((await getMonitor()).latency_ms, 7.9);
assert.equal(calls[0].url, '/api/monitor');
assert.equal(calls[0].method, 'GET');
await setMonitor({ on: false, echo: 0.3 });
assert.equal(calls[1].headers['X-Pitchline'], '1');
assert.deepEqual(JSON.parse(calls[1].body), { on: false, echo: 0.3 });
await assert.rejects(setMonitor({ on: true }), (e) => e.status === 409 && e.message === 'Plug your headphones in' && e.state.code === 'speakers');
console.log('monitor-native ok');
