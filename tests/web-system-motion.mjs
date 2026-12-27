// Offline browser regression. Set NODE_PATH for playwright-core and FFMPEG for an H.264-capable FFmpeg.
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { copyFile, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { pathToFileURL } from 'node:url'

const template = await readFile(new URL('../simharbor/web/system-motion.html', import.meta.url), 'utf8')
const row = (name, outcome, ...reasons) => ({ name, outcome, reasons })
const data = {
  platform: 'android',
  node: '</script><img src=x onerror=alert(1)>',
  outcome: 'inconclusive',
  reasons: ['system-variability'],
  reference: 'reference-2',
  model: { family: 'viscous', parameters: { decay: 6.273 }, crossValidation: { rmse: 0.0021 } },
  repeats: 2,
  attemptsPerCapture: 2,
  limits: { durationMs: 20, distance: 1, peak: 2, curve: 0.03, maxGapMs: 25 },
  runs: [
    row('reference-1', 'inconclusive', 'missing frames'),
    row('reference-2', 'passed'),
    { ...row('system-repeat-1', 'failed', 'peak'), errors: { peak: 3, normalizedPeak: 0.01875 } },
    row('linear-1', 'failed', 'durationMs', 'curve'),
    row('replay-1-1', 'inconclusive', 'Sampling gap during motion'),
    { ...row('replay-1-2', 'passed'), errors: { peak: 0.5 } },
    { ...row('replay-2-1', 'passed'), errors: { peak: 0.1 } },
    row('../reference-1', 'passed'),
    row('https://example.org/linear-1', 'failed'),
  ],
}

test('system motion review opens offline and compares actual local videos', async (t) => {
  const { chromium } = createRequire(import.meta.url)('playwright-core')
  const dir = await mkdtemp(join(tmpdir(), 'motion-review-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH,
    channel: process.env.CHROME_PATH ? undefined : 'chrome',
  })
  t.after(() => browser.close())
  const page = await browser.newPage()
  page.setDefaultTimeout(5000)
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.route(/^https?:/, (route) => {
    errors.push(route.request().url())
    return route.abort()
  })
  async function open(report) {
    const file = join(dir, 'index.html')
    const json = JSON.stringify(report).replaceAll('<', '\\u003c')
    await writeFile(
      file,
      template.replace('__RUN_JSON__', () => json),
    )
    await page.goto(pathToFileURL(file).href)
    for (const width of [360, 768, 1280]) {
      await page.setViewportSize({ width, height: 820 })
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    }
  }
  await open(data)
  assert.equal(await page.locator('#screens').isVisible(), false)
  assert.equal(await page.locator('img').count(), 0)
  assert.ok((await page.textContent('#target')).includes(data.node))
  assert.match(await page.textContent('#why'), /基准稳定/)
  assert.match(await page.textContent('#linear'), /符合预期/)
  assert.equal(await page.textContent('#count'), '2 / 2')
  assert.match(await page.textContent('#quality'), /三折内部交叉验证 RMSE 0\.21%/)
  assert.match(await page.textContent('#peaks'), /3 dp.*0\.5 dp/)
  assert.equal(await page.locator('#warning').isVisible(), false)
  assert.match(await page.textContent('#runs'), /3 dp/)
  const paths = await page.locator('a').evaluateAll((links) => links.map((a) => a.getAttribute('href')))
  assert.ok(paths.includes('reference-1/fit.json'))
  assert.ok(paths.includes('replay-1-1/verification.json'))
  assert.ok(paths.includes('linear-1/index.html'))
  assert.ok(paths.includes('reference-2/SimHarborMotion.kt'))
  assert.equal(paths.filter((p) => !p.includes('/') && p.endsWith('.json')).length, 8)
  assert.ok(paths.every((p) => !/[:]|\.\./.test(p)))
  await open({ ...data, reference: '../reference-2', outcome: 'incomplete', reasons: [] })
  assert.equal(await page.locator('#fit').isVisible(), false)
  assert.match(await page.textContent('#overall'), /未完成/)

  await open({ ...data, outcome: 'passed', reasons: [], runs: [row('linear-1', 'failed', 'durationMs')] })
  assert.equal(await page.textContent('#overall'), '证据不足')
  assert.doesNotMatch(await page.textContent('#runs'), /符合预期/)
  assert.match(await page.textContent('#runs'), /时长差超限/)
  assert.equal(await page.textContent('#linear'), '未通过')
  await open({
    ...data,
    outcome: 'inconclusive',
    traceOutcome: 'passed',
    reasons: ['screen'],
    screenFailure: { code: 'CAPTURE_FAILED' },
  })
  assert.equal(await page.textContent('#overall'), '证据不足')
  assert.equal(await page.locator('#warning').innerText(), '未完成录屏，以下仅为属性测量')
  assert.match(await page.textContent('#limits'), /属性判定 · 通过/)
  assert.match(await page.textContent('#why'), /CAPTURE_FAILED/)
  assert.equal(await page.locator('#screens').isVisible(), false)
  const first = join(dir, 'screen-system.mp4')
  execFileSync(process.env.FFMPEG || 'ffmpeg', [
    '-loglevel',
    'error',
    '-f',
    'lavfi',
    '-i',
    'testsrc2=size=96x160:rate=30:duration=2',
    '-an',
    '-c:v',
    'libx264',
    '-threads',
    '1',
    '-pix_fmt',
    'yuv420p',
    first,
  ])
  await copyFile(first, join(dir, 'screen-replay.mp4'))
  const track = {
    outcome: 'passed',
    durationMs: 900,
    points: [
      [0, 0],
      [33.3, 5],
      [100, 8],
      [900, 30],
    ],
  }
  const screens = {
    reference: { ...track, onsetPtsMs: 200 },
    candidate: { ...track, onsetPtsMs: 500 },
    comparison: { outcome: 'passed', peakPx: 2.2, peakMs: 88 },
  }
  await open({ ...data, screens })
  const videos = page.locator('#screens video')
  const seek = page.locator('#seek')
  await page.locator('#peak').click()
  assert.equal(await seek.inputValue(), '88')
  const times = () => videos.evaluateAll((items) => items.map((v) => Math.round(v.currentTime * 1000)))
  assert.deepEqual(await times(), [288, 588])
  await page.locator('#prev').click()
  assert.equal(await seek.inputValue(), '33.3')
  await page.locator('#next').click()
  assert.deepEqual(await times(), [300, 600])
  await page.locator('#rate').selectOption('0.25')
  await page.locator('#play').click()
  await page.waitForFunction(() => Number(document.querySelector('#seek').value) > 140)
  await page.locator('#play').click()
  assert.ok(await videos.evaluateAll((vs) => vs.every((v) => v.paused && v.muted && v.playbackRate === 0.25)))
  await seek.scrollIntoViewIfNeeded()
  const box = await seek.boundingBox()
  await page.mouse.click(box.x + box.width * 0.8, box.y + box.height / 2)
  assert.ok(Number(await seek.inputValue()) > 650)
  await open({
    ...data,
    screens: { ...screens, candidate: { outcome: 'inconclusive', reasons: ['no onset'] } },
  })
  await page.waitForFunction(() => document.querySelector('#syncInfo').textContent.includes('独立播放'))
  assert.match(await page.textContent('#screens'), /no onset/)
  assert.equal(await seek.isVisible(), false)
  assert.ok(await videos.evaluateAll((vs) => vs.every((v) => v.controls)))
  await copyFile(first, join(dir, 'screen-paired.mp4'))
  const paired = {
    method: 'simctl',
    unit: 'px',
    outcome: 'failed',
    reasons: ['peak'],
    width: 96,
    height: 160,
    frameCount: 60,
    detectedFrames: 60,
    firstPtsMs: 100,
    endPtsMs: 400,
    peakPx: 7,
    peakPtsMs: 200,
    centerOutcome: 'failed',
    sameFrame: true,
    timing: {
      systemBandPx: 1, replayBandPx: 1,
      onset: { systemPtsMs: 100, replayPtsMs: 100, frameDifference: 0, timeDifferenceMs: 0 },
      settle: { systemPtsMs: 400, replayPtsMs: 366.667, frameDifference: -1, timeDifferenceMs: -33.333 },
    },
    exactPixels: true,
    pixels: {
      region: [0, 32, 96, 96], pixelsPerHalf: 4608, framesCompared: 12, framesDifferent: 10,
      maxChangedPixels: 90, peakPtsMs: 200, samples: [[166.667, 0], [200, 90]],
    },
    rmsePx: 3.5,
    crossings: [
      { percent: 25, frameDifference: -1, timeDifferenceMs: -33.33 },
      { percent: 50, systemPtsMs: 300, replayPtsMs: 300, frameDifference: 0, timeDifferenceMs: 0 },
      { percent: 75, frameDifference: 1, timeDifferenceMs: 33.33 },
    ],
    overLimitFrames: 1,
    startErrorPx: 0,
    endErrorPx: 0,
    deltaSystemPx: -80,
    deltaReplayPx: -80,
    limits: { peakPx: 5, maxGapMs: 50 },
    maxGapMs: 33.334,
    points: Array.from({ length: 10 }, (_, i) => [
      Number((100 + (i * 1000) / 30).toFixed(3)),
      120 - i * 9,
      120 - i * 9 + (i === 3 ? -7 : 0),
    ]),
  }
  await open({
    ...data,
    outcome: 'failed',
    reasons: ['paired'],
    paired,
    screens,
    screenMethod: 'screenrecord',
  })
  assert.match(await page.textContent('#why'), /同屏/)
  assert.match(await page.textContent('#pairedVerdict'), /未通过/)
  assert.match(await page.textContent('#pairedLimits'), /5 px/)
  assert.match(await page.textContent('#pairedLimits'), /超限 1\/10/)
  assert.match(await page.textContent('#pairedCrossings'), /25% 早1 帧.*50% 同帧.*75% 晚1 帧/)
  assert.match(await page.textContent('#screenMethod'), /screenrecord/)
  assert.match(await page.textContent('#pairedSource'), /simctl/)
  assert.ok((await page.locator('#residuals line').count()) >= paired.points.length)
  const pairedVideo = page.locator('#pairedVideo')
  const pairedSeek = page.locator('#pairedSeek')
  const mediaTime = () => pairedVideo.evaluate((v) => Math.round(v.currentTime * 1000))
  async function detailAt(i) {
    const canvas = page.locator('#pairedDetail[data-sample="' + i + '"]')
    await canvas.waitFor({ state: 'visible' })
    assert.equal(await canvas.evaluate((e) => e.getContext('2d').imageSmoothingEnabled), false)
    const t = await pairedVideo.evaluate((v) => 1000 * v.currentTime)
    const pts = Number((await pairedSeek.getAttribute('aria-valuetext')).split(' ')[0])
    assert.ok(t >= pts - .01 && t < pts + .15)
  }
  assert.match(await page.innerText('#timingSummary'), /同帧验收.*起步同帧.*到位早1 帧/)
  await page.locator('#timingSummary').click()
  for (const [label, sample] of [['左到位', 9], ['右到位', 8], ['50%', 6], ['起步', 0]]) {
    await page.locator('#timingJumps').getByRole('button', { name: label, exact: true }).click()
    await detailAt(sample)
  }
  await page.locator('#pairedPeak').click()
  await detailAt(3)
  assert.match(await page.innerText('#pixelSummary'), /严格像素验收.*10\/12/)
  assert.match(await page.innerText('#pixelCount'), /90 \/ 4608/)
  assert.equal(await mediaTime(), 200)
  assert.match(await page.textContent('#pairedValue'), /-7 px/)
  await page.locator('#pairedPrev').click()
  await detailAt(2)
  assert.match(await page.innerText('#pixelCount'), / 0 \/ 4608/)
  assert.equal(await mediaTime(), 167)
  await page.locator('#pairedNext').click()
  await detailAt(3)
  assert.equal(await mediaTime(), 200)
  await page.locator('#peak').click()
  assert.deepEqual(await times(), [288, 588])
  assert.equal(await mediaTime(), 200)
  await page.locator('#pairedRate').selectOption('0.1')
  await page.locator('#pairedPlay').click()
  await page.waitForFunction(() => !document.getElementById('pairedVideo').paused)
  await page.locator('#pairedPlay').click()
  assert.ok(await pairedVideo.evaluate((v) => v.paused))
  assert.equal(await mediaTime(), Math.round(paired.points[Number(await pairedSeek.inputValue())][0]))
  await pairedSeek.focus()
  await page.keyboard.press('End')
  assert.equal(await mediaTime(), 400)
  await page.locator('#pairedRate').selectOption('0.5')
  assert.equal(await page.textContent('#pairedPlay'), '重播')
  await page.locator('#pairedPlay').click()
  await page.waitForFunction(() => document.getElementById('pairedPlay').textContent === '暂停')
  await page.waitForFunction(() => document.getElementById('pairedPlay').textContent === '重播')
  assert.ok(await pairedVideo.evaluate((v) => v.paused && v.muted && v.playbackRate === 0.5))
  assert.deepEqual(await times(), [288, 588])
  const graph = await page.locator('#residuals').boundingBox()
  await page.mouse.click(graph.x + graph.width * 0.33, graph.y + graph.height / 2)
  assert.equal(await mediaTime(), 200)
  await pairedSeek.scrollIntoViewIfNeeded()
  const thumb = await pairedSeek.boundingBox()
  await page.mouse.move(thumb.x + thumb.width * 0.33, thumb.y + thumb.height / 2)
  await page.mouse.down()
  await page.mouse.move(thumb.x + thumb.width * 0.9, thumb.y + thumb.height / 2, { steps: 4 })
  await page.mouse.up()
  assert.ok((await mediaTime()) > 330)
  const alternative = { ...paired, name: 'screen-paired-1-2', peakPx: 6 }
  await copyFile(first, join(dir, alternative.name + '.mp4'))
  await open({
    ...data,
    paired: { ...paired, name: 'screen-paired-2-1' },
    pairedAttempts: [
      alternative,
      { ...paired, name: 'screen-paired-2-1' },
      { ...paired, name: '../screen-paired-1-2' },
    ],
  })
  const rounds = page.locator('#pairedRounds a')
  assert.equal(await rounds.count(), 2)
  assert.match(await rounds.nth(1).textContent(), /判定依据/)
  await rounds.first().click()
  await page.waitForURL(/round=screen-paired-1-2#paired/)
  assert.match(await page.textContent('#pairedStats'), /峰值 6 px/)
  assert.equal(await page.locator('#pairedMovie').getAttribute('href'), alternative.name + '.mp4')
  await open({
    ...data,
    source: 'paired-from',
    fitOutcome: 'passed',
    runs: [row('reference-2', 'passed')],
    paired: { ...paired, name: 'screen-paired-1-1' },
    pairedAttempts: [{ ...paired, outcome: 'passed' }, paired],
  })
  assert.match(await page.textContent('#target'), /已有参考.*新同屏实测/)
  assert.equal(await page.textContent('#count'), '1 / 2')
  assert.equal(await page.textContent('#linear'), '未测')
  assert.match(await page.textContent('#method'), /未重跑独立属性/)
  await open({
    ...data,
    paired: { ...paired, component: { skippedWhileBusy: 3, maxLatencyMs: 25, maxCompletionGapMs: 38 } },
  })
  assert.match(await page.textContent('#pairedContext'), /组件快照.*未测量屏幕合成/)
  assert.match(await page.textContent('#pairedSource'), /忙时跳过 3 次.*25 ms.*38 ms/)
  await open({ ...data, paired: { outcome: 'inconclusive', reasons: ['missing frames'] } })
  assert.equal(await page.locator('#screens').isVisible(), false)
  assert.equal(await page.locator('#pairedTools').isVisible(), false)
  assert.equal(await page.locator('#detail').isVisible(), false)
  assert.ok(await pairedVideo.evaluate((v) => v.controls))
  assert.match(await page.textContent('#pairedReason'), /missing frames/)
  await open({
    ...data,
    traceOutcome: 'passed',
    reasons: ['paired'],
    pairedFailure: { code: 'CAPTURE_FAILED' },
  })
  assert.equal(await page.locator('#paired').isVisible(), false)
  assert.match(await page.textContent('#warning'), /仅为属性测量/)
  assert.match(await page.textContent('#why'), /CAPTURE_FAILED/)
  // Optional trusted local evidence. Never render inside the original capture directory.
  if (process.env.IOS_FULL) {
    for (const file of ['run.json', 'screen-system.mp4', 'screen-replay.mp4']) {
      await copyFile(join(process.env.IOS_FULL, file), join(dir, file))
    }
    const report = JSON.parse(await readFile(join(dir, 'run.json'), 'utf8'))
    const { reference, candidate, comparison } = report.screens
    await open(report)
    assert.equal(await page.textContent('#linear'), '符合预期')
    const peaks = await page.textContent('#peaks')
    const baseline = report.runs.find((r) => r.name.startsWith('system-repeat-') && r.errors)
    const replays = report.runs.filter((r) => r.name.startsWith('replay-') && r.errors)
    for (const value of [baseline.errors.peak, Math.max(...replays.map((r) => r.errors.peak))]) {
      assert.ok(peaks.includes(Number(value.toFixed(5)) + ' pt'))
    }
    assert.equal(await page.locator('#prev').isDisabled(), true)
    await page.locator('#peak').click()
    assert.equal(Number(await seek.inputValue()), comparison.peakMs)
    assert.deepEqual(
      await times(),
      [reference, candidate].map((s) => Math.round(s.onsetPtsMs + comparison.peakMs)),
    )
    await page.locator('#prev').click()
    const prior = reference.points.filter(([ms]) => ms < comparison.peakMs).at(-1)[0]
    assert.equal(Number(await seek.inputValue()), prior)
    await page.locator('#next').click()
    assert.equal(Number(await seek.inputValue()), reference.points.find(([ms]) => ms > prior)[0])
    await page.waitForFunction(() =>
      [...document.querySelectorAll('#screens video')].every((v) => !v.seeking && v.readyState >= 2),
    )
    await page.locator('#rate').selectOption('0.25')
    await page.locator('#play').click()
    await page.waitForFunction(
      () => Number(document.querySelector('#seek').value) === Number(document.querySelector('#seek').max),
    )
    assert.ok(await videos.evaluateAll((vs) => vs.every((v) => v.paused && !v.error)))
    assert.equal(await page.locator('#next').isDisabled(), true)
  }
  if (process.env.PAIRED_RUN) {
    for (const file of ['run.json', 'screen-paired.mp4']) {
      await copyFile(join(process.env.PAIRED_RUN, file), join(dir, file))
    }
    const report = JSON.parse(await readFile(join(dir, 'run.json'), 'utf8'))
    await open(report)
    const { peakPtsMs, points } = report.paired
    await page.locator('#pairedPeak').click()
    assert.equal(await mediaTime(), Math.round(peakPtsMs))
    const index = points.findIndex(([pts]) => pts === peakPtsMs)
    await detailAt(index)
    assert.equal(Number(await pairedSeek.inputValue()), index)
    if (index > 0) {
      await page.locator('#pairedPrev').click()
      await detailAt(index - 1)
      assert.equal(await mediaTime(), Math.round(points[index - 1][0]))
    }
    await page.waitForFunction(() => {
      const v = document.getElementById('pairedVideo')
      return !v.seeking && v.readyState >= 2 && v.videoWidth > 0
    })
  }
  assert.deepEqual(errors, [])
})
