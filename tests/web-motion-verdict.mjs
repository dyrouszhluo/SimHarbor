// Optional browser regression. Use web-watch.mjs's Chrome setup and FFmpeg with libx264.
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { pathToFileURL } from 'node:url'

const platforms = ['ios', 'android', 'harmony']
const ptsMs = Array.from({ length: 10 }, (_, i) => i * 100)
const points = ptsMs.slice(1).map((t) => [(t - 100) / 800, (t - 100) / 800])

async function recordings(work) {
  const clips = {}
  for (const [i, platform] of platforms.entries()) {
    // The traces agree exactly. Only Android flashes white over 20% of its screen at 500 ms.
    const file = join(work, platform + '.mp4')
    const flash =
      platform === 'android' ? ['-vf', "drawbox=x=25:y=60:w=50:h=80:c=white:t=fill:enable='eq(n,5)'"] : []
    execFileSync(process.env.FFMPEG || 'ffmpeg', [
      '-v',
      'error',
      '-f',
      'lavfi',
      '-i',
      'color=black:s=100x200:r=10:d=1',
      ...flash,
      '-threads',
      '1',
      '-c:v',
      'libx264',
      '-pix_fmt',
      'yuv420p',
      file,
    ])
    const bytes = await readFile(file)
    const recordingId = String(i + 1).repeat(32)
    const movie = {
      platform,
      recordingId,
      ptsMs,
      offsetMs: 0,
      width: 100,
      height: 200,
      durationMs: 1000,
      bytes: bytes.length,
      sha256: createHash('sha256').update(bytes).digest('hex'),
    }
    const trace = {
      platform,
      recordingId,
      node: 'lab-sheet',
      unit: ['pt', 'dp', 'vp'][i],
      samples: [...ptsMs, 1000].map((t) => ({
        t,
        value: { x: 50, y: Math.max(0, Math.min(80, (t - 100) / 10)), w: 50, h: 80, opacity: 1, rotation: 0 },
      })),
    }
    clips[platform] = { bytes, movie, trace }
  }
  return clips
}

function comparison(clips, failTrace) {
  const tracks = Object.fromEntries(
    platforms.map((k) => [
      k,
      {
        ...clips[k].trace,
        samples: points.length,
        startMs: 100,
        durationMs: 800,
        delta: 80,
        points,
      },
    ]),
  )
  const pairs = [
    ['ios', 'android'],
    ['ios', 'harmony'],
    ['android', 'harmony'],
  ].map((platforms, i) => {
    const failed = failTrace && i === 0
    return {
      platforms,
      durationDeltaMs: 0,
      maxCurveDelta: failed ? 0.2 : 0,
      atProgress: 0.5,
      outcome: failed ? 'failed' : 'passed',
      reasons: failed ? ['curve'] : [],
    }
  })
  return {
    channel: 'y',
    limits: { curve: 0.08, maxGapMs: 100, durationMs: 80 },
    tracks,
    pairs,
    outcome: failTrace ? 'failed' : 'passed',
  }
}

test('screen violations change the verdict and export exact frame evidence offline', async (t) => {
  const work = await mkdtemp(join(tmpdir(), 'simharbor-verdict-'))
  t.after(() => rm(work, { recursive: true, force: true }))
  const clips = await recordings(work)
  const { chromium } = createRequire(import.meta.url)('playwright-core')
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH,
    channel: process.env.CHROME_PATH ? undefined : 'chrome',
  })
  t.after(() => browser.close())
  const page = await browser.newPage({ viewport: { width: 1340, height: 1020 } })
  const errors = []
  let failTrace = false
  page.on('pageerror', (e) => errors.push(e.message))
  await page.route('http://127.0.0.1/**', async (route) => {
    const req = route.request()
    const path = new URL(req.url()).pathname
    const ok = (data) => route.fulfill({ json: { ok: true, data } })
    if (path === '/')
      return route.fulfill({
        contentType: 'text/html',
        body: '<!doctype html><meta charset="UTF-8"><link rel="stylesheet" href="/style.css"><link rel="stylesheet" href="/motion.css"><link rel="stylesheet" href="/motion-player.css"><button id="motion-watch" hidden>Animation Watch</button><dialog id="dialog"><div id="dialog-body"></div></dialog><div id="toast"></div>',
      })
    if (
      /^\/(?:ui|style|studio|motion(?:-[a-z-]+)?)\.(js|css)$/.test(path) ||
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
    if (path === '/local/features') return ok({ motion: true, harmony: true, screenRecording: true })
    if (path.startsWith('/local/motion/')) {
      const { movie, bytes } = clips[path.split('/')[3]]
      return route.fulfill({
        contentType: 'video/mp4',
        headers: { ETag: '"' + movie.sha256 + '"' },
        body: bytes,
      })
    }
    if (!['/local/action', '/v1/call'].includes(path)) return route.abort()
    const { op, args } = req.postDataJSON()
    if (op === 'motion.compare') return ok(comparison(clips, failTrace))
    const platform = args.platform ?? platforms.find((p) => op.startsWith(p + '.')) ?? 'ios'
    const { movie, trace } = clips[platform]
    if (op === 'motion.video') return ok({ movie })
    if (op === 'motion.trace') return ok(trace)
    const item = { recordingId: trace.recordingId, targets: [trace.node], durationMs: 1000 }
    if ((args.operation ?? op.split('.').at(-1)) === 'list') return ok({ recordings: [item] })
    return ok({ ...item, state: 'finished', retained: true, nodes: [{ id: trace.node, ref: '#1' }] })
  })
  await page.goto('http://127.0.0.1/#verdict-test-token')
  await page.evaluate(async () => {
    const { studio } = await import('/studio.js')
    await studio({
      info: {
        sandbox: { state: 'Shutdown' },
        capabilities: { 'touchrig.watch': true, 'android.touchrig.watch.list': true },
      },
    })
  })
  const click = (name) => page.getByRole('button', { name, exact: true }).click()
  const verdict = (state) => page.waitForSelector('.mw-actions .mw-badge.' + state)
  await click('Animation Watch')
  await page.waitForSelector('.mw-controls:enabled')
  await click('Compare')
  await page.waitForSelector('.mp-diff[data-state=ready]')
  const limit = page.getByLabel('Screen difference (%)', { exact: true })
  if (!(await limit.isVisible())) await page.locator('.mw-options summary').click()
  assert.equal(Number(await limit.inputValue()), 1)
  await verdict('failed')
  await limit.fill('101')
  assert.ok(await page.getByRole('button', { name: 'Save report' }).isDisabled())
  await limit.fill('10')
  await verdict('failed')
  assert.match(await page.locator('.mp-over-count').innerText(), /\b1\b/)
  await page.locator('.mp-next-over').click()
  assert.equal(await page.getByLabel('Playback position').inputValue(), '5000')
  assert.match(await page.locator('.mp-android .mp-pts').innerText(), /#6 .*500 ms/)
  const download = page.waitForEvent('download')
  await click('Save report')
  const file = join(work, 'report.html')
  await (await download).saveAs(file)
  const html = await readFile(file, 'utf8')
  assert.doesNotMatch(html, /verdict-test-token|data:video|blob:http|__MOTION_JSON__/)

  const offline = await browser.newPage({ offline: true })
  offline.on('pageerror', (e) => errors.push(e.message))
  await offline.goto(pathToFileURL(file).href)
  const report = await offline.locator('#data').evaluate((node) => JSON.parse(node.textContent))
  assert.equal(report.traceOutcome, 'passed')
  assert.equal(report.outcome, 'failed')
  assert.equal(report.visual.limit, 0.1)
  assert.equal(report.visual.sync.ios.adjustmentMs, 0)
  assert.match(await offline.locator('#visual-sync').innerText(), /HarmonyOS/)
  const bad = report.visual.states.filter((s) => s.score > report.visual.limit)
  assert.equal(bad.length, 1)
  assert.equal(bad[0].at, 0.5)
  assert.ok(Math.abs(bad[0].score - 0.2) < 0.02)
  assert.equal(bad[0].frames.android.number, 6)
  assert.equal(bad[0].frames.android.ptsMs, 500)
  for (const pair of report.pairs) {
    assert.equal(pair.traceOutcome, 'passed')
    assert.equal(pair.outcome, pair.platforms.includes('android') ? 'failed' : 'passed')
    assert.equal(pair.visual.outcome, pair.outcome)
  }
  assert.equal(await offline.locator('#graph polyline').count(), 3)
  await offline.waitForFunction(() => [...document.images].filter((img) => img.naturalWidth > 0).length >= 3)
  const shot = report.visual.shots.find((s) => report.visual.states[s.index] === bad[0])
  assert.ok(shot, 'expected screenshots of the over-limit state')
  assert.match(shot.mask, /^data:image\/png;base64,/)
  for (const platform of platforms) {
    const url = shot.images[platform]
    assert.match(url, /^data:image\/jpeg;base64,/)
    // Verify the actual pixels. A neighboring frame would miss the one-frame flash.
    const center = await offline.evaluate(async (src) => {
      const img = new Image()
      img.src = src
      await img.decode()
      const ctx = document.createElement('canvas').getContext('2d')
      ctx.drawImage(img, 0, 0, 50, 100)
      return ctx.getImageData(25, 50, 1, 1).data[0]
    }, url)
    assert.equal(center > 200, platform === 'android')
  }

  await page.getByLabel('Screen pair').selectOption('ios-harmony')
  assert.ok(await page.locator('.mp-next-over').isDisabled())
  await verdict('failed')
  await page.getByLabel('Screen pair').selectOption('all')
  await limit.fill(String(bad[0].score * 100))
  await verdict('passed')
  await limit.fill('100')
  await verdict('passed')
  assert.ok(await page.locator('.mp-next-over').isDisabled())
  await limit.fill('0')
  await verdict('failed')
  await limit.fill('100')
  await verdict('passed')
  // A permissive screen threshold cannot turn an existing trace failure into a pass.
  failTrace = true
  await click('Compare')
  await page.waitForSelector('.mp-diff[data-state=ready]')
  await verdict('failed')
  assert.deepEqual(errors, [])
})
