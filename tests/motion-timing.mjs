import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'

// The browser files are standalone ES modules, also on Node 18 without a package.json.
async function load(name) {
  const code = await readFile(new URL('../simharbor/web/motion-' + name + '.js', import.meta.url))
  return import('data:text/javascript;base64,' + code.toString('base64'))
}
const { framePlan, compareScreens } = await load('pixels')
const { judgeScreens } = await load('verdict')
const keys = ['ios', 'android', 'harmony']
const ticks = Array.from({ length: 11 }, (_, i) => 20 * i)
function run({
  lag = ticks,
  clock = 0,
  flash = [],
  flashAt = 80,
  trace = 'passed',
  mode = 'pixels',
  limit = 0.01,
} = {}) {
  const sources = keys.map((key, i) => ({
    key,
    origin: 0,
    span: 200,
    end: 220,
    movie: { ptsMs: i === 2 ? lag : ticks, uncertaintyMs: i === 2 ? clock : 0 },
  }))
  const frames = sources.map(
    ({ key, movie }) =>
      new Map(
        movie.ptsMs.map((t, i) => [
          i,
          new Uint8Array([flash.includes(key) && t === flashAt ? 255 : 0, 0, 0, 255]),
        ]),
      ),
  )
  const rows = framePlan(sources)
  const results = compareScreens({ rows, frames, grid: { width: 1, height: 1 } }, mode === 'changes', null)
  const report = {
    outcome: trace,
    pairs: [
      [0, 1],
      [0, 2],
      [1, 2],
    ].map(([a, b]) => ({ platforms: [keys[a], keys[b]], outcome: trace })),
  }
  return judgeScreens(report, { sources, results, mode, limit, status: 'complete' })
}
test('a stale screenshot retains its raw peak but cannot confirm a visual failure or pass', () => {
  const r = run({ lag: [0, 20, 40, 180, 200], flash: ['ios', 'android'] })
  const peak = r.visual.states.find((s) => s.score === 1)
  assert.equal(peak.issue, 'gap')
  assert.equal(peak.frames.harmony.gapMs, 140)
  assert.equal(r.visual.reason, 'timing')
  assert.equal(r.outcome, 'inconclusive')
  assert.equal(run({ lag: [0, 20, 40, 180, 200] }).outcome, 'inconclusive')
  assert.equal(run({ lag: [0, 20, 40, 180, 200], flash: ['android'] }).outcome, 'failed')
})
test('clock uncertainty and held frames are independent of trusted trace violations', () => {
  assert.equal(run({ clock: 74, flash: ['harmony'] }).outcome, 'inconclusive')
  assert.equal(run({ clock: 74, trace: 'failed' }).outcome, 'failed')
  const r = run({ lag: [0, 20, 100, 120, 140, 160, 180, 200], flash: ['ios', 'android'] })
  assert.equal(r.visual.states.find((s) => s.score === 1).issue, 'stale')
  assert.equal(r.outcome, 'inconclusive')
})
test('only change detection depends on the timing of its reference frame', () => {
  const delayed = { lag: [0, 120, 140, 160, 180, 200], flash: ['harmony'], flashAt: 140 }
  const changes = run({ ...delayed, mode: 'changes' })
  assert.equal(changes.visual.states.find((s) => s.score === 1).issue, 'reference')
  assert.equal(changes.outcome, 'inconclusive')
  assert.equal(run(delayed).outcome, 'failed')
  assert.equal(run({ clock: 50 }).outcome, 'passed')
})
test('timely one-frame flash fails, including when another source is unreliable', () => {
  for (const mode of ['pixels', 'changes']) {
    assert.equal(run({ mode }).outcome, 'passed')
    assert.equal(run({ mode, flash: ['harmony'] }).outcome, 'failed')
    assert.equal(run({ mode, flash: ['harmony'], limit: 1 }).outcome, 'passed')
    assert.equal(run({ mode, flash: ['android'], clock: 100 }).outcome, 'failed')
  }
})
