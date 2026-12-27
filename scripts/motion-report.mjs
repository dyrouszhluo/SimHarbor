// Use the same decoder, frame plan and verdict as Animation Watch. Only local CI evidence is served.
import { createRequire } from 'node:module'
import { createHash } from 'node:crypto'
import { readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'

const { chromium } = createRequire(import.meta.url)('playwright-core')
const dir = process.argv[2]
const read = async (name) => JSON.parse(await readFile(join(dir, name), 'utf8'))
const report = await read('comparison.json')
const movies = {},
  traces = {},
  clips = new Map()
for (const key of ['ios', 'android', 'harmony']) {
  const { trace, movie } = await read(key + '.json')
  const clip = await readFile(join(dir, key + '.mp4'))
  if (
    trace.recordingId !== report.tracks[key].recordingId ||
    trace.platform !== key ||
    movie.platform !== key ||
    movie.recordingId !== trace.recordingId ||
    createHash('sha256').update(clip).digest('hex') !== movie.sha256
  )
    throw Error('Mismatched evidence: ' + key)
  traces[key] = trace
  movies[key] = movie
  clips.set('/' + key + '.mp4', clip)
}
const web = (name) => readFile(new URL('../simharbor/web/' + name, import.meta.url), 'utf8')
const browser = await chromium.launch({
  timeout: 120000,
  executablePath: process.env.CHROME_PATH,
  channel: process.env.CHROME_PATH ? undefined : 'chrome',
})
try {
  const page = await browser.newPage()
  await page.route('**/*', async (route) => {
    const { origin, pathname } = new URL(route.request().url())
    if (origin !== 'http://127.0.0.1') return route.abort()
    if (pathname === '/')
      return route.fulfill({
        contentType: 'text/html',
        body: '<!doctype html><title>Motion CI</title><dialog id="dialog"><div id="dialog-body"></div></dialog>',
      })
    if (clips.has(pathname)) return route.fulfill({ contentType: 'video/mp4', body: clips.get(pathname) })
    if (!/^\/(ui|motion-(pixels|player|diff|verdict))\.js$/.test(pathname)) return route.abort()
    return route.fulfill({ contentType: 'text/javascript', body: await web(pathname.slice(1)) })
  })
  await page.goto('http://127.0.0.1/')
  const result = await page.evaluate(
    async ({ traces, movies, report }) => {
      const { motionPlayer } = await import('/motion-player.js')
      const { judgeScreens } = await import('/motion-verdict.js')
      for (const [key, movie] of Object.entries(movies)) {
        movie.url = URL.createObjectURL(await (await fetch('/' + key + '.mp4')).blob())
      }
      const analysis = await new Promise((resolve, reject) => {
        let installed = false
        const timer = setTimeout(() => reject(Error('Screen analysis timed out')), 120000)
        const player = motionPlayer((a) => {
          if (!installed || a.status === 'scanning') return
          clearTimeout(timer)
          resolve(a)
        })
        document.body.append(player.root)
        installed = true
        const complete = Object.values(report.tracks).every((t) => t.points.length)
        player.set(traces, 'y', complete ? report : null, movies)
      })
      const verdict = judgeScreens(report, analysis)
      if (analysis.shots) verdict.visual.shots = await analysis.shots(new AbortController().signal)
      return verdict
    },
    { traces, movies, report },
  )
  const data = JSON.stringify(result)
    .replaceAll('<', '\\u003c')
    .replaceAll('>', '\\u003e')
    .replaceAll('&', '\\u0026')
  const html = (await web('motion-comparison.html')).replace('__MOTION_JSON__', () => data)
  await writeFile(join(dir, 'report.html'), html, { flag: 'wx' })
  const summary = {
    outcome: result.outcome,
    trace: result.traceOutcome,
    screen: result.visual.outcome,
    reason: result.visual.reason,
    baseline: result.baseline,
    pairs: result.pairs,
  }
  await writeFile(join(dir, 'summary.json'), JSON.stringify(summary, null, 2), { flag: 'wx' })
  console.log(
    'Trace',
    summary.trace,
    'Screen',
    summary.screen,
    summary.reason ?? '',
    'Overall',
    summary.outcome,
  )
  process.exitCode = { passed: 0, failed: 1, inconclusive: 3 }[result.outcome] ?? 4
} finally {
  await browser.close()
}
