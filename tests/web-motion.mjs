// Optional browser smoke. Use the same NODE_PATH and CHROME_PATH as tests/web-watch.mjs.
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { test } from 'node:test'

const platforms = ['ios', 'android', 'harmony']
const node = 'lab-sheet'
const ids = Object.fromEntries(platforms.map((p, i) => [p, String(i + 1).repeat(32)]))
const geometry = (y) => ({ x: 100, y, w: 40, h: 20, opacity: 1, rotation: 0 })
function trace(platform) {
  return {
    platform,
    recordingId: ids[platform],
    node,
    unit: { ios: 'pt', android: 'dp', harmony: 'vp' }[platform],
    samples: [0, 0, 30, 80, 100, 100].map((y, i) => ({ t: i * 50, value: geometry(y) })),
  }
}
function comparison() {
  const tracks = {}
  for (const p of platforms)
    tracks[p] = {
      ...trace(p),
      samples: 4,
      startMs: 50,
      durationMs: 150,
      delta: 100,
      points: [
        [0, 0],
        [1 / 3, 0.3],
        [2 / 3, 0.8],
        [1, 1],
      ],
    }
  return {
    channel: 'y',
    limits: { curve: 0.08, maxGapMs: 100, durationMs: 80 },
    outcome: 'passed',
    tracks,
    pairs: [
      [0, 1],
      [0, 2],
      [1, 2],
    ].map((indices) => ({
      platforms: indices.map((i) => platforms[i]),
      durationDeltaMs: 0,
      maxCurveDelta: 0.02,
      atProgress: 0.5,
      outcome: 'passed',
      reasons: [],
    })),
  }
}

test('three-way capture, manual continuation, geometry playback, report, offline recovery and scopes', async (t) => {
  const { chromium } = createRequire(import.meta.url)('playwright-core')
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH,
    channel: process.env.CHROME_PATH ? undefined : 'chrome',
  })
  t.after(() => browser.close())
  const page = await browser.newPage({ viewport: { width: 1320, height: 900 } })
  page.setDefaultTimeout(30000)
  const movies = new Map(),
    downloads = []
  const requests = [],
    errors = [],
    active = new Set(),
    stored = new Set()
  let offline = false,
    harmony = true
  page.on('pageerror', (e) => errors.push(e.message))
  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url())
    const path = url.pathname
    const ok = (data) => route.fulfill({ json: { ok: true, data } })
    if (path === '/')
      return route.fulfill({
        contentType: 'text/html',
        body: '<!doctype html><meta charset="UTF-8"><link rel="stylesheet" href="/style.css"><link rel="stylesheet" href="/motion.css"><link rel="stylesheet" href="/motion-player.css"><button id="motion-watch" hidden>Animation Watch</button><dialog id="dialog"><div id="dialog-body"></div></dialog><div id="toast"></div>',
      })
    if (
      /^\/(?:ui|style|studio|motion|motion-player|motion-diff|motion-pixels|motion-verdict)\.(?:css|js)$/.test(
        path,
      ) ||
      path === '/motion-template.txt'
    ) {
      const file = path === '/motion-template.txt' ? '/motion-comparison.html' : path
      return route.fulfill({
        contentType: file.endsWith('.js')
          ? 'text/javascript'
          : file.endsWith('.css')
            ? 'text/css'
            : 'text/plain',
        body: await readFile(new URL('../simharbor/web' + file, import.meta.url)),
      })
    }
    if (path === '/local/features') return ok({ motion: true, harmony, screenRecording: true })
    if (path.startsWith('/local/motion/')) {
      downloads.push({ path, authorization: route.request().headers().authorization })
      const movie = movies.get(path)
      if (!movie) return route.abort()
      return route.fulfill({
        contentType: 'video/mp4',
        headers: { ETag: '"' + movie.sha256 + '"' },
        body: movie.platform,
      })
    }
    if (!['/local/action', '/v1/call'].includes(path)) return route.abort()
    const input = route.request().postDataJSON()
    requests.push({ path, ...input })
    const { op, args } = input
    if (op === 'motion.trace') return ok(trace(args.platform))
    if (op === 'motion.compare') {
      if (offline) return route.abort()
      const report = comparison()
      if (movies.size) {
        report.outcome = 'inconclusive'
        Object.assign(report.tracks.android, { points: [], reason: 'Incomplete trace' })
        for (const pair of report.pairs) if (pair.platforms.includes('android')) pair.outcome = 'inconclusive'
      }
      return ok(report)
    }
    if (op === 'motion.capture.status') return ok({ recordingId: null })
    if (op === 'motion.video') {
      const movie = movies.get('/local/motion/' + args.platform + '/' + args.recordingId + '.mp4')
      return ok({ movie: movie ?? null })
    }
    if (op.endsWith('runtime.perform')) return ok({})
    const platform = args.platform ?? platforms.find((p) => op.startsWith(p + '.')) ?? 'ios'
    const action = args.operation || op.split('.').at(-1)
    if (op === 'motion.capture.start') ids[platform] = ids[platform].replace(/^./, 'a')
    if (op === 'motion.capture.stop') {
      const recordingId = ids[platform]
      movies.set('/local/motion/' + platform + '/' + recordingId + '.mp4', {
        platform,
        recordingId,
        bytes: platform.length,
        sha256: createHash('sha256').update(platform).digest('hex'),
        ptsMs: [0, 100, 200],
        offsetMs: 0,
        durationMs: 300,
        uncertaintyMs: 10,
      })
    }
    const item = { recordingId: ids[platform], targets: [node], durationMs: 250 }
    if (action === 'list') return ok({ recordings: stored.has(platform) ? [item] : [] })
    if (action === 'start') active.add(platform)
    if (action === 'stop') {
      active.delete(platform)
      stored.add(platform)
    }
    if (action === 'status' && !active.has(platform) && !stored.has(platform))
      return route.fulfill({
        json: { ok: false, error: { code: 'WATCH_NOT_FOUND', message: 'No recording' } },
      })
    return ok({
      ...item,
      state: active.has(platform) ? 'recording' : 'finished',
      retained: !active.has(platform),
      nodes: [{ id: node, ref: '#1' }],
    })
  })

  const click = (name) => page.getByRole('button', { name, exact: true }).click()
  const ready = () => page.waitForSelector('.mw-controls:enabled')
  async function open() {
    await page.goto('http://127.0.0.1/#fixture')
    await page.evaluate(async () => {
      const { studio } = await import('/studio.js')
      const caps = [
        'touchrig.watch',
        'runtime.perform',
        'android.touchrig.runtime.perform',
        'android.touchrig.watch.list',
        'android.touchrig.watch.start',
        'android.touchrig.watch.stop',
      ]
      await studio({
        info: {
          sandbox: { state: 'Booted', installed: { pid: 1 } },
          capabilities: Object.fromEntries(caps.map((k) => [k, 'touchrig'])),
        },
      })
    })
    await click('Animation Watch')
    await ready()
  }
  await open()
  const linked = page.getByLabel('Link scenes')
  assert.ok(await linked.isChecked())
  await page.getByLabel('Android scene').selectOption('pair')
  assert.equal(await page.getByLabel('iOS scene').inputValue(), 'pair')
  assert.equal(await page.getByLabel('HarmonyOS scene').inputValue(), 'pair')
  await linked.uncheck()
  await page.getByLabel('iOS scene').selectOption('sheet')
  assert.equal(await page.getByLabel('Android scene').inputValue(), 'pair')
  await linked.check()
  assert.equal(await page.getByLabel('Android scene').inputValue(), 'sheet')
  assert.equal(await page.getByLabel('HarmonyOS scene').inputValue(), 'sheet')
  const screens = page.getByLabel('Record screens')
  assert.equal(await screens.isChecked(), false)
  await click('Record all')
  await ready()
  assert.equal(
    requests.some((r) => r.op.startsWith('motion.capture.')),
    false,
  )
  assert.deepEqual(downloads, [])
  const writes = requests.filter((r) => r.op.startsWith('harmony.') && r.args.requestId)
  assert.deepEqual(
    writes.map((r) => r.op),
    ['harmony.touchrig.watch.start', 'harmony.touchrig.watch.animate', 'harmony.touchrig.watch.stop'],
  )
  for (const r of writes) {
    assert.equal(r.path, '/local/action')
    assert.match(r.args.requestId, /^[a-f0-9]{32}$/)
    if (!r.op.endsWith('.start')) assert.equal(r.args.recordingId, ids.harmony)
  }
  assert.equal(new Set(writes.map((r) => r.args.requestId)).size, 3)
  const compare = requests.find((r) => r.op === 'motion.compare')
  for (const p of platforms) assert.deepEqual(compare.args[p], { recordingId: ids[p], node })
  assert.equal(compare.args.curve, 0.08)
  assert.equal(compare.args.baseline, 'sheet')
  assert.equal(await page.locator('.mp-lane').count(), 3)
  await page.locator('.mw-jump').first().click()
  assert.equal(await page.getByLabel('Playback position').inputValue(), '5000')
  await click('Next sample')
  assert.ok(Number(await page.getByLabel('Playback position').inputValue()) > 5000)
  const dl = page.waitForEvent('download')
  await click('Save report')
  const html = await readFile(await (await dl).path(), 'utf8')
  assert.ok(html.includes(ids.harmony) && !html.includes('__MOTION_JSON__') && !html.includes('#fixture'))
  const saved = JSON.parse(html.match(/id="data">(.+?)<\/script>/s)[1])
  assert.equal(saved.traceOutcome, 'passed')
  assert.equal(saved.outcome, 'inconclusive')
  assert.equal(saved.visual.reason, 'missing')
  await click('Original time')
  await page.getByLabel('Include idle').check()
  await page.getByLabel('Playback speed').selectOption('0.25×')
  await click('Play')
  await click('Pause')
  await page.setViewportSize({ width: 360, height: 740 })
  await page.getByLabel('HarmonyOS scene').selectOption('manual')
  await click('Start HarmonyOS')
  await ready()
  await click('Close')
  await click('Animation Watch')
  await ready()
  await click('Stop HarmonyOS')
  await ready()
  assert.equal(active.size, 0)
  assert.equal(await page.locator('dialog').evaluate((d) => d.scrollWidth === d.clientWidth), true)
  offline = true
  await click('Compare')
  await ready()
  assert.ok(await page.locator('.mw-message.mw-problem').isVisible())
  assert.equal(await page.locator('.mw-pair').count(), 0)
  offline = false
  await click('Compare')
  await ready()
  assert.equal(await page.locator('.mw-pair').count(), 3)
  await t.test(
    'record screens binds each video to its new recording even with an incomplete trace',
    async () => {
      // Exercise the authenticated MP4 request and blob binding. Decode is tested in web-motion-player.mjs.
      await page.evaluate(() => {
        Object.defineProperty(HTMLVideoElement.prototype, 'src', {
          set(url) {
            this.dataset.blob = url
          },
        })
      })
      await page.setViewportSize({ width: 1320, height: 900 })
      await page.getByLabel('HarmonyOS scene').selectOption('sheet')
      await screens.check()
      requests.length = 0
      await click('Record all')
      await ready()
      const captures = requests.filter((r) => r.op.startsWith('motion.capture.'))
      assert.deepEqual(
        captures.map((r) => [r.op, r.args.platform]),
        platforms.flatMap((p) => [
          ['motion.capture.start', p],
          ['motion.capture.stop', p],
        ]),
      )
      for (const { op, path, args } of captures) {
        assert.equal(path, '/local/action')
        assert.match(args.requestId, /^[a-f0-9]{32}$/)
        if (op.endsWith('.stop')) assert.equal(args.recordingId, ids[args.platform])
        else assert.deepEqual(args.targets, [node])
      }
      assert.deepEqual(
        requests.filter((r) => r.op === 'motion.video').map((r) => r.args),
        platforms.map((platform) => ({ platform, recordingId: ids[platform] })),
      )
      assert.deepEqual(
        downloads,
        platforms.map((p) => ({
          path: '/local/motion/' + p + '/' + ids[p] + '.mp4',
          authorization: 'Bearer fixture',
        })),
      )
      const comparison = requests.find((r) => r.op === 'motion.compare')
      for (const p of platforms) assert.deepEqual(comparison.args[p], { recordingId: ids[p], node })
      assert.ok(await page.getByRole('button', { name: 'Align complete traces' }).isVisible())
      const videoBodies = () =>
        page
          .locator('.mp-screen video')
          .evaluateAll((videos) => Promise.all(videos.map(async (v) => (await fetch(v.dataset.blob)).text())))
      assert.deepEqual(await videoBodies(), platforms)
      await click('Align complete traces')
      assert.deepEqual(await videoBodies(), ['ios', 'harmony'])
      await click('Original time')
      assert.deepEqual(await videoBodies(), platforms)
    },
  )
  movies.clear()
  harmony = false
  await page.goto('about:blank')
  requests.length = 0
  await open()
  assert.equal(await page.getByLabel('Include HarmonyOS').isDisabled(), true)
  assert.equal(
    requests.some((r) => r.op.startsWith('harmony.')),
    false,
  )
  assert.deepEqual(errors, [])
})
