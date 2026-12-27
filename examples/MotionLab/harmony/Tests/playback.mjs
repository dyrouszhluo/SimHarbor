import assert from 'node:assert/strict';
import { test } from 'node:test';
import { decodePlayback, interpolate, ReplayClock, scrollPixels } from '../entry/src/main/ets/pages/Playback.ts';

const file = { format: 'simharbor-playback/v1', durationMs: 250, progress: [0, 1] };
const read = changes => decodePlayback(JSON.stringify({ ...file, ...changes }));

test('scroll replay holds its last physical pixel until completion', () => {
  assert.deepEqual([0, 0.25, 0.9998, 1, 1.05].map(t => scrollPixels(t, 560)), [0, 140, 559, 560, 588]);
  assert.equal(scrollPixels(-0.25, 560), -140);
});

test('numeric playback accepts endpoints and uniformly interpolates, including overshoot', () => {
  const { progress } = read({ durationMs: 50, progress: [0, -1, 2, 0.5, 1] });
  assert.deepEqual([0, 0.125, 0.25, 0.375, 0.5, 0.75, 1].map(t => interpolate(progress, t)),
    [0, -0.5, -1, 0.5, 2, 0.5, 1]);
  assert.equal(interpolate(read({}).progress, 0.45), 0.45);
  assert.equal(read({ durationMs: 5000, progress: [...Array(600).fill(0), 1] }).progress.length, 601);
});

test('invalid, oversized and nonnumeric curves are rejected', () => {
  for (const bad of ['', 'null', '[]', '()=>0', '{"progress":[0,1]}']) assert.throws(() => decodePlayback(bad));
  assert.throws(() => read({ format: 'simharbor-playback/v2' }));
  for (const durationMs of [49, 5001, null, '100']) assert.throws(() => read({ durationMs }));
  for (const progress of [null, [], [0], [1, 1], [0, 0], [0, '0', 1], [0, null, 1], [0, -1.1, 1],
    [0, 2.1, 1], [...Array(601).fill(0), 1]]) assert.throws(() => read({ progress }));
});

test('paired playback starts exactly once on the first refresh after the layout hold', () => {
  const clock = new ReplayClock(200);
  const tick = ms => clock.advance(ms * 1e6);
  assert.deepEqual([8, 120, 207, 220, 220, 218, 236, 470].map(tick),
    [undefined, undefined, undefined, 0, undefined, undefined, 16, 250]);
  const ordinary = new ReplayClock(0);
  assert.deepEqual([8, 24, 258].map(ms => ordinary.advance(ms * 1e6)), [0, 16, 250]);
});
