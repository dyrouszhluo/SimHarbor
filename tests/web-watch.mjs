// Optional browser regression. Set NODE_PATH to a directory containing playwright-core.
// CHROME_PATH=/path/to/chrome node --test tests/web-watch.mjs
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { test } from 'node:test'

const id = 'a'.repeat(32)
const android = 'android.touchrig.'
const reads = [
  'watch.list',
  'watch.status',
  'watch.report',
  'watch.frames',
  'watch.tree',
  'watch.compare',
  'motion',
]
const writes = ['watch.start', 'watch.stop', 'runtime.perform']
const report = { recordingId: id, nodes: [{ id: 'lab-sheet', ref: '#1' }], samples: 3, changedFrames: 3 }
const snapshot = {
  actions: ['animationWatch', 'animate'],
  actionSpecs: { animate: { scene: ['sheet', 'sheet-wrong-way'] } },
}

function fixture({ op, args }) {
  const key = op.startsWith(android) ? op.slice(android.length) : 'watch.' + args.operation
  switch (key) {
    case 'runtime.inspect':
    case 'runtime.perform':
      return { snapshot }
    case 'watch.list':
      return { recordings: [{ recordingId: id, targets: ['lab-sheet'], changedFrames: 3 }] }
    case 'watch.start':
    case 'watch.status':
      return { recordingId: id, state: 'recording' }
    case 'watch.stop':
    case 'watch.report':
      return { ...report, state: 'finished' }
    case 'watch.tree':
      return { ...report, tMs: 16, i: 1 }
    case 'watch.frames':
      return {
        recordingId: id,
        id: 'lab-sheet',
        frames: [
          { i: 0, tMs: 0, presentation: { y: 0, opacity: 1 }, model: null },
          { i: 1, tMs: 16, presentation: { y: -18.75, opacity: 0.5 }, model: { y: 160 } },
          { i: 2, tMs: 32, presentation: null, model: { y: 160 } },
        ],
      }
    case 'watch.compare':
      return { channels: {}, constantOffset: { aligned: false, maxDelta: { x: 0, y: 40 } } }
    case 'motion':
      return { outcome: 'inconclusive', checks: [{ id: 'one-way', outcome: 'inconclusive' }] }
    default:
      throw Error('Unexpected operation ' + op)
  }
}

test('TouchRig watch routes, receipts, sampling, device switching and read-only discovery', async (t) => {
  const { chromium } = createRequire(import.meta.url)('playwright-core')
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH,
    channel: process.env.CHROME_PATH ? undefined : 'chrome',
  })
  t.after(() => browser.close())
  const page = await browser.newPage({ viewport: { width: 390, height: 815 } })
  page.setDefaultTimeout(4000)
  const requests = []
  const errors = []
  let expired = false
  let failOnce
  page.on('pageerror', (error) => errors.push(error.message))
  // Serve only this repository's static panel and synthetic responses. No device or private URL is used.
  await page.route('**/*', async (route) => {
    const path = new URL(route.request().url()).pathname
    if (path === '/')
      return route.fulfill({
        contentType: 'text/html',
        body: '<meta charset="UTF-8"><link rel="stylesheet" href="/style.css"><button id="android-touchrig">Open</button><div id="touchrig" class="rig padded scroll"></div><dialog id="dialog"><div id="dialog-body"></div></dialog>',
      })
    if (['/style.css', '/ui.js', '/touchrig.js'].includes(path))
      return route.fulfill({
        contentType: path.endsWith('.js') ? 'text/javascript' : 'text/css',
        body: await readFile(new URL('../simharbor/web' + path, import.meta.url)),
      })
    if (path === '/v1/call') {
      const input = route.request().postDataJSON()
      requests.push(input)
      if (failOnce) {
        const code = failOnce
        failOnce = null
        if (code === 'OFFLINE') return route.abort()
        return route.fulfill({ json: { ok: false, error: { code, message: 'Action failed' } } })
      }
      if (expired && input.op === android + 'watch.status')
        return route.fulfill({
          json: { ok: true, data: { recordingId: id, state: 'finished', retained: false } },
        })
      return route.fulfill({ json: { ok: true, data: fixture(input) } })
    }
    return route.abort()
  })
  async function open(keys) {
    await page.goto('http://127.0.0.1/#fixture')
    await page.evaluate(
      async (caps) => {
        const { touchRig } = await import('/touchrig.js')
        const info = {
          scopes: ['debug'],
          sandbox: { installed: { pid: 21 } },
          capabilities: Object.fromEntries(caps.map((k) => [k, 'touchrig'])),
        }
        const panel = touchRig({ info })
        panel.configure(info)
        panel.open()
      },
      ['touchrig.watch', ...keys.map((k) => android + k)],
    )
  }
  const root = page.locator('#touchrig')
  const platform = root.getByLabel('TouchRig platform')
  const operation = root.getByLabel('TouchRig operation')
  const run = root.locator('fieldset .primary')
  const ready = () => root.locator('.rig-raw').waitFor()
  const fits = async () => assert(await root.evaluate((e) => e.scrollWidth <= e.clientWidth))
  await open(['runtime.inspect', ...reads, ...writes])
  await ready()
  assert.deepEqual(requests.at(-1), { op: 'touchrig.watch', args: { operation: 'list' } })
  await platform.selectOption('Android')
  await ready()
  assert.equal(await root.getByRole('button', { name: 'animationWatch' }).count(), 0)
  await operation.selectOption('watch.start')
  const targets = root.locator('[name=targets]')
  await targets.fill('bad,target, target')
  await run.click()
  assert.match(await root.innerText(), /only once/)
  assert.equal(requests.at(-1).op, android + 'runtime.inspect')
  await targets.fill('lab-sheet')
  await run.click()
  await ready()
  assert.deepEqual(requests.at(-1).args, { durationMs: 15000, targets: ['lab-sheet'] })
  assert.equal(await operation.inputValue(), 'watch.status')
  await root.getByLabel('Animation scene').selectOption('sheet-wrong-way')
  await root.getByRole('button', { name: 'Run scene' }).click()
  await ready()
  assert.deepEqual(requests.at(-1).args, { name: 'animate', args: { scene: 'sheet-wrong-way' } })
  await root.getByRole('button', { name: 'Stop recording' }).click()
  await ready()
  assert.equal(requests.at(-1).op, android + 'watch.stop')
  assert.deepEqual(requests.at(-1).args, { recordingId: id })
  assert.equal(await operation.inputValue(), 'watch.report')
  await root.locator('.rig-link').first().click()
  await ready()
  assert.deepEqual(requests.at(-1), {
    op: android + 'watch.frames',
    args: { recordingId: id, node: '#1', limit: 240 },
  })
  const plot = root.locator('.rig-plot')
  const slider = plot.getByRole('slider')
  await slider.press('ArrowRight')
  assert.match(await plot.innerText(), /-18.75 dp/)
  assert.match(await plot.innerText(), /160 dp/)
  await plot.getByLabel('Motion channel').selectOption('opacity')
  assert.match(await plot.innerText(), /0\.5/)
  await slider.press('ArrowRight')
  assert.equal(await plot.locator('circle').getAttribute('visibility'), 'hidden')
  await fits()
  await page.setViewportSize({ width: 320, height: 700 })
  await fits()
  await operation.selectOption('watch.compare')
  await root.getByLabel('First view').fill('#1')
  await root.getByLabel('Second view').fill('#2')
  await run.click()
  await ready()
  assert.deepEqual(requests.at(-1).args, { recordingId: id, nodes: ['#1', '#2'], tolerance: 0.5 })
  assert.match(await root.innerText(), /y drift \(dp\)/)
  await fits()
  await operation.selectOption('watch.tree')
  await root.getByLabel('Time (ms)').fill('16')
  await run.click()
  await ready()
  assert.deepEqual(requests.at(-1).args, { recordingId: id, atMs: 16 })
  await operation.selectOption('motion')
  await run.click()
  await ready()
  assert.equal(requests.at(-1).op, android + 'motion')
  assert.equal(await root.locator('h3').innerText(), 'inconclusive')
  await fits()
  await page.setViewportSize({ width: 960, height: 820 })
  await platform.selectOption('iOS')
  await root.locator('.rig-link').click()
  await ready()
  assert.deepEqual(requests.at(-1), { op: 'touchrig.watch', args: { operation: 'report', recordingId: id } })
  await root.locator('.rig-link').click()
  await ready()
  assert.match(await plot.innerText(), /0 pt/)
  await platform.selectOption('Android')
  assert.equal(await operation.inputValue(), 'motion')
  const sent = requests.filter((r) => r.requestId)
  assert.deepEqual(
    sent.map((r) => r.op),
    ['watch.start', 'runtime.perform', 'watch.stop'].map((k) => android + k),
  )
  assert.equal(new Set(sent.map((r) => r.requestId)).size, 3)
  await operation.selectOption('watch.start')
  failOnce = 'WATCH_ACTIVE'
  expired = true
  await run.click()
  await root.getByRole('button', { name: 'Recording status' }).click()
  await ready()
  assert.deepEqual(requests.at(-1), { op: android + 'watch.status', args: {} })
  await root.getByRole('button', { name: 'Collect recording' }).click()
  await ready()
  assert.equal(requests.at(-1).op, android + 'watch.stop')
  assert(requests.at(-1).requestId)
  await page.locator('#android-touchrig').click()
  const modal = page.locator('#dialog')
  await modal.locator('.rig-raw').waitFor()
  await modal.getByLabel('TouchRig operation').selectOption('watch.list')
  failOnce = 'OFFLINE'
  await modal.locator('.primary').click()
  await modal.getByText(/Could not reach/).waitFor()
  await modal.locator('.primary').click()
  await modal.locator('.rig-link').first().click()
  await modal.locator('.rig-raw').waitFor()
  assert.deepEqual(requests.at(-1), { op: android + 'watch.report', args: { recordingId: id } })
  await page.keyboard.press('Escape')
  await modal.waitFor({ state: 'hidden' })
  await open(reads)
  await platform.selectOption('Android')
  await ready()
  assert.deepEqual(
    await operation.locator('option').evaluateAll((options) => options.map((o) => o.value)),
    reads,
  )
  await operation.selectOption('watch.status')
  await run.click()
  await ready()
  assert.equal(await root.getByRole('button', { name: 'Collect recording' }).count(), 0)
  expired = false
  await run.click()
  await ready()
  assert.equal(await root.getByRole('button', { name: 'Stop recording' }).count(), 0)
  assert.deepEqual(errors, [])
})
