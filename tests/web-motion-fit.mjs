// Offline, no device or web server. Set NODE_PATH to a directory containing playwright-core.
import assert from 'node:assert/strict'
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { pathToFileURL } from 'node:url'

const template = await readFile(new URL('../simharbor/web/motion-fit.html', import.meta.url), 'utf8')
const scores = { count: 2, rmse: 0.01, meanAbs: 0.008, maxAbs: 0.012, peakAt: 0.5 }
const model = {
  family: 'cubic-bezier',
  parameters: { x1: 0.1, y1: 0.2, x2: 0.6, y2: 1 },
  training: scores,
  holdout: { ...scores, count: 1 },
}

function report(mode) {
  const fit = mode === 'fit'
  return {
    mode,
    outcome: fit ? 'passed' : 'failed',
    channel: 'y',
    unit: 'pt',
    reference: {
      platform: 'ios',
      recordingId: '1'.repeat(32),
      node: 'lab-sheet',
      durationMs: 300,
      delta: -160,
      points: [
        [0, 0],
        [60, -20],
        [150, -110],
        [300, -160],
      ],
    },
    candidate: {
      platform: fit ? 'function' : 'android',
      recordingId: fit ? null : '2'.repeat(32),
      node: '</script><img src=x onerror=alert(1)>',
      durationMs: fit ? 300 : 250,
      delta: -160,
      points: [
        [0, 0],
        [60, -20],
        [150, fit ? -109.5 : -80],
        [fit ? 300 : 250, -160],
      ],
    },
    limits: { durationMs: 20, distance: 1, curve: 0.03, peak: 2 },
    errors: {
      durationMs: fit ? 0 : 50,
      distance: 0,
      peak: fit ? 0.5 : 30,
      peakMs: 150,
      rmse: fit ? 0.15 : 10,
      normalizedPeak: fit ? 0.003 : 0.1875,
    },
    model: fit ? model : null,
    candidates: fit ? [model] : [],
    heldIndices: fit ? [2] : [],
    features: { overshoot: 0, peakSpeed: 320 },
  }
}

test('offline motion fitting and verification', async (t) => {
  const { chromium } = createRequire(import.meta.url)('playwright-core')
  const folder = await mkdtemp(join(tmpdir(), 'motion-fit-'))
  t.after(() => rm(folder, { recursive: true, force: true }))
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH,
    channel: process.env.CHROME_PATH ? undefined : 'chrome',
  })
  t.after(() => browser.close())
  const page = await browser.newPage()
  page.setDefaultTimeout(5000)
  const errors = [],
    external = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.route(/^https?:/, (route) => {
    external.push(route.request().url())
    return route.abort()
  })
  const seek = page.locator('#seek')
  for (const mode of ['fit', 'verify']) {
    const data = report(mode)
    const file = join(folder, mode + '.html')
    const json = JSON.stringify(data).replaceAll('<', '\\u003c')
    await writeFile(
      file,
      template.replace('__MOTION_JSON__', () => json),
    )
    await page.goto(pathToFileURL(file).href)
    assert.equal(await page.locator('img').count(), 0)
    assert.ok((await page.locator('#sources').textContent()).includes(data.candidate.node))
    assert.equal(await page.locator('#fit').isVisible(), mode === 'fit')
    if (mode === 'fit') assert.match(await page.locator('#scores').textContent(), /1\.2%/)
    for (const width of [360, 768, 1280]) {
      await t.test(mode + ' at ' + width, async () => {
        await page.setViewportSize({ width, height: 880 })
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
        await page.locator('#peak').click()
        assert.equal(await seek.inputValue(), '150')
        assert.equal(await page.locator('#error').textContent(), data.errors.peak + ' pt')
        await page.locator('#prev').click()
        assert.equal(await seek.inputValue(), '60')
        await page.locator('#next').click()
        assert.equal(await seek.inputValue(), '150')
        await seek.scrollIntoViewIfNeeded()
        const slider = await seek.boundingBox()
        const center = slider.y + slider.height / 2
        await page.mouse.move(slider.x + slider.width * 0.5, center)
        await page.mouse.down()
        await page.mouse.move(slider.x + slider.width * 0.9, center, { steps: 5 })
        await page.mouse.up()
        assert.ok(Number(await seek.inputValue()) > 250)
        if (mode === 'verify') assert.equal(await page.locator('#b').textContent(), '-160 pt')
        await page.locator('#curve').click({ position: { x: 48, y: 45 } })
        assert.ok(Number(await seek.inputValue()) < 2)
        await page.locator('#rate').selectOption('0.1')
        await page.locator('#play').click()
        await page.waitForFunction(() => Number(document.getElementById('seek').value) > 5)
        await page.locator('#play').click()
        const paused = Number(await seek.inputValue())
        assert.ok(paused > 0 && paused < 300)
        await seek.focus()
        await page.keyboard.press('End')
        assert.equal(await seek.inputValue(), '300')
        await page.locator('#rate').selectOption('1')
        await page.locator('#play').click()
        await page.waitForFunction(() => document.getElementById('play').textContent.includes('重播'))
        assert.equal(await page.locator('#error').textContent(), '0 pt')
      })
    }
  }
  assert.deepEqual(errors, [])
  assert.deepEqual(external, [])
})
