// Optional Chromium regression. See tests/web-watch.mjs for browser setup.
// Set FFMPEG to an ffmpeg executable with libx264.
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { createRequire } from 'node:module'
import { test } from 'node:test'

async function fixture(t) {
  // Twenty distinguishable frames, one 400 ms hold, B-frames, and no audio.
  const raw = Buffer.concat(Array.from({ length: 20 }, (_, i) => Buffer.alloc(108 * 192 * 3, 20 + 10 * i)))
  const work = await mkdtemp(join(tmpdir(), 'simharbor-player-'))
  t.after(() => rm(work, { recursive: true, force: true }))
  const output = join(work, 'screen.mp4')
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
      '108x192',
      '-r',
      '10',
      '-i',
      'pipe:0',
      '-vf',
      "setpts='if(lt(N,4),N,N+3)'",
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
    { input: raw },
  )
  return readFile(output)
}

test('screen recordings follow source PTS, trim, comparison clock and corrections', async (t) => {
  const { chromium } = createRequire(import.meta.url)('playwright-core')
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH,
    channel: process.env.CHROME_PATH ? undefined : 'chrome',
  })
  t.after(() => browser.close())
  const page = await browser.newPage({ viewport: { width: 1120, height: 870 } })
  page.setDefaultTimeout(30000)
  const errors = []
  page.on('pageerror', (e) => errors.push(e.message))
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
    async (encoded) => {
      const { motionPlayer } = await import('/motion-player.js')
      const url = URL.createObjectURL(
        new Blob([Uint8Array.from(atob(encoded), (c) => c.charCodeAt(0))], { type: 'video/mp4' }),
      )
      const ptsMs = Array.from({ length: 20 }, (_, i) => 100 * (i + (i >= 4 ? 3 : 0)))
      const platforms = ['ios', 'android', 'harmony']
      const traces = {},
        tracks = {},
        movies = {}
      for (const [i, k] of platforms.entries()) {
        const durationMs = i === 1 ? 1200 : 800
        tracks[k] = { durationMs, delta: 80, startMs: 100, points: [] }
        traces[k] = { recordingId: k, unit: ['pt', 'dp', 'vp'][i], samples: [] }
        for (let t = 0; t <= durationMs + 200; t += 50) {
          const y = Math.max(0, Math.min(1, (t - 100) / durationMs))
          traces[k].samples.push({ t, value: { x: 20, y: y * 80, w: 20, h: 10, opacity: 1, rotation: 0 } })
          if (t >= 100 && t <= durationMs + 100) tracks[k].points.push([y, y])
        }
        movies[k] = {
          url,
          durationMs: 2300,
          ptsMs,
          offsetMs: [100, 0, 1200][i],
          uncertaintyMs: 8,
          method: 'test',
        }
      }
      const player = motionPlayer()
      document.getElementById('dialog-body').append(player.root)
      document.querySelector('dialog').showModal()
      Object.assign(window, { player, movies, traces, report: { tracks } })
      player.set(traces, 'y', null, movies)
    },
    (await fixture(t)).toString('base64'),
  )
  const click = (name) => page.getByRole('button', { name, exact: true }).click()
  const slider = page.getByLabel('Playback position')
  async function verify(expected) {
    await page.waitForFunction(() =>
      Array.from(document.querySelectorAll('video')).every(
        (v) => v.readyState >= 2 && !v.seeking && v.nextElementSibling.textContent !== 'Seeking…',
      ),
    )
    const videos = await page.locator('video').evaluateAll((elements) =>
      elements.map((v) => {
        const ctx = document.createElement('canvas').getContext('2d')
        ctx.drawImage(v, 0, 0)
        const raw = ctx.getImageData(5, 5, 1, 1).data[0]
        return {
          index: Math.round((raw - 20) / 10),
          paused: v.paused,
          time: v.currentTime,
          hidden: v.style.visibility === 'hidden',
        }
      }),
    )
    assert.deepEqual(
      videos.map((v) => (v.hidden ? null : v.index)),
      expected,
      JSON.stringify(videos),
    )
    assert.ok(videos.every((v) => v.paused))
  }
  await verify([2, 1, 10])
  await click('Next frame')
  await verify([3, 2, 11])
  await click('Next frame')
  await verify([4, 3, 15])
  await click('Previous frame')
  await verify([3, 2, 11])
  await slider.press('ArrowRight')
  await verify([4, 3, 15])
  await slider.press('ArrowLeft')
  await verify([3, 2, 11])
  await page.getByLabel('Include idle').check()
  await verify([1, 0, 9])
  await page.evaluate(() => {
    player.set(traces, 'y', report, movies)
    player.seek(0.5)
  })
  await verify([3, 4, 14])
  await page.getByLabel('Frame reference').selectOption('android')
  await click('Next frame')
  assert.equal(await slider.inputValue(), '5833')
  await verify([3, 5, 14])
  await page.locator('.mp-sync summary').click()
  await click('iOS later frame')
  await verify([4, 5, 14])
  await page.getByLabel('HarmonyOS video adjustment (ms)').fill('850')
  await page.getByLabel('HarmonyOS video adjustment (ms)').press('Enter')
  await verify([4, 5, null])
  await page.getByLabel('Playback speed').selectOption('0.25×')
  await click('Play')
  await page.waitForFunction(() => document.querySelector('video').paused === false)
  await click('Pause')
  await page.evaluate(() => {
    player.seek(1)
    player.seek(0.1)
    player.seek(0.5)
  })
  await verify([3, 4, null])
  for (const width of [810, 375, 320]) {
    await page.setViewportSize({ width, height: 790 })
    assert.equal(await page.locator('dialog').evaluate((d) => d.scrollWidth <= d.clientWidth), true)
  }
  await page.evaluate(() => player.set(traces, 'y', report, { ios: movies.ios }))
  assert.equal(await page.locator('video').count(), 1)
  assert.equal(await page.locator('.mp-stage').count(), 2)
  // A quiet simctl display can end its media stream before the trace ends.
  await page.evaluate(() => {
    const ios = { ...traces.ios, recordingId: 'static-tail' }
    player.set({ ios }, 'y', report, { ios: { ...movies.ios, offsetMs: 1450 } })
    player.seek(1)
  })
  await verify([19])
  assert.match(await page.locator('.mp-pts').innerText(), /Held/)
  await click('Previous frame')
  await verify([18])
  await click('Next frame')
  await verify([19])
  await page.evaluate(() => {
    player.set(traces, 'y', report)
    player.destroy()
  })
  assert.equal(await page.locator('video').count(), 0)
  assert.deepEqual(errors, [])
})
