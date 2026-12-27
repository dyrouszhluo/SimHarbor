import { button, el, icon, select } from './ui.js'
import { frameAt, frameTime, timeEpsilon } from './motion-pixels.js'
import { visualDiff } from './motion-diff.js'

const names = { ios: 'iOS', android: 'Android', harmony: 'HarmonyOS' }
const fields = ['x', 'y', 'w', 'h', 'opacity', 'rotation']
const labels = ['X', 'Y', 'Width', 'Height', 'Opacity', 'Rotation']
const fmt = (n, digits = 2) => String(Number(n.toFixed(digits)))
const pct = (n) => fmt(n * 100) + '%'
const ms = (n) => fmt(n, 1) + ' ms'

function svg(tag, attrs = {}, text) {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag)
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v)
  if (text != null) node.textContent = text
  return node
}

// Raw playback uses elapsed milliseconds. When comparing, the host supplies the
// exact active interval and signed progress knots used by the verdict.
function series(trace, channel, track, full) {
  const rows = trace.samples
  const first = rows.find((s) => s.value)?.value
  if (!first) return null
  let start = 0,
    end = rows.length - 1
  if (track) {
    // Match both ends because adjacent samples can share a timestamp.
    start = rows.findIndex(
      (s, i) =>
        (track.startMs == null || s.t === track.startMs) &&
        Math.abs(rows[i + track.points.length - 1]?.t - s.t - track.durationMs) < 1e-6,
    )
    if (start < 0) return null
    end = start + track.points.length - 1
  } else if (!full) {
    const moves = rows.flatMap((s, i) =>
      i > 0 && fields.some((k) => s.value?.[k] !== rows[i - 1].value?.[k]) ? [i] : [],
    )
    if (moves.length) {
      start = moves[0] - 1
      end = moves.at(-1)
    }
  }
  const duration = track ? track.durationMs : rows[end].t - rows[start].t
  const points = rows.slice(start, end + 1).map((s, i) => {
    const prev = rows[start + i - 1]
    const gap =
      !track &&
      i > 0 &&
      (s.missed || (!s.held && s.t - prev.t > 100 && fields.some((k) => s.value?.[k] !== prev.value?.[k])))
    return {
      t: track ? track.points[i][0] : s.t - rows[start].t,
      y: track ? track.points[i][1] : s.value && s.value[channel] - first[channel],
      value: s.value,
      gap,
    }
  })
  return { first, points, duration, unit: trace.unit, startMs: rows[start].t, traceEndMs: rows.at(-1).t }
}

function sample(points, time) {
  const i = points.findIndex((p) => p.t >= time)
  if (i < 0) return points.at(-1)
  const b = points[i],
    a = points[i - 1]
  if (!a || b.t === time) return b
  if (!a.value || !b.value || b.gap) return null
  const mix = (x, y) => x + (y - x) * ((time - a.t) / (b.t - a.t))
  const value = {}
  for (const k of fields) value[k] = mix(a.value[k], b.value[k])
  return { t: time, y: mix(a.y, b.y), value }
}

// The same bounds, relative to each starting center, keep motion comparable
// across devices with different window insets.
function viewBox(lines) {
  let left = 0,
    top = 0,
    right = 0,
    bottom = 0
  for (const { first, points } of lines) {
    for (const { value } of points) {
      if (!value) continue
      const { x, y, w, h, rotation } = value
      const a = (rotation * Math.PI) / 180
      const c = Math.abs(Math.cos(a)),
        s = Math.abs(Math.sin(a))
      const dx = (w * c + h * s) / 2,
        dy = (w * s + h * c) / 2
      left = Math.min(left, x - first.x - dx)
      top = Math.min(top, y - first.y - dy)
      right = Math.max(right, x - first.x + dx)
      bottom = Math.max(bottom, y - first.y + dy)
    }
  }
  const pad = Math.max(right - left, bottom - top, 1) * 0.08
  return [left - pad, top - pad, right - left + 2 * pad, bottom - top + 2 * pad].join(' ')
}

function indexed(movie) {
  const pts = movie?.ptsMs
  return (
    typeof movie?.url === 'string' &&
    movie.url.startsWith('blob:') &&
    Number.isFinite(movie.offsetMs) &&
    Number.isFinite(movie.durationMs) &&
    Array.isArray(pts) &&
    pts[0] === 0 &&
    movie.durationMs > pts.at(-1) &&
    pts.every((t, i) => Number.isFinite(t) && (!i || t > pts[i - 1]))
  )
}

function screen(line, movie, span, adjustment, changed) {
  const name = names[line.key]
  const { ptsMs: pts, durationMs, offsetMs, uncertaintyMs } = movie
  const video = el('video')
  video.muted = true
  video.playsInline = true
  video.preload = 'auto'
  video.disablePictureInPicture = true
  video.setAttribute('aria-label', name + ' screen recording')
  const status = el('span', 'mp-video-state', 'Loading…')
  const stage = el('div', 'mp-screen', video, status)
  const label = el('span', 'mp-pts')
  let target = 0,
    rate = 0,
    pausedFrame = -1,
    lastCorrection = -Infinity,
    aborted = false,
    blocked = false,
    failed = false
  const origin = () => line.startMs + offsetMs + adjustment
  // simctl may stop emitting frames as soon as the display settles. Keep its
  // last real frame visible within the trace, with its original PTS and label.
  const held = (time) =>
    line.key === 'ios' && time >= durationMs && time <= offsetMs + line.traceEndMs + timeEpsilon
  function neighbor(progress, direction) {
    if (!span || failed) return
    const time = origin() + progress * span
    const index = frameAt(pts, time)
    const next = direction < 0 && time >= durationMs && !held(time) ? pts.length - 1 : index + direction
    if (next < 0 || next >= pts.length) return
    // A trimmed interval can start in the middle of a held movie frame.
    if ((pts[next + 1] ?? durationMs) <= origin() + timeEpsilon || pts[next] > origin() + span + timeEpsilon)
      return
    return Math.max(0, Math.min(1, (pts[next] - origin()) / span))
  }
  function message(text) {
    video.style.visibility = text ? 'hidden' : 'visible'
    status.hidden = !text
    if (status.textContent !== text) status.textContent = text
  }
  function sync() {
    if (aborted || failed) return
    const index = frameAt(pts, target)
    if (index < 0 || (target >= durationMs && !held(target))) {
      video.pause()
      label.textContent = '—'
      label.title = ''
      message('Outside recording')
      return
    }
    if (!video.readyState) return
    // Native playback follows one shared clock. Paused scrubbing instead addresses
    // a presentation interval exactly, including B-frames and uneven screen updates.
    if (rate >= 0.0625 && rate <= 16 && !blocked && !held(target)) {
      pausedFrame = -1
      if (video.playbackRate !== rate) video.playbackRate = rate
      // Give the decoder a chance to present a frame after a costly seek.
      const now = performance.now()
      const drift = Math.abs(video.currentTime * 1000 - target)
      if (video.paused || (!video.seeking && now - lastCorrection > 180 && drift > 45)) {
        lastCorrection = now
        video.currentTime = Math.max(0, target) / 1000
      }
      if (video.paused)
        video.play().catch((e) => {
          if (aborted || e.name === 'AbortError') return
          blocked = true
          sync()
        })
    } else {
      video.pause()
      // Avoid a seek loop on browsers that round currentTime.
      if (pausedFrame !== index) {
        pausedFrame = index
        video.currentTime = frameTime(movie, index)
      }
    }
    const pending = video.seeking || video.readyState < 2
    message(pending ? 'Seeking…' : '')
    const visible = video.paused ? index : Math.max(0, frameAt(pts, video.currentTime * 1000))
    const stamp =
      '#' + (visible + 1) + ' / ' + pts.length + ' · ' + ms(pts[visible]) + (held(target) ? ' · Held' : '')
    if (label.textContent !== stamp) {
      label.textContent = stamp
      label.title = 'Source frame ' + (visible + 1) + ' · PTS ' + fmt(pts[visible], 3) + ' ms'
    }
  }
  video.onloadedmetadata = video.oncanplay = video.onseeked = sync
  video.onerror = () => {
    failed = true
    label.textContent = '—'
    label.title = ''
    message('Video unavailable')
    changed(adjustment)
  }
  video.src = movie.url

  const note = el(
    'span',
    'mp-estimate',
    'Offset ' + ms(offsetMs) + (Number.isFinite(uncertaintyMs) ? ' ± ' + ms(uncertaintyMs) : ''),
  )
  note.title = movie.method || ''
  const delta = Object.assign(el('input'), {
    type: 'number',
    step: 'any',
    min: -durationMs,
    max: durationMs,
    value: fmt(adjustment, 3),
  })
  delta.setAttribute('aria-label', name + ' video adjustment (ms)')
  function adjust(value) {
    if (Number.isFinite(value) && Math.abs(value) <= durationMs) {
      adjustment = value
      changed(adjustment)
    }
    delta.value = fmt(adjustment, 3)
  }
  delta.onchange = () => adjust(delta.valueAsNumber)
  delta.onkeydown = (e) => {
    if (e.key === 'Enter') delta.blur()
  }
  function nudge(direction) {
    const buttonName = name + (direction > 0 ? ' later' : ' earlier') + ' frame'
    const jump = button(direction > 0 ? '+1' : '−1', null, () => {
      const index = frameAt(pts, target)
      const next = direction < 0 && target >= durationMs && !held(target) ? pts.length - 1 : index + direction
      if (pts[next] != null) adjust(adjustment + pts[next] - target)
    })
    jump.title = buttonName
    jump.setAttribute('aria-label', buttonName)
    return jump
  }
  const controls = el(
    'div',
    'mp-correct',
    el('b', 'mp-' + line.key, name),
    note,
    el('div', 'mp-nudge', nudge(-1), delta, nudge(1)),
  )
  return {
    stage,
    label,
    controls,
    neighbor,
    source() {
      const hold = held(durationMs)
      return {
        key: line.key,
        name,
        movie,
        video,
        stage,
        origin: origin(),
        adjustment,
        span,
        hold,
        end: hold ? offsetMs + line.traceEndMs : durationMs,
      }
    },
    show(progress, speed) {
      target = origin() + progress * span
      rate = speed
      sync()
    },
    destroy() {
      aborted = true
      video.onloadedmetadata = video.oncanplay = video.onseeked = video.onerror = null
      video.pause()
      video.removeAttribute('src')
      video.load()
    },
  }
}

function preview(line, box, channel, normalized, total) {
  const { key, first, duration, unit } = line
  const stage = svg('svg', { class: 'mp-stage', viewBox: box, 'aria-hidden': true })
  const shape = svg('rect', { fill: 'currentColor' })
  const notch = svg('circle', { fill: 'white' })
  const model = svg('g')
  model.append(shape, notch)
  function position(v) {
    model.setAttribute(
      'transform',
      'translate(' + (v.x - first.x) + ' ' + (v.y - first.y) + ') rotate(' + v.rotation + ')',
    )
    model.setAttribute('opacity', v.opacity)
    const r = Math.min(v.w, v.h) * 0.2
    for (const [k, n] of Object.entries({ x: -v.w / 2, y: -v.h / 2, width: v.w, height: v.h, rx: r }))
      shape.setAttribute(k, n)
    notch.setAttribute('cx', v.w / 2 - r)
    notch.setAttribute('cy', r - v.h / 2)
    notch.setAttribute('r', r / 3)
  }
  position(first)
  const ghost = shape.cloneNode()
  ghost.setAttribute('transform', model.getAttribute('transform'))
  ghost.setAttribute('class', 'mp-origin')
  stage.append(ghost, model)
  const value = el('strong'),
    detail = el('span')
  const suffix = channel === 'rotation' ? '°' : channel === 'opacity' ? '' : ' ' + unit
  line.show = (point) => {
    const v = point?.value
    model.setAttribute('visibility', v ? 'visible' : 'hidden')
    if (v) position(v)
    value.textContent = v ? (normalized ? pct(point.y) : fmt(v[channel]) + suffix) : 'No sample'
    if (!v) {
      detail.textContent = '—'
      return
    }
    const change = normalized ? fmt(point.y * Math.abs(line.delta)) : 'Δ ' + fmt(point.y)
    detail.textContent = change + suffix + ' · ' + ms(point.t * (normalized ? duration : total))
  }
  const lane = el('div', 'mp-lane mp-' + key, el('b', '', names[key]))
  if (line.screen) lane.append(line.screen.stage, line.screen.label)
  else {
    lane.append(stage)
    if (line.hasScreens) lane.append(el('span', 'mp-pts', 'Geometry only'))
  }
  lane.append(value, detail)
  return lane
}

function plot(chart, lines, normalized, duration, seek) {
  const width = Math.max(180, chart.clientWidth),
    height = chart.clientHeight || 202
  const points = lines.flatMap((s) => s.points.map((p) => p.y).filter(Number.isFinite))
  const low = Math.min(0, ...points),
    high = Math.max(0, ...points)
  const base = 10 ** Math.floor(Math.log10((high - low || 1) / 5))
  const step = [1, 2, 2.5, 5, 10].map((x) => x * base).find((v) => v * 5 >= high - low) || base * 10
  const from = Math.floor(low / step),
    to = Math.max(from + 1, Math.ceil(high / step))
  const format = (v) => (normalized ? pct(v) : fmt(v, 4))
  const left = Math.max(38, Math.max(format(from * step).length, format(to * step).length) * 7 + 10)
  const right = width - 19,
    bottom = height - 24
  chart.parentNode.style.setProperty('--mp-axis-start', left + 'px')
  const x = (v) => left + (right - left) * v
  const y = (v) => bottom - ((bottom - 10) * (v / step - from)) / (to - from)
  chart.replaceChildren()
  for (let i = from; i <= to; i++) {
    const at = y(i * step)
    chart.append(
      svg('line', { x1: left, x2: right, y1: at, y2: at, class: i === 0 ? 'mp-zero' : 'mp-grid' }),
      svg('text', { x: left - 8, y: at + 4, 'text-anchor': 'end' }, format(i * step)),
    )
  }
  const ticks = width < 360 ? 2 : 4
  for (let i = 0; i <= ticks; i++) {
    if (i && !duration) break
    const t = i / ticks
    chart.append(
      svg(
        'text',
        { x: x(t), y: height - 4, 'text-anchor': 'middle' },
        normalized ? pct(t) : fmt(duration * t, 0),
      ),
    )
  }
  const cursor = svg('line', { class: 'mp-cursor', y1: 6, y2: bottom + 4 })
  for (const line of lines) {
    let path = '',
      verb = 'M'
    for (const p of line.points) {
      if (!Number.isFinite(p.y)) {
        verb = 'M'
        continue
      }
      path += (p.gap ? 'M' : verb) + x(p.t) + ' ' + y(p.y)
      verb = 'L'
    }
    chart.append(svg('path', { class: 'mp-' + line.key, d: path }))
  }
  chart.append(cursor)
  for (const line of lines) {
    line.dot = svg('circle', { class: 'mp-' + line.key, r: 4 })
    chart.append(line.dot)
  }
  const scrub = (e) => seek((e.clientX - chart.getBoundingClientRect().left - left) / (right - left))
  chart.onpointerdown = (e) => {
    if (!duration) return
    chart.setPointerCapture(e.pointerId)
    scrub(e)
  }
  chart.onpointermove = (e) => {
    if (chart.hasPointerCapture(e.pointerId)) scrub(e)
  }
  return (fraction, speed) => {
    cursor.setAttribute('x1', x(fraction))
    cursor.setAttribute('x2', x(fraction))
    for (const line of lines) {
      const point = sample(line.points, fraction)
      line.dot.setAttribute('visibility', point?.value ? 'visible' : 'hidden')
      if (point?.value) {
        line.dot.setAttribute('cx', x(point.t))
        line.dot.setAttribute('cy', y(point.y))
      }
      line.show(point)
      line.screen?.show(fraction, (speed * line.span) / (duration || 1))
    }
  }
}

export function motionPlayer(onAnalysis = () => {}) {
  const root = el('div', 'motion-player')
  const chart = svg('svg', { class: 'mp-chart', role: 'img' })
  const title = el('strong'),
    axis = el('span'),
    lanes = el('div', 'mp-lanes')
  const plotBox = el('div', 'mp-plot', el('div', 'mp-heading', title, axis), chart)
  const position = el('span', 'mp-time')
  const speed = select(['0.25×', '0.5×', '1×', '2×'], '1×')
  speed.setAttribute('aria-label', 'Playback speed')
  const scrubber = Object.assign(el('input'), { type: 'range', min: 0, max: 10000, step: 1, value: 0 })
  scrubber.setAttribute('aria-label', 'Playback position')
  const full = Object.assign(el('input'), { type: 'checkbox' })
  const idle = el('label', '', full, 'Include idle')
  function control(name, symbol, fn) {
    const node = button('', symbol, fn, 'icon')
    node.setAttribute('aria-label', name)
    node.title = name
    return node
  }
  const prev = control('Previous sample', 'right', () => step(-1))
  const next = control('Next sample', 'right', () => step(1))
  const play = control('Play', 'play', () => (frame ? pause() : start()))
  const controls = el('div', 'mp-controls', prev, play, next, scrubber, position, speed, idle)
  const body = el('div', 'mp-body', plotBox, lanes)
  const source = select([])
  source.setAttribute('aria-label', 'Frame reference')
  const align = el('div', 'mp-adjustments')
  const corrections = el(
    'details',
    'mp-sync',
    el('summary', '', 'Video sync'),
    el(
      'p',
      '',
      'Adjust each video in milliseconds or step its source by one frame. Positive values show later frames. Curve measurements stay unchanged.',
    ),
    align,
  )
  const adjustments = new Map()
  const diffOptions = { mode: 'changes', pair: 'all', highlight: true, region: null, limit: 0.01 }
  let diff
  const reference = el('div', 'mp-reference', el('label', '', 'Step by', source), corrections)
  let screens = {}
  let frame,
    times,
    duration,
    update,
    normalized,
    progress = 0
  const resize = new ResizeObserver(() => {
    if (chart.isConnected) redraw?.()
  })
  let redraw
  function pause() {
    if (!frame) return
    cancelAnimationFrame(frame)
    frame = null
    play.title = 'Play'
    play.setAttribute('aria-label', play.title)
    play.replaceChildren(icon('play'))
    render(progress)
  }
  function render(target) {
    progress = Math.min(1, Math.max(0, target))
    scrubber.value = Math.round(progress * 10000)
    position.textContent = normalized ? pct(progress) : ms(progress * duration)
    scrubber.setAttribute('aria-valuetext', position.textContent)
    const movie = screens[source.value]
    prev.disabled = movie ? movie.neighbor(progress, -1) == null : progress <= 0
    next.disabled = movie ? movie.neighbor(progress, 1) == null : progress >= 1 || !duration
    update?.(progress, frame ? parseFloat(speed.value) : 0)
    diff?.show(progress)
  }
  function seek(target) {
    pause()
    render(target)
  }
  function start() {
    if (!duration) return
    if (progress === 1) render(0)
    let last = performance.now()
    const tick = (now) => {
      render(progress + (Math.max(0, now - last) * parseFloat(speed.value)) / duration)
      last = now
      if (progress === 1 || !root.isConnected) pause()
      else frame = requestAnimationFrame(tick)
    }
    frame = requestAnimationFrame(tick)
    play.title = 'Pause'
    play.setAttribute('aria-label', play.title)
    play.replaceChildren(icon('pause'))
  }
  function step(direction) {
    const movie = screens[source.value]
    if (movie) return seek(movie.neighbor(progress, direction) ?? progress)
    if (direction > 0) seek(times.find((t) => t > progress) ?? 1)
    else seek(times.filter((t) => t < progress).at(-1) ?? 0)
  }
  source.onchange = () => {
    const kind = source.value === 'samples' ? 'sample' : 'frame'
    for (const [b, prefix] of [
      [prev, 'Previous'],
      [next, 'Next'],
    ]) {
      b.title = prefix + ' ' + kind
      b.setAttribute('aria-label', b.title)
    }
    seek(progress)
  }
  scrubber.oninput = () => seek(scrubber.valueAsNumber / 10000)
  controls.onkeydown = (e) => {
    if (e.target !== scrubber && ![prev, play, next].includes(e.target)) return
    if (!['ArrowLeft', 'ArrowRight'].includes(e.key) || e.altKey || e.metaKey || e.ctrlKey) return
    e.preventDefault()
    step(e.key === 'ArrowLeft' ? -1 : 1)
  }
  function destroy() {
    pause()
    resize.disconnect()
    diff?.destroy()
    diff = null
    for (const video of Object.values(screens)) video.destroy()
    screens = {}
    chart.onpointerdown = chart.onpointermove = full.onchange = redraw = update = null
  }
  function set(traces = {}, channel = 'y', report = null, movies = {}, analyze = true) {
    destroy()
    normalized = !!report
    const lines = []
    for (const key of Object.keys(names)) {
      const trace = traces[key],
        track = report?.tracks[key]
      if (!trace || (report && !track?.points.length)) continue
      const data = series(trace, channel, track, full.checked)
      if (data) lines.push({ ...data, key, delta: track?.delta })
    }
    if (!lines.length) {
      onAnalysis({ ...diffOptions, status: 'missing', normalized, durationMs: 0 })
      root.replaceChildren(
        el(
          'div',
          'mp-empty',
          icon('waves'),
          normalized
            ? 'No complete tracks to compare.'
            : Object.keys(traces).length
              ? 'No samples for the selected targets.'
              : 'Choose a recording to preview its motion.',
        ),
      )
      return
    }
    duration = Math.max(...lines.map((l) => l.duration))
    if (!normalized && duration) {
      for (const line of lines) for (const point of line.points) point.t /= duration
    }
    times = [...new Set(lines.flatMap((l) => l.points.map((p) => p.t)))].sort((a, b) => a - b)
    idle.hidden = normalized
    full.onchange = () => set(traces, channel, report, movies, analyze)
    play.disabled = next.disabled = scrubber.disabled = !duration
    const label = labels[fields.indexOf(channel)]
    title.textContent = label + (normalized ? ' · Normalized change' : ' · Change from start')
    axis.textContent = normalized ? 'Progress' : 'Time (ms)'
    chart.setAttribute('aria-label', title.textContent + ' by ' + axis.textContent)
    const box = viewBox(lines)
    const preferred = source.value
    source.replaceChildren()
    align.replaceChildren()
    for (const line of lines) {
      const k = line.key,
        movie = movies[k]
      if (!indexed(movie)) continue
      line.span = normalized ? line.duration : duration
      const id = k + '-' + (traces[k].recordingId ?? movie.url)
      const video = screen(line, movie, line.span, adjustments.get(id) ?? 0, (shift) => {
        adjustments.set(id, shift)
        seek(progress)
        diff?.refresh()
      })
      screens[k] = line.screen = video
      source.add(new Option(names[k] + ' frames', k))
      align.append(video.controls)
    }
    const hasScreens = !!source.length
    for (const line of lines) line.hasScreens = hasScreens
    reference.hidden = !hasScreens
    root.classList.toggle('mp-with-video', hasScreens)
    source.add(new Option('Trace samples', 'samples'))
    if (screens[preferred]) source.value = preferred
    lanes.replaceChildren(...lines.map((l) => preview(l, box, channel, normalized, duration)))
    root.replaceChildren(body, controls, reference)
    if (analyze && Object.keys(screens).length >= 2) {
      diff = visualDiff(
        Object.values(screens),
        diffOptions,
        seek,
        pause,
        (t) => (normalized ? pct(t) : ms(t * duration)),
        (result) => onAnalysis({ ...result, normalized, durationMs: duration }),
      )
      plotBox.append(diff.root)
    } else onAnalysis({ ...diffOptions, status: 'missing', normalized, durationMs: duration })
    redraw = () => {
      update = plot(chart, lines, normalized, duration, seek)
      render(progress)
    }
    progress = 0
    source.onchange()
    redraw()
    resize.observe(chart)
  }
  set()
  return { root, set, seek, destroy }
}
