// Audio devices: finding a saved output again and spotting a USB mic's own headphone jack.
//
//   node tests/devices.test.mjs

import assert from 'node:assert/strict';

let devices = [];
Object.defineProperty(globalThis.navigator, 'mediaDevices', { configurable: true, value: { enumerateDevices: async () => devices } });
const { defaultDevice, findOutput, listDevices, sameHardware } = await import('../web/js/audio/devices.js');

const dev = (kind, deviceId, label, groupId) => ({ kind, deviceId, label, groupId });
devices = [
  dev('audioinput', 'default', 'Default - K670 Microphone (31b2:0011)', 'gK670'),
  dev('audioinput', 'in1', 'K670 Microphone (31b2:0011)', 'gK670'),
  dev('audioinput', 'in2', 'MacBook Pro Microphone (Built-in)', 'gMac'),
  dev('audiooutput', 'default', 'Default - K670 Microphone (31b2:0011)', 'gK670'),
  dev('audiooutput', 'out1', 'K670 Microphone (31b2:0011)', 'gK670'),
  dev('audiooutput', 'out2', 'External Headphones (Built-in)', 'gHp'),
];
let passed = 0;
const test = async (label, fn) => {
  try { await fn(); passed++; console.log(`  ok  ${label}`); } catch (e) { console.error(`  FAIL ${label}\n       ${e.message}`); process.exitCode = 1; }
};

await test('lists real devices without the "Default" alias', async () => {
  assert.deepEqual((await listDevices('audiooutput')).map((d) => d.deviceId), ['out1', 'out2']);
});
await test('the Mac default output resolves to the real device', async () => {
  assert.equal((await defaultDevice('audiooutput')).deviceId, 'out1');
  assert.equal((await defaultDevice('audioinput')).deviceId, 'in1');
});
await test('a saved output is found by id, or by name after its id changed', async () => {
  assert.equal((await findOutput('out2', 'External Headphones (Built-in)')).deviceId, 'out2');
  assert.equal((await findOutput('stale-id', 'External Headphones')).deviceId, 'out2');
  assert.equal(await findOutput('gone', 'AirPods'), null);
  assert.equal(await findOutput(null, null), null);
});
await test('a USB mic and its own headphone jack are the same hardware', async () => {
  const mic = { groupId: 'gK670', label: 'K670 Microphone (31b2:0011)' };
  assert.ok(sameHardware(mic, await defaultDevice('audiooutput')));
  assert.ok(sameHardware({ label: 'Default - K670 Microphone (31b2:0011)' }, { label: 'K670 Microphone' })); // names alone
  assert.ok(!sameHardware(mic, (await listDevices('audiooutput'))[1]));
  assert.ok(!sameHardware(mic, null));
});

console.log(`${passed} passed${process.exitCode ? ', some FAILED' : ''}`);
