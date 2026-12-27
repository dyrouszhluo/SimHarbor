// Exercise the real ArkTS controller with deferred sandbox I/O and no device.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { registerHooks, stripTypeScriptTypes } from 'node:module';
import { test } from 'node:test';
import { encode } from '../src/main/ets/Trace.ts';

export { validRegion } from '../src/main/ets/Trace.ts';
export { Recorder } from '../src/main/ets/Recorder.ts';
export class FrameCallback {}
export const common = {}, UIContext = {}, Header = {}, Observation = {}, Sample = {};
export const systemDateTime = { TimeType: {}, getUptime: () => 1000000 };
export const window = {
  getLastWindow: () => ({
    getWindowProperties: () => ({ windowRect: { width: 100, height: 100 } }),
    getUIContext: () => ({ px2vp: v => v, postFrameCallback() {} }),
  }),
};

let request, replies, read, unlink, writer;
export const fileIo = {
  OpenMode: {},
  access: path => path.endsWith('request.json') && !!request,
  lstat: () => ({ isFile: () => true, size: request.length }),
  readText: async () => { await read?.(); return request; },
  unlink: async () => { request = undefined; await unlink?.(); },
  open: () => ({ fd: 1 }),
  write: (_, text) => { replies.push(JSON.parse(text)); return text.length; },
  close() {},
  rename() {},
};

export async function save(_, meta, cursor, batch, reason) {
  await writer?.();
  encode(meta, cursor, batch, reason);
  return cursor;
}

const source = new URL('../src/main/ets/AnimationWatch.ets', import.meta.url);
const hooks = registerHooks({
  resolve(specifier, context, next) {
    if (context.parentURL === source.href) return { shortCircuit: true, url: import.meta.url };
    return next(specifier, context);
  },
  load(url, context, next) {
    if (url !== source.href) return next(url, context);
    return { shortCircuit: true, format: 'module', source: stripTypeScriptTypes(readFileSync(source, 'utf8')) };
  },
});

test('page handoff before and after request consumption, and while background save is pending', async t => {
  const { AnimationWatch } = await import(source.href);
  hooks.deregister();
  t.mock.timers.enable({ apis: ['setInterval', 'setTimeout'] });
  const ctx = { applicationInfo: { debug: true }, getApplicationContext: () => ({ filesDir: 'app' }) };
  const open = () => AnimationWatch.open(ctx, {
    defaults: ['card'], targets: new Map([['card', () => ({ value: [20, 20, 10, 10, 1, 0] })]]),
  });
  const start = { token: 'a'.repeat(32), recordingId: 'b'.repeat(32), operation: 'start' };
  replies = [];
  request = JSON.stringify(start);
  const original = open();
  let page;
  read = () => { page = open(); read = undefined; };
  await original.poll();
  assert.ok(request);
  assert.deepEqual(replies, []);
  original.close();
  await page.poll();
  assert.equal(replies[0].state, 'recording');

  const pending = Promise.withResolvers();
  writer = () => pending.promise;
  page.close();
  page = open();
  request = JSON.stringify({ ...start, token: 'c'.repeat(32), operation: 'stop' });
  let successor;
  unlink = async () => {
    successor = open();
    request = JSON.stringify({ ...start, token: 'd'.repeat(32), recordingId: 'e'.repeat(32) });
    unlink = undefined;
    await successor.poll();
  };
  const stop = page.poll();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(replies.length, 1);
  assert.ok(request);
  pending.resolve();
  await stop;
  assert.deepEqual(replies[1], { token: 'c'.repeat(32), recordingId: start.recordingId, state: 'finished', samples: 1 });
  await successor.poll();
  assert.equal(replies[2].state, 'recording');
  successor.close();
});
