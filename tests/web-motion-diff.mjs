// Optional Chromium regression. See web-watch.mjs for browser setup. Requires FFmpeg with libx264.
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'

async function clips(t) {
  const work = await mkdtemp(join(tmpdir(), 'simharbor-diff-'))
  t.after(() => rm(work, { recursive: true, force: true }))
  const screens = {}
  for (const [key, width, height] of [
    ['ios', 144, 256],
    ['android', 108, 192],
    ['harmony', 120, 240],
  ]) {
    // Android has a one-frame flash at 600 ms while the other two screens hold.
    const android = key === 'android'
    const gap = android ? 2 : 3
    const ptsMs = Array.from({ length: 13 - gap }, (_, i) => 100 * (i < 4 ? i : i + gap))
    const frames = ptsMs.map((pts) => {
      const frame = Buffer.alloc(width * height * 3, key === 'harmony' ? 96 : 0)
      if (android && pts === 600)
        for (let y = 112; y < 144; y++) frame.fill(255, 3 * (y * width + 16), 3 * (y * width + 48))
      return frame
    })
    const output = join(work, key + '.mp4')
    execFileSync(
      process.env.FFMPEG || 'ffmpeg',
      [
        '-loglevel',
        'error',
        '-f',
        'rawvideo',
        '-pix_fmt',
        'rgb24',
        '-s',
        width + 'x' + height,
        '-r',
        '10',
        '-i',
        'pipe:0',
        '-vf',
        "setpts='if(lt(N,4),N,N+" + gap + ")'",
        '-vsync',
        'vfr',
        '-c:v',
        'libx264',
        '-threads',
        '1',
        '-pix_fmt',
        'yuv420p',
        output,
      ],
      { input: Buffer.concat(frames) },
    )
    screens[key] = {
      encoded: (await readFile(output)).toString('base64'),
      width,
      height,
      ptsMs,
      durationMs: 1300,
      offsetMs: android ? 100 : 0,
    }
  }
  return screens
}

test('actual frame differences track the visible VFR frame, video correction and selected recordings', async (t) => {
  const { chromium } = createRequire(import.meta.url)('playwright-core')
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH,
    channel: process.env.CHROME_PATH ? undefined : 'chrome',
  })
  t.after(() => browser.close())
  const page = await browser.newPage({ viewport: { width: 1150, height: 890 } })
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.route('http://127.0.0.1/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    if (path === '/')
      return route.fulfill({
        contentType: 'text/html',
        body: '<!doctype html><meta charset="UTF-8"><link rel="stylesheet" href="/style.css"><link rel="stylesheet" href="/motion.css"><link rel="stylesheet" href="/motion-player.css"><dialog id="dialog"><div class="mw" id="dialog-body"></div></dialog><div id="toast"></div>',
      })
    if (/^\/(?:ui|motion|motion-player|motion-diff|motion-pixels|style)\.(?:js|css)$/.test(path))
      return route.fulfill({
        contentType: path.endsWith('.js') ? 'text/javascript' : 'text/css',
        body: await readFile(new URL('../simharbor/web' + path, import.meta.url)),
      })
    return route.abort()
  })
  await page.goto('http://127.0.0.1/')
  await page.evaluate(
    async (screens) => {
      const { motionPlayer } = await import('/motion-player.js')
      const traces = {},
        movies = {}
      for (const [key, { encoded, ...metadata }] of Object.entries(screens)) {
        const bytes = Uint8Array.from(atob(encoded), (c) => c.charCodeAt(0))
        movies[key] = { ...metadata, url: URL.createObjectURL(new Blob([bytes], { type: 'video/mp4' })) }
        // The same motion on every trace, with 100 ms of idle time at both ends.
        const samples = Array.from({ length: 11 }, (_, i) => ({
          t: i * 100,
          value: { x: 54, y: Math.min(8, Math.max(0, i - 1)) * 10, w: 32, h: 32, rotation: 0, opacity: 1 },
        }))
        traces[key] = { recordingId: key, unit: 'pt', samples }
      }
      const player = motionPlayer()
      document.querySelector('.mw').append(player.root)
      document.querySelector('dialog').showModal()
      Object.assign(window, { player, traces, movies })
      player.set(traces, 'y', null, movies)
    },
    await clips(t),
  )

  const ready = () => page.waitForSelector('.mp-diff[data-state=ready]')
  const slider = page.getByLabel('Playback position')
  const peak = page.locator('.mp-peak')
  const heat = page.locator('.mp-heat')
  const mode = page.getByLabel('Image difference mode')
  const pair = page.getByLabel('Screen pair')
  async function checkFrame(flash) {
    await page.waitForFunction(() => {
      const v = document.querySelector('.mp-android video')
      return v.paused && v.readyState >= 2 && !v.seeking && getComputedStyle(v).visibility === 'visible'
    })
    const result = await page.locator('.mp-android .mp-screen').evaluate((stage) => {
      const video = stage.querySelector('video')
      const source = document.createElement('canvas').getContext('2d')
      source.canvas.height = video.videoHeight
      source.drawImage(video, 0, 0)
      const bright = source.getImageData(32, 128, 1, 1).data[0] > 200
      const map = stage.querySelector('.mp-map')
      if (!map?.checkVisibility({ visibilityProperty: true })) return { bright, marked: 0 }
      const { width, height } = map
      const mask = map.getContext('2d').getImageData(0, 0, width, height).data
      let marked = 0,
        x = 0,
        y = 0
      for (let i = 0; i < width * height; i++)
        if (mask[i * 4 + 3]) {
          marked++
          x += (i % width) + 0.5
          y += Math.floor(i / width) + 0.5
        }
      return { bright, marked, x: x / marked / width, y: y / marked / height }
    })
    assert.equal(result.bright, flash)
    assert.equal(result.marked > 0, flash)
    if (flash) {
      assert.ok(Math.abs(result.x - 32 / 108) < 0.06, JSON.stringify(result))
      assert.ok(Math.abs(result.y - 128 / 192) < 0.06, JSON.stringify(result))
    }
  }

  await ready()
  assert.equal(await slider.inputValue(), '0')
  assert.equal(await mode.inputValue(), 'changes')
  assert.equal(await pair.inputValue(), 'all')
  await checkFrame(false)
  await peak.click()
  // The aligned instant is (600 - 100 - 100) / 800, independent of the frame index.
  assert.equal(await slider.inputValue(), '5000')
  await checkFrame(true)
  const box = await heat.boundingBox()
  await heat.click({ position: { x: box.width * 0.1, y: box.height / 2 } })
  await checkFrame(false)
  await heat.click({ position: { x: box.width * 0.51, y: box.height / 2 } })
  await checkFrame(true)

  // Hide the flash by restricting comparison to the top half. The crop
  // must use normalized video coordinates, not the surrounding letterbox.
  await page.locator('.mp-crop').click()
  const layer = await page.locator('.mp-android .mp-layer').boundingBox()
  assert.ok(Math.abs(layer.width / layer.height - 108 / 192) < 0.01)
  await page.mouse.move(layer.x + 0.95 * layer.width, layer.y + 0.5 * layer.height)
  await page.mouse.down()
  await page.mouse.move(layer.x + 0.05 * layer.width, layer.y + 0.02 * layer.height)
  await page.mouse.up()
  assert.equal(await peak.isEnabled(), false)
  assert.equal(await page.locator('.mp-area:visible').count(), 3)
  assert.equal(await page.locator('.mp-map:visible').count(), 0)
  await page.locator('.mp-reset').click()
  await checkFrame(true)
  await page.getByLabel('Highlight', { exact: true }).uncheck()
  assert.equal(await page.locator('.mp-map:visible').count(), 0)
  await page.getByLabel('Highlight', { exact: true }).check()
  await checkFrame(true)

  // The two static screens differ only in brightness. Only pixel mode should flag them.
  await pair.selectOption('ios-harmony')
  await ready()
  assert.equal(await peak.isEnabled(), false)
  await mode.selectOption('pixels')
  await ready()
  assert.equal(await peak.isEnabled(), true)
  assert.match(await peak.innerText(), /100.00%/)
  await peak.click()
  assert.equal(await slider.inputValue(), '0')
  await mode.selectOption('changes')
  await ready()
  assert.equal(await peak.isEnabled(), false)
  await pair.selectOption('ios-android')
  await ready()
  assert.equal(await peak.isEnabled(), true)
  await pair.selectOption('all')
  await ready()

  await page.locator('.mp-sync summary').click()
  const correction = page.getByLabel('Android video adjustment (ms)')
  await correction.fill('100')
  await correction.press('Enter')
  await ready()
  await peak.click()
  assert.equal(await slider.inputValue(), '3750')
  await checkFrame(true)
  // Shortening Android's comparison interval to 600 ms moves the flash back to 50%.
  await page.evaluate(() => {
    const tracks = {}
    for (const key of Object.keys(traces)) {
      const durationMs = key === 'android' ? 600 : 800
      const points = Array.from({ length: durationMs / 100 + 1 }, (_, i) => {
        const progress = (i * 100) / durationMs
        return [progress, progress]
      })
      tracks[key] = { startMs: 100, durationMs, delta: durationMs / 10, points }
    }
    player.set(traces, 'y', { tracks }, movies)
  })
  await ready()
  await peak.click()
  assert.equal(await slider.inputValue(), '5000')
  await checkFrame(true)

  await page.evaluate(() => player.set(traces, 'y', null, { ios: movies.ios, harmony: movies.harmony }))
  await ready()
  assert.equal(await peak.isEnabled(), false)
  await page.evaluate(() =>
    player.set(traces, 'y', null, {
      ios: movies.ios,
      android: { ...movies.android, offsetMs: 3000 },
    }),
  )
  await ready()
  assert.equal(await peak.innerText(), 'No overlap')
  assert.equal(await page.locator('.mp-map:visible').count(), 0)
  await page.setViewportSize({ width: 350, height: 800 })
  assert.ok(await page.locator('dialog').evaluate((el) => el.scrollWidth <= el.clientWidth))
  await page.evaluate(() => {
    player.set(traces, 'y', null, movies)
    player.set(traces, 'y', null, { ios: movies.ios })
  })
  assert.equal(await page.locator('.mp-diff').isVisible(), false)
  await page.evaluate(() => {
    player.destroy()
    for (const movie of Object.values(movies)) URL.revokeObjectURL(movie.url)
  })
  assert.deepEqual(errors, [])
})
