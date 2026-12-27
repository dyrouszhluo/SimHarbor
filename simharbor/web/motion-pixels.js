// Timeline positions are fractions. Source timestamps and offsets are milliseconds.
export const timeEpsilon = 1e-6
export function frameAt(pts, time, epsilon = timeEpsilon) {
  let lo = 0,
    hi = pts.length
  while (lo < hi) {
    const mid = (lo + hi) >>> 1
    if (pts[mid] <= time + epsilon) lo = mid + 1
    else hi = mid
  }
  return lo - 1
}

// Use the middle of the presentation interval for both playback and readback.
// This avoids the rounding ambiguity of seeking to a boundary between frames.
export function frameTime(movie, index) {
  return (movie.ptsMs[index] + (movie.ptsMs[index + 1] ?? movie.durationMs)) / 2000
}

// A frame can be addressable yet too old to adjudicate a moving object.
// Never retime the movie to fit the expected curve. Keep raw scores for inspection.
const qualityLimits = { maxGapMs: 100, maxSkewMs: 50 }

function sampleTiming({ movie, origin, span, end }, index, at) {
  if (index < 0) return null
  const start = movie.ptsMs[index]
  const next = movie.ptsMs[index + 1] ?? end
  const time = origin + at * span
  return {
    ageMs: Math.max(0, time - start),
    gapMs: Math.max(0, Math.min(next, origin + span) - Math.max(start, origin)),
    uncertaintyMs: movie.uncertaintyMs ?? 0,
  }
}

function timingIssue(left, right) {
  if (!left || !right) return null
  const { maxGapMs, maxSkewMs } = qualityLimits
  if (Math.max(left.gapMs, right.gapMs) > maxGapMs + timeEpsilon) return 'gap'
  if (Math.max(left.ageMs, right.ageMs) > maxSkewMs + timeEpsilon) return 'stale'
  const skew = Math.abs(left.ageMs - right.ageMs) + left.uncertaintyMs + right.uncertaintyMs
  return skew > maxSkewMs + timeEpsilon ? 'clock' : null
}

export function framePlan(sources) {
  const times = new Set([0, 1])
  for (const { movie, origin, span, end, hold } of sources) {
    if (!span) continue
    // The held simctl frame is valid through the last trace sample itself.
    const stop = hold ? end + 2 * timeEpsilon : end
    for (const t of [...movie.ptsMs, stop]) {
      const at = (t - origin) / span
      if (at > 0 && at < 1) times.add(at)
    }
  }
  // A new comparison is needed whenever ANY screen changes frame, including
  // frames too short to be reached by stepping on a different platform.
  const rows = []
  for (const at of [...times].sort((a, b) => a - b)) {
    const indices = sources.map(({ movie, origin, span, end, hold }) => {
      const t = origin + at * span
      if (hold ? t > end + timeEpsilon : t >= end - timeEpsilon) return -1
      return frameAt(movie.ptsMs, t)
    })
    if (!rows.length || indices.some((n, i) => n !== rows.at(-1).indices[i])) {
      const timing = sources.map((source, i) => sampleTiming(source, indices[i], at))
      rows.push({ at, indices, timing })
    }
  }
  return rows
}

function waitFor(video, event, signal) {
  return new Promise((resolve, reject) => {
    const fail = () => finish(new Error('Frame unavailable'))
    const finish = (error) => {
      clearTimeout(timer)
      video.removeEventListener(event, done)
      video.removeEventListener('error', fail)
      signal.removeEventListener('abort', fail)
      if (error) reject(error)
      else resolve()
    }
    const done = () => finish()
    const timer = setTimeout(fail, 12000)
    video.addEventListener(event, done)
    video.addEventListener('error', fail)
    signal.addEventListener('abort', fail)
    if (video.error || signal.aborted) fail()
  })
}

// Dedicated decoders never move the user's playhead. Read each distinct
// presentation frame once, even when several other screens change during it.
async function decode(movie, indices, grid, signal, tick) {
  const frames = new Map()
  if (!indices.size) return frames
  const video = document.createElement('video')
  const canvas = document.createElement('canvas')
  const ctx = canvas.getContext('2d', { willReadFrequently: true })
  video.muted = video.playsInline = true
  video.preload = 'auto'
  try {
    video.src = movie.url
    await waitFor(video, 'loadeddata', signal)
    // Analysis uses a common grid. Export reads selected source frames again
    // at their original aspect ratio without moving the playback cursor.
    const scale = Math.min(1, 960 / Math.max(video.videoWidth, video.videoHeight))
    canvas.width = grid?.width ?? Math.max(1, Math.round(video.videoWidth * scale))
    canvas.height = grid?.height ?? Math.max(1, Math.round(video.videoHeight * scale))
    ctx.imageSmoothingQuality = 'high'
    for (const index of indices) {
      signal.throwIfAborted()
      video.currentTime = frameTime(movie, index)
      await waitFor(video, 'seeked', signal)
      if (video.readyState < 2) await waitFor(video, 'canplay', signal)
      if (frameAt(movie.ptsMs, video.currentTime * 1000) !== index) throw Error('Frame not addressable')
      ctx.drawImage(video, 0, 0, canvas.width, canvas.height)
      frames.set(
        index,
        grid ? ctx.getImageData(0, 0, grid.width, grid.height).data : canvas.toDataURL('image/jpeg', 0.9),
      )
      tick?.()
    }
    return frames
  } finally {
    video.removeAttribute('src')
    video.load()
  }
}

export async function readScreens(sources, signal, progress) {
  const rows = framePlan(sources)
  const needed = sources.map((_, i) => new Set(rows.map((r) => r.indices[i]).filter((n) => n >= 0)))
  const count = needed.reduce((sum, set) => sum + set.size, 0)
  // Bound cached RGBA samples to 72 MiB. Reduce spatial resolution on long
  // recordings; keep all frame transitions, including one-frame flashes.
  const side = Math.min(160, Math.floor(Math.sqrt((72 * 1024 * 1024) / (8 * Math.max(1, count)))))
  const wide = sources[0].movie.width > sources[0].movie.height
  const grid = { width: wide ? side * 2 : side, height: wide ? side : side * 2 }
  let done = 0
  const tick = () => progress(++done, count)
  const frames = await Promise.all(
    sources.map(({ movie }, i) => decode(movie, needed[i], grid, signal, tick)),
  )
  return { frames, grid, rows }
}

// A change in any RGB channel of at least 30/255 counts as visible. In
// changes mode, compare two masks relative to each screen's own first frame.
function different(a, b, i) {
  return (
    Math.abs(a[i] - b[i]) >= 30 || Math.abs(a[i + 1] - b[i + 1]) >= 30 || Math.abs(a[i + 2] - b[i + 2]) >= 30
  )
}

function pixelDiff(a, b, firstA, firstB, area, mask) {
  const { left, top, right, bottom, width } = area
  let count = 0
  for (let y = top; y < bottom; y++) {
    for (let x = left; x < right; x++) {
      const i = (y * width + x) * 4
      const changed = firstA ? different(a, firstA, i) !== different(b, firstB, i) : different(a, b, i)
      if (!changed) continue
      if (mask) mask[i / 4] = 1
      count++
    }
  }
  return count / ((right - left) * (bottom - top))
}

export function compareScreens(scan, changes, region) {
  const { rows, frames, grid } = scan
  const { width, height } = grid
  const area = region
    ? {
        width,
        left: Math.floor(region.left * width),
        right: Math.ceil(region.right * width),
        top: Math.floor(region.top * height),
        bottom: Math.ceil(region.bottom * height),
      }
    : { width, left: 0, right: width, top: 0, bottom: height }
  // Score every available pair independently. Choosing a pair for inspection
  // must never remove failures from the combined result or the export.
  const pairs = []
  for (let a = 0; a < frames.length; a++) {
    for (let b = a + 1; b < frames.length; b++) pairs.push({ a, b, states: [], peak: null })
  }
  const all = { states: [], peak: null }
  for (const { at, indices, timing } of rows) {
    const images = indices.map((index, i) => frames[i].get(index))
    let worst, trusted
    for (const pair of pairs) {
      const { a, b } = pair
      if (!images[a] || !images[b]) {
        pair.states.push({ at, indices })
        continue
      }
      const issue = timing ? timingIssue(timing[a], timing[b]) : null
      if (changes && !pair.first) {
        pair.first = images
        pair.referenceIssue = issue
      }
      const score = pixelDiff(images[a], images[b], pair.first?.[a], pair.first?.[b], area)
      const state = {
        at,
        indices,
        a,
        b,
        score,
        timing,
        issue: issue || (pair.referenceIssue ? 'reference' : null),
      }
      if (!state.issue && (!trusted || score > trusted.score)) trusted = state
      pair.states.push(state)
      if (score > 0 && (!pair.peak || score > pair.peak.score)) pair.peak = state
      if (!worst || score > worst.score) worst = state
    }
    all.states.push(worst ? { ...worst, trusted } : { at, indices, timing })
    if (worst?.score > 0 && (!all.peak || worst.score > all.peak.score)) all.peak = all.states.at(-1)
  }
  function maskFor({ a, b, indices }) {
    const { first } = pairs.find((p) => p.a === a && p.b === b)
    const mask = new Uint8Array(width * height)
    pixelDiff(frames[a].get(indices[a]), frames[b].get(indices[b]), first?.[a], first?.[b], area, mask)
    return mask
  }
  return { all, pairs, maskFor, grid, qualityLimits }
}

export async function screenshots(sources, states, signal) {
  const pictures = await Promise.all(
    sources.map(({ movie }, i) => {
      const indices = new Set(states.map((s) => s.indices[i]).filter((n) => n >= 0))
      return decode(movie, indices, null, signal)
    }),
  )
  return states.map(({ indices }) =>
    Object.fromEntries(
      sources.flatMap(({ key }, i) => (indices[i] < 0 ? [] : [[key, pictures[i].get(indices[i])]])),
    ),
  )
}
