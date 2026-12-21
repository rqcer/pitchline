// Hear yourself in tune: which take can guide you, and the practice guide's swap (web/js/selftune.js).
import assert from 'node:assert/strict';
import { guideFit, tunedQuery, SelfGuide } from '../web/js/selftune.js';

const take = { id: 'abc123abc123', shift: 0, speed: 1, overall: 74, mode: 'full', range: [0, 200] };

// Which take, at which key and speed.
assert.equal(guideFit(null, 0, 1).ok, false);
assert.match(guideFit(null, 0, 1).reason, /full take/);
assert.deepEqual([guideFit(take, 0, 1).ok, guideFit(take, 0, 1).dshift], [true, 0]);
assert.match(guideFit(take, 0, 1).note, /74-point take$/);
assert.match(guideFit(take, -2, 0.8).note, /moved down 2 semitones, at 80% speed/);
assert.match(guideFit({ ...take, shift: 3 }, 4, 1).note, /moved up 1 semitone(?!s)/);
assert.equal(guideFit(take, 6, 1, 5).ok, false);                 // too far from the key you sang it in
assert.match(guideFit(take, -6, 1, 5).reason, /6 semitones/);
assert.match(guideFit({ ...take, mode: 'loop', range: [30, 45] }, 0, 1).note, /covers 0:30–0:45 only/);
assert.match(guideFit({ ...take, mode: 'full', range: [0, 100] }, 0, 1, 5, 200).note, /covers 0:00–1:40 only \(50% of the song\)/);   // a short take, any mode
assert.doesNotMatch(guideFit({ ...take, mode: 'full', range: [0, 170] }, 0, 1, 5, 200).note, /covers/);      // 85%: fine
assert.equal(tunedQuery(null, null), '');
assert.equal(tunedQuery(-2, 0.9), '?shift=-2&speed=0.9');

// The practice guide: render, poll, decode, place, swap in; back to the original singer; stale loads dropped.
const calls = [];
let polls = 0;
globalThis.fetch = async (url, opts = {}) => {
  calls.push(`${opts.method || 'GET'} ${url}`);
  const json = (o) => ({ ok: true, status: 200, json: async () => o, arrayBuffer: async () => new ArrayBuffer(8) });
  if (url.endsWith('/guide-take')) return json({ take, max_shift: 5 });
  if (url.includes('/tuned/audio')) return json({});
  if (url.includes('/tuned')) {
    if (opts.method === 'POST') return json({ status: 'queued', offset: 0 });
    polls++;
    return json(polls < 2 ? { status: 'running' } : { status: 'done', offset: 1.25, stats: { notes_tuned: 3 } });
  }
  throw new Error(`unexpected ${url}`);
};
const guides = [];
const engine = {
  loadedKey: 's|2|1',
  ctx: { decodeAudioData: async () => ({ decoded: true }) },
  placeRecording: (dec, off) => ({ placed: off, dec }),
  setGuide: (b) => guides.push(b),
};
const g = new SelfGuide(engine, 's');
g.mode = 'self';
const fit = await g.refresh(2, 1);
assert.equal(fit.ok, true);
assert.deepEqual(guides.at(-1), { placed: 1.25, dec: { decoded: true } });
assert.ok(calls.includes('POST /api/takes/s/abc123abc123/tuned?shift=2&speed=1'));
assert.ok(calls.includes('GET /api/takes/s/abc123abc123/tuned/audio?shift=2&speed=1'));
// Same key and speed again: cached, no new render request.
const n = calls.length;
await g.refresh(2, 1);
assert.equal(calls.length, n);
assert.equal(guides.at(-1).placed, 1.25);
// Back to the original singer.
g.mode = 'original';
await g.refresh(2, 1);
assert.equal(guides.at(-1), null);
// Too far from the key the take was sung in: the original singer stays, with the reason.
g.mode = 'self';
const far = await g.refresh(7, 1);
assert.equal(far.ok, false);
assert.equal(guides.at(-1), null);
// A newer request wins over a slower older one.
engine.loadedKey = 's|1|0.9';
polls = 0;
const older = g.refresh(1, 0.9);
g.mode = 'original';
const newer = g.refresh(1, 0.9);
const [ro] = await Promise.all([older.catch((e) => ({ err: e.name })), newer]);
assert.ok(ro.stale || ro.err === 'StaleLoad', JSON.stringify(ro));
assert.equal(guides.at(-1), null);
g.stop();
console.log('selftune ok');
