// Drive the public offline workflow with unaligned, measured native pairs.
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath, pathToFileURL } from 'node:url'

test('compare two native targets on their shared clock entirely offline', async (t) => {
  const { chromium } = createRequire(import.meta.url)('playwright-core')
  const root = fileURLToPath(new URL('../', import.meta.url))
  const dir = await mkdtemp(join(tmpdir(), 'sh-shared-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH,
    channel: process.env.CHROME_PATH ? undefined : 'chrome',
  })
  t.after(() => browser.close())
  const page = await browser.newPage()
  page.setDefaultTimeout(5000)
  const errors = []
  page.on('pageerror', e => errors.push(e.message))
  await page.route(/^https?:/, route => {
    errors.push(route.request().url())
    return route.abort()
  })
  for (const platform of ['ios', 'android', 'harmony']) {
    const sample = join(root, 'examples/MotionLab/traces', platform)
    const out = join(dir, platform + '.json')
    const html = join(dir, platform + '.html')
    const args = [
      'motion-sync', join(sample, 'sync-system.json'), join(sample, 'sync-replay.json'),
      '--same-frame', '--peak', '1', '--out', out, '--html', html,
    ]
    let code = 0
    try {
      execFileSync(join(root, 'harbor'), args, { timeout: 15000 })
    } catch (e) {
      code = e.status
    }
    assert.equal(code, platform === 'harmony' ? 1 : 0)
    const r = JSON.parse(await readFile(out, 'utf8'))
    const index = r.points.findIndex(([t]) => t === (r.peakMs ?? r.observedPeakMs))
    await page.goto(pathToFileURL(html).href)
    for (const width of [320, 390, 768, 1280]) {
      await page.setViewportSize({ width, height: 920 })
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth))
    }
    const slider = page.locator('#seek')
    assert.equal(Number(await slider.inputValue()), index)
    assert.equal(await page.innerText('#outcome'), platform === 'harmony' ? '未通过' : '通过')
    assert.equal(await page.locator('#events button').count(), platform === 'harmony' ? 0 : 5)
    if (platform === 'harmony') {
      assert.match(await page.innerText('#gap'), /最长 64/)
      assert.match(await page.innerText('#difference'), /46\.57/)
      assert.notEqual(await page.locator('#left').evaluate(e => e.style.top), await page.locator('#right').evaluate(e => e.style.top))
    } else {
      await page.locator('#events button').first().click()
      assert.equal(Number(await slider.inputValue()), 1)
    }
    await page.locator('#jump').click()
    if (index > 0) {
      await page.locator('#prev').click()
      assert.equal(Number(await slider.inputValue()), index - 1)
      await page.locator('#next').click()
      assert.equal(Number(await slider.inputValue()), index)
    }
    await page.locator('#rate').selectOption('1')
    await page.locator('#play').click()
    await page.waitForFunction(() => document.querySelector('#next').disabled)
    assert.equal(Number(await slider.inputValue()), r.points.length - 1)
  }
  for (const [platform, name, size, peak] of [
    ['android', 'match', 412, 0], ['android', 'mismatch', 412, 486],
    ['ios', 'match', 1206, 0], ['ios', 'mismatch', 1206, 4976],
  ]) {
    const layers = platform === 'ios'
    const base = join(root, 'examples/MotionLab/traces', platform, layers ? 'layers' : 'rgb', name)
    const html = join(dir, platform + name + '.html')
    let code = 0
    try {
      execFileSync(join(root, 'harbor'), [
        'motion-sync', base + '-system.json', base + '-replay.json',
        '--rgb-frames', base + '-frames.json', '--html', html, '--peak', layers ? '2' : '1',
      ], { timeout: 30000 })
    } catch (e) { code = e.status }
    const changed = name === 'mismatch'
    assert.equal(code, Number(changed))
    await page.goto(pathToFileURL(html).href)
    await page.waitForFunction(width => document.querySelector('#pair').naturalWidth === width, size)
    assert.equal((await page.locator('#rgbMethod').innerText()).includes('离屏'), layers)
    assert.equal((await page.locator('#rgbFrame').innerText()).includes(' ms'), layers)
    for (const width of [320, 375, 768, 1280]) {
      await page.setViewportSize({ width, height: 920 })
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    }
    const changedPixels = () => page.locator('#diff').evaluate(canvas => {
      const dat = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data
      let result = 0
      for (let i = 0; i < dat.length; i += 4) if (dat[i] === 255) result++
      return result
    })
    assert.equal(await changedPixels(), peak)
    assert.equal(await page.locator('#rgbPeak').isDisabled(), !changed)
    assert.equal(await page.locator('#rgbFirst').isDisabled(), !changed)
    await page.locator('#rgbSeek').focus()
    await page.keyboard.press('Home')
    assert.equal(await page.locator('#rgbSeek').inputValue(), '1')
    assert.ok(await page.locator('#rgbPrev').isDisabled())
    await page.locator('#rgbNext').click()
    assert.ok(Number(await page.locator('#rgbSeek').inputValue()) > 2)
    if (layers) assert.equal(await page.locator('#seek').inputValue(), '1')
    await page.locator('#rgbPrev').click()
    assert.equal(await page.locator('#rgbSeek').inputValue(), '1')
    if (changed) {
      await page.locator('#rgbFirst').click()
      const first = Number(await page.locator('#rgbSeek').inputValue())
      await page.locator('#rgbPeak').click()
      assert.ok(Number(await page.locator('#rgbSeek').inputValue()) >= first)
      assert.ok((await page.locator('#rgbFrame').innerText()).replaceAll(',', '').includes(String(peak)))
    }
    await page.locator('#rgbSeek').focus()
    await page.keyboard.press('Home')
    await page.locator('#events button').nth(2).click()
    if (layers) {
      const at = (await page.locator('#time').innerText()).split(' · ')[0]
      const t = parseFloat(at).toFixed(2) + ' ms'
      assert.ok((await page.locator('#rgbFrame').innerText()).includes(t))
      assert.ok((await page.locator('#rgbPositions').innerText()).includes('px'))
    } else {
      assert.equal(await page.locator('#rgbSeek').inputValue(), '1')
    }
  }
  const demo = join(dir, 'Offline demo')
  const output = JSON.parse(execFileSync(join(root, 'scripts/motion-demo'), ['--out', demo], {
    timeout: 120000, cwd: dir, stdio: ['ignore', 'pipe', 'pipe'],
  }))
  assert.equal(output.data.source, 'example')
  await page.goto(pathToFileURL(output.data.report).href)
  assert.equal(await page.locator('article').count(), 3)
  assert.equal(await page.locator('.series').count(), 2)
  assert.match(await page.locator('article').nth(0).innerText(), /3 轮 · 63 帧 · 0 帧有差异/)
  assert.match(await page.locator('article').nth(1).innerText(), /另有 5 次同屏采集证据不足/)
  assert.equal(await page.getByText('逐轮检查').count(), 2)
  const mask = n => page.waitForFunction(
    num => document.getElementById('emark').dataset.pixels === String(num), n,
  )
  await mask(4976)
  const frameNumber = await page.locator('#eslider').inputValue()
  await page.locator('[data-id=match]').click()
  await mask(0)
  assert.equal(await page.locator('#eslider').inputValue(), frameNumber)
  assert.equal(await page.locator('#edetail').getAttribute('href'), 'ios/match.html')
  await page.locator('#eplay').click()
  await page.waitForFunction(() => {
    const slider = document.getElementById('eslider')
    return slider.value === slider.max
  }, null, { timeout: 15000 })
  await page.locator('[data-id=mismatch]').click()
  await page.locator('#epeak').click()
  await mask(4976)
  for (const width of [320, 375, 840, 860, 1280]) {
    await page.setViewportSize({ width, height: 960 })
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
  }
  const links = await page.locator('a').evaluateAll(nodes => nodes.map(x => x.href))
  for (const link of links) assert.ok((await readFile(fileURLToPath(link))).length)
  await page.locator('#edetail').click()
  await page.waitForFunction(() => document.querySelector('#pair').naturalWidth === 1206)
  assert.ok((await page.locator('#rgbFrame').innerText()).includes('4,976'))
  assert.deepEqual(errors, [])
})
