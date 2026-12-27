import { button, el, select } from './ui.js'
import { compareScreens, frameAt, readScreens, screenshots } from './motion-pixels.js'

const percent = (x) => (x * 100).toFixed(2) + '%'
const areaLabel = (x) => (x > 0 && x < 0.0001 ? '<0.01%' : percent(x))
const clamp = (x) => Math.min(1, Math.max(0, x))

function dropdown(label, choices) {
  const node = select([])
  node.setAttribute('aria-label', label)
  for (const [key, text] of choices) node.add(new Option(text, key))
  return node
}

// The canvas uses the comparison grid. Its CSS bounds follow the actual
// object-fit: contain rectangle, including when screens have different ratios.
function overlay({ stage, video }, choose) {
  const canvas = el('canvas', 'mp-map')
  const box = el('div', 'mp-area')
  const layer = el('div', 'mp-layer', canvas, box)
  stage.append(layer)
  const size = () => {
    const ratio = video.videoWidth / video.videoHeight
    if (ratio) layer.style.setProperty('--mp-aspect', String(ratio))
  }
  video.addEventListener('loadedmetadata', size)
  size()
  canvas.setAttribute('aria-hidden', 'true')
  canvas.hidden = true
  function outline(area) {
    box.hidden = !area
    if (area)
      Object.assign(box.style, {
        left: percent(area.left),
        top: percent(area.top),
        width: percent(area.right - area.left),
        height: percent(area.bottom - area.top),
      })
  }
  let from
  function point(e) {
    const bounds = layer.getBoundingClientRect()
    return [clamp((e.clientX - bounds.left) / bounds.width), clamp((e.clientY - bounds.top) / bounds.height)]
  }
  function rectangle(e) {
    const [x, y] = point(e)
    return {
      left: Math.min(from[0], x),
      right: Math.max(from[0], x),
      top: Math.min(from[1], y),
      bottom: Math.max(from[1], y),
    }
  }
  layer.onpointerdown = (e) => {
    if (!e.isPrimary || e.button !== 0) return
    layer.setPointerCapture(e.pointerId)
    from = point(e)
  }
  layer.onpointermove = (e) => {
    if (from && layer.hasPointerCapture(e.pointerId)) outline(rectangle(e))
  }
  layer.onpointerup = (e) => {
    if (!from || !layer.hasPointerCapture(e.pointerId)) return
    const area = rectangle(e)
    from = null
    choose(area.right - area.left >= 0.02 && area.bottom - area.top >= 0.02 ? area : null)
  }
  layer.onpointercancel = () => {
    from = null
    choose(null)
  }
  return {
    layer,
    canvas,
    outline,
    destroy() {
      video.removeEventListener('loadedmetadata', size)
      layer.remove()
    },
  }
}

function paint(mask, { width, height }) {
  const pixels = new ImageData(width, height)
  for (let i = 0; i < mask.length; i++) {
    if (!mask[i]) continue
    const border =
      !(i % width) ||
      (i + 1) % width === 0 ||
      !mask[i - 1] ||
      !mask[i + 1] ||
      !mask[i - width] ||
      !mask[i + width]
    const j = i * 4
    pixels.data[j] = 255
    pixels.data[j + 1] = border ? 51 : 92
    pixels.data[j + 2] = border ? 32 : 26
    pixels.data[j + 3] = border ? 255 : 122
  }
  return pixels
}

// Capture only representative moments. Every frame number, PTS and score
// stays in the report even when the number of failures is large.
function confirmed(state, limit) {
  return limit != null && (state.issue ? state.trusted?.score : state.score) > limit
}

async function evidence(results, sources, limit, signal) {
  const { states, peak } = results.all
  const valid = states.filter((s) => s.score != null)
  if (!valid.length) return []
  const bad = valid.filter((s) => confirmed(s, limit))
  const keyframes = [
    ...new Set([peak, bad[0], bad.at(-1), ...bad.slice(0, 5), valid[0], valid.at(-1)].filter(Boolean)),
  ].slice(0, 5)
  const images = await screenshots(sources, keyframes, signal)
  const canvas = Object.assign(el('canvas'), results.grid)
  const ctx = canvas.getContext('2d')
  return keyframes.map((state, i) => {
    ctx.putImageData(paint(results.maskFor(state), results.grid), 0, 0)
    return { index: states.indexOf(state), images: images[i], mask: canvas.toDataURL('image/png') }
  })
}

// Piecewise-constant area, not an interpolated curve. Keep short flashes
// visible by also marking the exact peak time with a separate button.
function drawStrip(canvas, states, peak, limit) {
  const ctx = canvas.getContext('2d')
  const { width, height } = canvas
  ctx.clearRect(0, 0, width, height)
  for (const [i, state] of states.entries()) {
    const x = state.at * width
    const dx = Math.max(1, ((states[i + 1]?.at ?? 1) - state.at) * width)
    if (state.score == null) {
      ctx.fillStyle = '#89909b40'
      ctx.fillRect(x, 0, dx, height)
    } else if (state.score) {
      const h = Math.max(2, (state.score / peak.score) * (height - 8))
      const over = confirmed(state, limit)
      ctx.fillStyle = over ? '#de2e4280' : '#f775424d'
      ctx.fillRect(x, height - h, dx, h)
      ctx.fillStyle = over ? '#c82038' : '#f16832'
      ctx.fillRect(x, height - h, dx, 4)
      if (state.issue && !over) ctx.fillStyle = '#b98026'
      if (over || state.issue) ctx.fillRect(x, 0, Math.max(3, dx), 7)
    }
  }
}

export function visualDiff(screens, options, seek, pause, timeLabel, notify) {
  const sources = () => screens.map((s) => s.source())
  const lanes = sources()
  const pairName = (a, b) => lanes[a].name + ' / ' + lanes[b].name
  const pairs = []
  for (const [a, left] of lanes.entries())
    for (const [b, right] of lanes.entries()) {
      if (a < b) pairs.push([left.key + '-' + right.key, pairName(a, b)])
    }
  if (pairs.length > 1) pairs.unshift(['all', 'All pairs'])
  const pair = dropdown('Screen pair', pairs)
  pair.value = pairs.some(([k]) => k === options.pair) ? options.pair : pairs[0][0]
  const mode = dropdown('Image difference mode', [
    ['changes', 'Motion changes'],
    ['pixels', 'Pixel colors'],
  ])
  mode.value = options.mode
  const info = el('span', 'mp-diff-readout')
  const peak = button('', null, () => (root.dataset.state === 'error' ? refresh() : jump()), 'mp-peak')
  const strip = el('canvas')
  strip.width = 1600
  strip.height = 100
  const cursor = el('div', 'mp-needle')
  const pin = button('', null, jump, 'mp-pin')
  pin.setAttribute('aria-label', 'Jump to largest screen difference')
  const heat = el('div', 'mp-heat', strip, cursor, pin)
  const highlight = Object.assign(el('input'), { type: 'checkbox', checked: options.highlight })
  const crop = button('Select area', null, () => selectArea(!selecting), 'mp-crop')
  const clear = button(
    'Reset',
    null,
    () => {
      options.region = null
      selectArea(false)
      compare()
    },
    'mp-reset',
  )
  clear.title = 'Compare the entire display'
  const hint = el('span', 'mp-diff-hint')
  const limit = Object.assign(el('input'), {
    type: 'number',
    min: '0',
    max: '100',
    step: 'any',
    required: true,
    value: String(Number((options.limit * 100).toFixed(8))),
  })
  limit.setAttribute('aria-label', 'Screen difference (%)')
  limit.title = 'Maximum differing area for each pair. Set a percentage from 0 to 100.'
  const count = el('span', 'mp-over-count')
  const previous = button('', 'right', () => jumpOver(-1), 'mp-prev-over')
  const next = button('', 'right', () => jumpOver(1), 'mp-next-over')
  previous.setAttribute('aria-label', (previous.title = 'Previous over-limit frame'))
  next.setAttribute('aria-label', (next.title = 'Next over-limit frame'))
  const root = el(
    'section',
    'mp-diff',
    el('div', 'mp-diff-head', el('strong', '', 'Screen diff'), mode, pair),
    el('div', 'mp-diff-values', info, peak),
    heat,
    el('div', 'mp-limits', el('label', '', 'Limit (%)', limit), count, previous, next),
    el('div', 'mp-diff-options', el('label', '', highlight, 'Highlight'), crop, clear, hint),
  )
  root.setAttribute('aria-label', 'Screen differences')
  const layers = lanes.map((l) =>
    overlay(l, (area) => {
      if (area) options.region = area
      selectArea(false)
      compare()
    }),
  )
  let scan, results, comparison, times, last, controller, timer
  let over = []
  pair.title = 'Filter this timeline. The verdict and report always use all included pairs.'
  let progress = 0,
    selecting = false

  function selectArea(on) {
    selecting = on
    if (on) pause()
    crop.setAttribute('aria-pressed', String(on))
    crop.textContent = on ? 'Cancel' : 'Select area'
    clear.hidden = !options.region || on
    for (const { layer, outline } of layers) {
      layer.classList.toggle('mp-selecting', on)
      outline(options.region)
    }
    hint.textContent = on ? 'Drag on a screen' : options.region ? 'Custom area' : 'Full screen'
  }
  function jumpOver(direction) {
    const index = frameAt(times, progress, 0)
    const current = comparison.states[index]
    const state =
      direction > 0
        ? over.find((s) => s.at > current.at) || over[0]
        : over.findLast((s) => s.at < current.at) || over.at(-1)
    if (state) seek(state.at)
  }
  function clearFlags() {
    info.classList.remove('mp-over')
    for (const l of lanes) l.stage.parentElement?.classList.remove('mp-over')
  }
  function hideMasks() {
    for (const { canvas } of layers) canvas.hidden = true
  }
  function show(at) {
    progress = at
    cursor.style.left = percent(at)
    if (!comparison) return
    const state = comparison.states[frameAt(times, at, 0)]
    if (last === state) return
    last = state
    clearFlags()
    hideMasks()
    if (state.score == null) {
      info.textContent = 'Outside shared footage'
      return
    }
    const { a, b, score } = state
    info.textContent = areaLabel(score) + ' · ' + pairName(a, b)
    if (state.issue) info.textContent += ' · Check sync (' + state.issue + ')'
    if (limit.validity.valid && confirmed(state, options.limit)) {
      info.classList.add('mp-over')
      for (const index of state.issue ? [state.trusted.a, state.trusted.b] : [a, b])
        lanes[index].stage.parentElement?.classList.add('mp-over')
    }
    if (!score || !options.highlight) return
    const image = paint(results.maskFor(state), scan.grid)
    for (const index of [a, b]) {
      const canvas = layers[index].canvas
      if (canvas.width !== image.width) canvas.width = image.width
      if (canvas.height !== image.height) canvas.height = image.height
      canvas.getContext('2d').putImageData(image, 0, 0)
      canvas.hidden = false
    }
  }
  function jump() {
    if (comparison?.peak) seek(comparison.peak.at)
  }
  heat.onclick = (e) => {
    if (!comparison || pin.contains(e.target)) return
    const rect = heat.getBoundingClientRect()
    const at = clamp((e.clientX - rect.left) / rect.width)
    if (comparison.peak && Math.abs(at - comparison.peak.at) * rect.width <= 6) jump()
    else seek(comparison.states[frameAt(times, at, 0)].at)
  }
  heat.onpointermove = (e) => {
    if (!comparison) return
    const rect = heat.getBoundingClientRect()
    const at = clamp((e.clientX - rect.left) / rect.width)
    const row = comparison.states[frameAt(times, at, 0)]
    heat.title =
      timeLabel(row.at) +
      ' · ' +
      (row.score == null ? 'Outside shared footage' : areaLabel(row.score) + ' · ' + pairName(row.a, row.b))
  }
  function compare() {
    if (!scan) return
    results = compareScreens(scan, mode.value === 'changes', options.region)
    applyLimit()
  }
  function applyLimit() {
    if (!results) return
    const value = limit.validity.valid ? limit.valueAsNumber / 100 : null
    if (value != null) options.limit = value
    renderStrip()
    const current = results
    const movies = sources()
    notify({
      status: value == null ? 'invalid' : 'complete',
      limit: value,
      mode: options.mode,
      region: options.region,
      sources: movies,
      results: current,
      shots: (signal) => evidence(current, movies, value, signal),
    })
  }
  function renderStrip() {
    if (!results) return
    const value = limit.validity.valid ? options.limit : null
    comparison =
      results.pairs.find((p) => lanes[p.a].key + '-' + lanes[p.b].key === pair.value) ?? results.all
    const { states, peak: best } = comparison
    times = states.map((s) => s.at)
    drawStrip(strip, states, best, value)
    over = value == null ? [] : states.filter((s) => confirmed(s, value))
    previous.disabled = next.disabled = !over.length
    count.classList.toggle('mp-over', over.length > 0)
    count.textContent =
      value == null
        ? 'Enter 0–100'
        : over.length + ' / ' + states.filter((s) => s.score != null).length + ' over'
    const uncertain = states.filter((s) => s.issue).length
    if (uncertain && value != null) count.textContent += ' · ' + uncertain + ' uncertain'
    count.title = 'Red: confirmed violation. Amber: stale frame, capture gap or clock uncertainty.'
    const any = states.some((s) => s.score != null)
    peak.disabled = pin.hidden = !best
    peak.textContent = best
      ? 'Peak ' + areaLabel(best.score) + ' · ' + timeLabel(best.at)
      : any
        ? 'No difference'
        : 'No overlap'
    peak.title = pin.title = best
      ? pairName(best.a, best.b) +
        ' · ' +
        [best.a, best.b].map((i) => '#' + (best.indices[i] + 1)).join(' / ')
      : ''
    if (best) pin.style.left = percent(best.at)
    mode.title = info.title =
      scan.grid.width +
      ' × ' +
      scan.grid.height +
      ' · ' +
      (mode.value === 'changes'
        ? 'Area that changed on just one screen since the first shared frame.'
        : 'Area with different RGB colors.') +
      ' Threshold: 30/255 per channel. All pairs shows the largest pair difference at each instant.'
    last = null
    show(progress)
    root.dataset.state = 'ready'
  }
  limit.oninput = applyLimit
  pair.onchange = () => {
    options.pair = pair.value
    renderStrip()
  }
  mode.onchange = () => {
    options.mode = mode.value
    compare()
  }
  highlight.onchange = () => {
    options.highlight = highlight.checked
    last = null
    show(progress)
  }

  function stop() {
    clearTimeout(timer)
    controller?.abort()
    scan = results = comparison = last = null
    over = []
    previous.disabled = next.disabled = true
    count.textContent = ''
    clearFlags()
    hideMasks()
  }
  function refresh() {
    stop()
    root.dataset.state = 'scanning'
    notify({ status: 'scanning' })
    info.textContent = 'Comparing frames…'
    peak.disabled = pin.hidden = true
    peak.textContent = 'Finding peak…'
    peak.title = info.title = heat.title = ''
    strip.getContext('2d').clearRect(0, 0, strip.width, strip.height)
    controller = new AbortController()
    const { signal } = controller
    // A new selection or sync nudge supersedes any in-flight work.
    timer = setTimeout(async () => {
      try {
        const result = await readScreens(sources(), signal, (i, n) => {
          if (!signal.aborted && (i % 4 === 0 || i === n))
            info.textContent = 'Comparing frames · ' + i + ' / ' + n
        })
        if (signal.aborted) return
        scan = result
        compare()
      } catch {
        if (signal.aborted) return
        stop()
        root.dataset.state = 'error'
        notify({ status: 'decode', limit: options.limit, mode: options.mode, region: options.region })
        info.textContent = 'Cannot read video frames'
        peak.textContent = 'Retry'
        peak.disabled = false
      }
    }, 120)
  }
  selectArea(false)
  refresh()
  return {
    root,
    show,
    refresh,
    destroy() {
      stop()
      for (const layer of layers) layer.destroy()
      root.remove()
    },
  }
}
