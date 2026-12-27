// Run with NODE_PATH pointing at playwright-core and Chrome installed. No server is needed.
import assert from 'node:assert/strict'
import { readFile, stat } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { test } from 'node:test'

const here = new URL('../examples/cloud/replay/', import.meta.url)
const ids = ['ios', 'android', 'harmony']

test('Cutleaf recording works from disk, including RGB peaks and the last partial frame', async (t) => {
  const { chromium } = createRequire(import.meta.url)('playwright-core')
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH,
    channel: process.env.CHROME_PATH ? undefined : 'chrome',
    args: ['--disable-background-networking', '--disable-sync', '--mute-audio'],
  })
  t.after(() => browser.close())
  const report = JSON.parse(await readFile(new URL('comparison.json', here), 'utf8'))
  const page = await browser.newPage({ viewport: { width: 1280, height: 1120 } })
  const errors = []
  await page.route('**/*', (route) => {
    if (route.request().url().startsWith('file:')) return route.continue()
    errors.push('Unexpected request for ' + route.request().url())
    return route.abort()
  })
  page.on('pageerror', (err) => errors.push(err.message))
  page.on('console', (m) => {
    if (m.type() === 'error') errors.push(m.text())
  })
  await page.goto(new URL('index.html', here).href)
  await page.waitForFunction(() => !document.querySelector('#play').disabled)
  const $ = (selector) => page.locator(selector)
  const videos = $('#panes video')
  const settled = () =>
    page.waitForFunction(() =>
      [...document.querySelectorAll('video')].every((v) => !v.seeking && v.paused && v.readyState >= 2),
    )
  const times = () => videos.evaluateAll((vs) => vs.map((v) => v.currentTime))
  assert.deepEqual(JSON.parse(await $('#evidence').textContent()), report)
  assert.match(await $('#agreement').textContent(), /容差内一致/)
  assert.equal(await $('#differences').isVisible(), false)
  assert.equal(await videos.count(), ids.length)
  assert.deepEqual(
    await videos.evaluateAll((vs) => vs.map((v) => [v.videoWidth, v.videoHeight])),
    ids.map((k) => [report.platforms[k].media.width, report.platforms[k].media.height]),
  )
  for (const [i, key] of [...ids, ''].entries()) {
    await $('#sound').selectOption(key)
    assert.deepEqual(
      await videos.evaluateAll((vs) => vs.map((v) => v.muted)),
      ids.map((_, j) => i !== j),
    )
  }
  await $('#seek').evaluate((el) => {
    el.value = 1.5
    el.dispatchEvent(new Event('input'))
  })
  await settled()
  assert.deepEqual(await times(), [1.5, 1.5, 1.5])
  await $('#play').click()
  await page.waitForFunction(() =>
    [...document.querySelectorAll('video')].every((v) => v.currentTime > 1.65 && !v.paused),
  )
  await $('#play').click()
  await settled()
  const paused = await times()
  assert.ok(Math.max(...paused) - Math.min(...paused) < 0.001)

  for (const stage of ['screen', 'export', 'timeline']) {
    await $('button[data-stage="' + stage + '"]').click()
    await page.waitForFunction((name) => {
      const images = [...document.querySelectorAll('#panes img')]
      return (
        images.length === 3 &&
        images.every((img) => img.src.endsWith('/' + name + '.png') && img.naturalWidth)
      )
    }, stage)
    assert.equal(await $('#transport').isVisible(), false)
  }
  const peaks = $('#peaks button')
  assert.equal(await peaks.count(), report.pairs.length * 2)
  for (let i = 0; i < (await peaks.count()); i++) {
    const pair = report.pairs[i % 3]
    const rgb = i >= 3
    const row = pair.frames.rows[rgb ? pair.frames.peakRgbIndex : pair.frames.peakIndex]
    await peaks.nth(i).click()
    await settled()
    const hint = await $('#hint').textContent()
    if (rgb) assert.ok(hint.includes(row.rgbMae.map((v) => v.toFixed(2)).join(' / ')))
    assert.ok(hint.includes(row.lumaMae.toFixed(3)) && hint.includes(row.lumaCorrelation.toFixed(4)))
    assert.equal(await $('nav button[aria-pressed=true]').getAttribute('data-stage'), 'movie')
    const positions = await times()
    for (const side of ['left', 'right']) {
      const { frames, media } = report.platforms[pair[side]]
      const time = positions[ids.indexOf(pair[side])]
      assert.ok(time >= frames.ptsUs[row[side]] / 1e6 - 1e-6)
      assert.ok(time < (frames.ptsUs[row[side] + 1] / 1e6 || media.duration))
    }
  }

  // The middle of each common presentation interval must land in the intended
  // frame, even when the last frame is shorter than a full frame at 30 Hz.
  const { steps, end, back } = await page.evaluate((count) => {
    const step = (id) => {
      document.getElementById(id).click()
      return document.querySelector('video').currentTime
    }
    const slider = document.getElementById('seek')
    slider.value = 0
    slider.dispatchEvent(new Event('input'))
    step('next')
    const steps = [step('prev')]
    while (steps.length < count) steps.push(step('next'))
    return { steps, end: step('next'), back: step('prev') }
  }, report.platforms.ios.frames.count)
  const duration = Math.min(...ids.map((k) => report.platforms[k].media.duration))
  for (const k of ids) {
    const pts = report.platforms[k].frames.ptsUs
    assert.ok(
      steps.every((t, i) => t + 1e-6 >= pts[i] / 1e6 && t < (pts[i + 1] / 1e6 || duration)),
      k,
    )
    assert.ok(back >= pts.at(-1) / 1e6 && back < duration)
  }
  assert.ok(Math.abs(end - duration) < 1e-6)
  for (const control of await $('details summary').all()) await control.click()
  assert.ok(await $('#rgb-rule').isVisible())
  assert.ok((await $('#proof tr td').count()) >= 60)
  for (const url of await $('a').evaluateAll((links) => links.map((a) => a.href))) {
    assert.equal(new URL(url).protocol, 'file:')
    assert.ok((await stat(new URL(url))).size > 0)
  }
  for (const width of [320, 390, 768, 1260]) {
    await page.setViewportSize({ width, height: 850 })
    assert.ok(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1),
      String(width),
    )
  }
  assert.deepEqual(errors, [])
})
