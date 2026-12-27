import assert from 'node:assert/strict';
import { test } from 'node:test';
import { encode, validRegion } from '../src/main/ets/Trace.ts';
import { Recorder } from '../src/main/ets/Recorder.ts';

const header = {
  version: 2, recordingId: 'a'.repeat(32), startEpochMs: 1700000000000, targets: ['a'],
};
const cursor = () => ({ bytes: 0, count: 0, previous: [], reason: '' });
const geom = x => [x, 50, 20, 20, 1, 0];
const sample = (t, ...observations) => ({ t, observations, width: 200, height: 100 });
const visible = { value: geom(100), goal: geom(140) };

test('normalized region, strict edge overlap and re-entry with goals', () => {
  for (const bad of [null, [], [0, 0, 0, 1], [0, 0, 1, NaN], [-1, 0, 1, 1], [0.5, 0, 0.51, 1]]) {
    assert.equal(validRegion(bad), false);
  }
  const region = [0.5, 0, 0.5, 1];
  assert.ok(validRegion(region));
  const frames = [
    visible, visible, { value: geom(90) }, { value: geom(70) }, visible,
    { value: geom(100) }, { value: geom(100), visible: false }, visible,
    { value: [100, 50, 20, 20, 0, 0] }, visible, { value: [] }, { value: [] },
    { value: geom(91) }, { value: geom(210) },
  ].map((obs, i) => sample(i, obs));
  const data = JSON.parse(encode({ ...header, region }, cursor(), frames, 'stopped'));
  assert.deepEqual(data.region, region);
  assert.deepEqual(data.frames.filter(f => f.remove).map(f => f.i), [2, 6, 8, 10, 13]);
  assert.deepEqual(data.frames[1], { i: 1, t: 1 });
  for (const i of [0, 4, 7, 9]) {
    assert.deepEqual(data.frames[i].nodes.a, visible.value);
    assert.deepEqual(data.frames[i].goals.a, visible.goal);
  }
  assert.deepEqual(data.frames[5], { i: 5, t: 5, nodes: { a: visible.value } });
  assert.deepEqual(data.frames[12].nodes.a, geom(91));
});

test('full snapshots preserve removals, resizing and idle refreshes across batches', () => {
  const state = cursor();
  let text = '';
  for (let i = 0; i < 61; i++) {
    const row = sample(i * 8, visible);
    if (i === 29 || i === 30) row.width = 90;
    text += encode(header, state, [row], i === 60 ? 'duration' : '');
  }
  const { frames } = JSON.parse(text);
  assert.equal(state.bytes, Buffer.byteLength(text));
  assert.deepEqual(frames.map(f => f.i), Array.from({ length: 61 }, (_, i) => i));
  assert.deepEqual(frames.filter(f => f.full).map(f => f.i), [0, 29, 59]);
  assert.deepEqual(frames[29], { i: 29, t: 232, full: true, nodes: {}, remove: ['a'] });
  assert.deepEqual(frames[30], { i: 30, t: 240 });
  assert.deepEqual(frames[31].goals.a, visible.goal);
  assert.deepEqual(frames[59].nodes.a, visible.value);
});

test('serial bounded writer drains every accepted sample on backpressure', async () => {
  let pending = 0, finished = 0, text = '';
  const rec = new Recorder('out', header, async (_, meta, state, batch, reason) => {
    assert.equal(++pending, 1);
    assert.ok(batch.length <= 8);
    await new Promise(resolve => setImmediate(resolve));
    const copy = structuredClone(state);
    text += encode(meta, copy, batch, reason);
    pending--;
    return copy;
  }, () => finished++);
  for (let i = 0; i < 1000; i++) rec.push(sample(i, visible));
  rec.end('stopped');
  await rec.writing;
  assert.equal(finished, 1);
  assert.equal(rec.samples, 72);
  const result = JSON.parse(text);
  assert.equal(result.frames.length, rec.samples);
  assert.equal(result.reason, 'limit');
});

test('stop during write finalizes once and failures never report success', async () => {
  for (const fail of [true, false]) {
    let text = '', finished = 0;
    const rec = new Recorder('out', header, async (_, meta, state, batch, reason) => {
      if (fail) throw new Error('disk full');
      text += encode(meta, state, batch, reason);
      return state;
    }, () => finished++);
    for (let i = 0; i < 8; i++) rec.push(sample(i, visible));
    rec.end('background');
    await rec.writing;
    assert.equal(finished, 1);
    assert.equal(rec.failed, fail);
    if (!fail) assert.equal(JSON.parse(text).reason, 'background');
  }
});

test('2000 sample and 2 MiB caps always publish a complete JSON prefix', async () => {
  for (const heavy of [false, true]) {
    const targets = heavy ? Array.from({ length: 8 }, (_, i) => 'x'.repeat(63) + i) : ['a'];
    let text = '';
    const rec = new Recorder('out', { ...header, targets }, async (_, meta, state, batch, reason) => {
      text += encode(meta, state, batch, reason);
      return state;
    }, () => {});
    for (let i = 0; i < 2050; i++) {
      const obs = heavy ? { value: geom(95 + i / 1000), goal: geom(115) } : visible;
      rec.push(sample(i * 7, ...targets.map(() => obs)));
      if ((i + 1) % 8 === 0) await rec.writing;
    }
    await rec.writing;
    const result = JSON.parse(text);
    assert.equal(result.reason, 'limit');
    assert.equal(result.frames.length, rec.samples);
    assert.ok(Buffer.byteLength(text) <= 2 * 1024 * 1024);
    if (heavy) assert.ok(rec.samples < 2000 && rec.samples > 1000);
    else assert.equal(rec.samples, 2000);
  }
});

test('duplicate and stale callbacks never sample again after timeout', async () => {
  let text = '';
  const rec = new Recorder('out', header, async (_, meta, state, batch, reason) => {
    text += encode(meta, state, batch, reason);
    return state;
  }, () => {});
  rec.push(sample(0, visible));
  for (const [stamp, elapsed] of [[120, 10], [120, 11], [119, 12], [121, 20], [123, 100], [124, 101]]) {
    if (rec.acceptRefresh(stamp, elapsed, 100)) rec.push(sample(elapsed, visible));
  }
  await rec.writing;
  const trace = JSON.parse(text);
  assert.equal(trace.reason, 'duration');
  assert.deepEqual(trace.frames.map(f => f.t), [0, 10, 20]);
});

test('the ArkUI timestamp survives jitter in callback delivery', async () => {
  let text = '';
  const rec = new Recorder('out', header, async (_, meta, state, batch, reason) => {
    text += encode(meta, state, batch, reason);
    return state;
  }, () => {});
  rec.push(sample(0, visible));
  for (const [stamp, elapsed] of [[1e9, 9], [1.016e9, 38], [1.032e9, 42], [1.08e9, 89], [1.1e9, 97]]) {
    if (rec.acceptRefresh(stamp, elapsed, 100)) rec.push(sample(rec.frameTimeMs(), visible));
  }
  await rec.writing;
  assert.deepEqual(JSON.parse(text).frames.map(f => f.t), [0, 9, 25, 41, 89]);
});
