// Optional browser smoke. Use the same NODE_PATH and CHROME_PATH as tests/web-watch.mjs.
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { test } from 'node:test'

const platforms = ['ios', 'android', 'harmony']
const node = 'lab-sheet'
const second = 'b'.repeat(32)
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
    if (op === 'motion.fit' || op === 'motion.verify') {
      const fit = op === 'motion.fit'
      const report = {
        mode: fit ? 'fit' : 'verify',
        calibration: args.calibrate && { clock: args.calibrate, knots: 501 },
        channel: args.channel,
        unit: 'pt',
        reference: { platform: args.platform, ...args.reference },
        candidate: { platform: fit ? 'function' : args.platform, ...args.candidate },
        outcome: fit ? 'passed' : 'failed',
        reasons: fit ? [] : ['curve', 'peak'],
        model: fit
          ? {
              family: 'cubic-bezier',
              parameters: { x1: 0.225 },
              holdout: { count: 3, rmse: 0.01, maxAbs: 0.02 },
            }
          : null,
        errors: {
          durationMs: 2,
          distance: 0,
          normalizedPeak: fit ? 0.01 : 0.2,
          peak: fit ? 1 : 3,
          peakMs: 82,
        },
      }
      if (args.channel === 'opacity')
        return ok({
          report: { outcome: 'inconclusive', reasons: ['No movement <img src=x>'] },
          html: null,
          sources: {},
          playback: null,
        })
      return ok({
        report,
        html: '<!doctype html><b id="untrusted">Offline only</b>',
        playback: fit ? { format: 'simharbor-playback/v1', durationMs: 300, progress: [0, 1] } : null,
        sources: fit
          ? {
              'SimHarborMotion.swift': 'swift text',
              'SimHarborMotion.kt': 'kotlin text',
              'SimHarborMotion.ts': 'ts text',
              'other.html': 'untrusted file',
            }
          : {},
      })
    }
    if (op === 'motion.trace')
      return ok({ ...trace(args.platform), recordingId: args.recordingId, node: args.node })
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
    if (action === 'list') {
      const recordings = stored.has(platform) ? [item] : []
      if (platform === 'ios' && recordings.length) recordings.push({ ...item, recordingId: second })
      return ok({ recordings })
    }
    if (action === 'report' && args.recordingId === second)
      return ok({
        ...item,
        recordingId: second,
        nodes: [
          { id: node, ref: '#1' },
          { id: 'second-node', ref: '#2' },
        ],
      })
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
  assert.deepEqual(
    requests
      .filter((r) => r.args.operation === 'start' || r.op.endsWith('watch.start'))
      .map((r) => [r.args.targets, 'region' in r.args]),
    platforms.map(() => [[node], false]),
  )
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
  assert.deepEqual(
    await page.getByLabel('Design baseline').locator('option').evaluateAll((rows) => rows.map((r) => r.value)),
    ['auto', 'off', 'sheet', 'sheet-wrong-way', 'pair', 'pair-drift'],
  )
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
  await t.test('fit a retained target and verify a distinct recording on the same device', async () => {
    const panel = page.locator('.mw-fit')
    const device = page.getByLabel('Fitting device')
    const verify = panel.getByRole('button', { name: 'Verify replay' })
    const fit = panel.getByRole('button', { name: 'Fit reference' })
    const result = panel.locator('.mw-fit-result')
    const pin = panel.locator('.mw-fit-pin')
    const channel = page.getByLabel('Comparison channel')
    const reference = { recordingId: ids.ios, node }
    async function file(label, name) {
      const event = page.waitForEvent('download')
      await click(label)
      const download = await event
      assert.equal(download.suggestedFilename(), name)
      return readFile(await download.path(), 'utf8')
    }
    await panel.locator('summary').click()
    assert.ok(await verify.isDisabled())
    requests.length = 0
    await fit.click()
    await ready()
    assert.deepEqual(requests, [
      { path: '/local/action', op: 'motion.fit', args: { platform: 'ios', channel: 'y', reference } },
    ])
    assert.ok(await verify.isDisabled())
    assert.match(await pin.textContent(), /iOS.*Vertical.*lab-sheet.*1111111/)
    assert.match(await result.textContent(), /Passed.*cubic-bezier.*x1 = 0.225.*RMSE 1.00%.*peak 2.00%/)
    assert.equal(await page.locator('#untrusted').count(), 0)
    assert.match(await file('Fit HTML', 'motion-fit.html'), /Offline only/)
    assert.deepEqual(JSON.parse(await file('Playback JSON', 'SimHarborMotion.json')).progress, [0, 1])
    assert.equal(await file('Swift', 'SimHarborMotion.swift'), 'swift text')
    assert.equal(await file('Kotlin', 'SimHarborMotion.kt'), 'kotlin text')
    assert.equal(await file('TypeScript', 'SimHarborMotion.ts'), 'ts text')
    assert.equal(await result.locator('button').count(), 5)
    await page.getByLabel('Playback export').selectOption('display')
    await fit.click()
    await ready()
    assert.equal(requests.at(-1).args.calibrate, 'display')
    assert.match(await result.textContent(), /display ticks.*501 knots.*fresh recording/)
    await page.setViewportSize({ width: 360, height: 800 })
    assert.ok(await page.locator('dialog').evaluate((d) => d.scrollWidth === d.clientWidth))
    await device.selectOption('android')
    assert.ok(await verify.isDisabled())
    assert.equal(await result.count(), 0)
    await device.selectOption('ios')
    await page.getByLabel('iOS recording').selectOption(second)
    await ready()
    assert.ok(await verify.isEnabled())
    await channel.selectOption('opacity')
    assert.ok(await verify.isDisabled())
    assert.match(await panel.textContent(), /0.01 endpoint.*0.02 same-time/)
    assert.match(await pin.textContent(), /1111111/)
    await channel.selectOption('y')
    requests.length = 0
    await verify.click()
    await ready()
    assert.deepEqual(requests, [
      {
        path: '/local/action',
        op: 'motion.verify',
        args: { platform: 'ios', channel: 'y', reference, candidate: { recordingId: second, node } },
      },
    ])
    assert.match(await result.textContent(), /Failed.*curve.*peak.*3 pt at 82 ms/)
    assert.match(await file('Replay HTML', 'motion-verify.html'), /Offline only/)
    assert.equal(await result.locator('button').count(), 1)
    await page.getByLabel('iOS node').selectOption('second-node')
    await ready()
    assert.equal(await result.count(), 0)
    assert.match(await pin.textContent(), /1111111/)
    await channel.selectOption('opacity')
    await fit.click()
    await ready()
    assert.match(await result.textContent(), /Inconclusive.*No movement <img src=x>/)
    assert.equal(await result.locator('img,button').count(), 0)
    await page.getByLabel('iOS recording').selectOption(ids.ios)
    await ready()
    await channel.selectOption('y')
    await panel.locator('summary').click()
    await page.setViewportSize({ width: 1320, height: 900 })
  })
  await t.test(
    'scroll scenes select the native watch target and validate the sampling area before writes',
    async () => {
      await linked.uncheck()
      await page.getByLabel('iOS scene').selectOption('system-scroll')
      await page.getByLabel('Android scene').selectOption('fitted-scroll')
      await page.getByLabel('HarmonyOS scene').selectOption('linear-scroll')
      assert.ok(await page.getByText(/SimHarborMotion.json/).isVisible())
      await page.getByLabel('Limit sampling area').check()
      await page.getByLabel('Sample left').fill('0.1')
      requests.length = 0
      await click('Record all')
      await ready()
      assert.match(await page.locator('.mw-message').textContent(), /inside the window/)
      assert.equal(requests.length, 0)
      await page.getByLabel('Sample width').fill('0.8')
      await page.getByLabel('Sample top').fill('0.2')
      await page.getByLabel('Sample height').fill('0.7')
      await click('Record all')
      await ready()
      const starts = requests.filter((r) => r.args.operation === 'start' || r.op.endsWith('watch.start'))
      assert.deepEqual(
        starts.map((r) => r.args.targets),
        [['lab-sheet'], ['lab-scroll'], ['lab-scroll']],
      )
      for (const { args } of starts) assert.deepEqual(args.region, [0.1, 0.2, 0.8, 0.7])
      const actions = requests.filter((r) => r.op.endsWith('runtime.perform'))
      assert.deepEqual(
        actions.map((r) => [r.args.name, r.args.args.scene]),
        [
          ['prepareMotion', 'system-scroll'],
          ['animate', 'system-scroll'],
          ['resetMotion', undefined],
          ['animate', 'fitted-scroll'],
        ],
      )
      assert.ok(requests.indexOf(actions[0]) < requests.indexOf(starts[0]))
      assert.equal(
        requests.find((r) => r.op === 'harmony.touchrig.watch.animate').args.scene,
        'linear-scroll',
      )
      await page.getByLabel('Limit sampling area').uncheck()
      await page.getByLabel('iOS scene').selectOption('sheet')
      await linked.check()
      assert.equal(await page.getByText(/SimHarborMotion.json/).isVisible(), false)
    },
  )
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
      await page.getByLabel('HarmonyOS scene').selectOption('system-scroll')
      await page.getByLabel('Limit sampling area').check()
      await page.getByLabel('Sample width').fill('0.75')
      await screens.check()
      requests.length = 0
      await click('Record all')
      await ready()
      const scrollComparison = requests.find((r) => r.op === 'motion.compare')
      assert.ok(scrollComparison && !('baseline' in scrollComparison.args))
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
        else {
          assert.deepEqual(args.targets, [args.platform === 'ios' ? 'lab-sheet' : 'lab-scroll'])
          assert.deepEqual(args.region, [0, 0, 0.75, 1])
        }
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
