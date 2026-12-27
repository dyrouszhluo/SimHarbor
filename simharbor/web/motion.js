import { $, button, call, duration, el, field, icon, modal, notify, request, select } from './ui.js'
import { motionPlayer } from './motion-player.js'
import { judgeScreens } from './motion-verdict.js'

const names = { ios: 'iOS', android: 'Android', harmony: 'HarmonyOS' }
const designScenes = {
  sheet: 'Slide down',
  'sheet-wrong-way': 'Reverse start',
  pair: 'Move together',
  'pair-drift': 'Spacing drift',
}
const scenes = {
  ...designScenes,
  'system-scroll': 'System scroll',
  'linear-scroll': 'Linear scroll',
  'fitted-scroll': 'Fitted scroll',
  manual: 'Manual interaction',
}
const channels = {
  y: 'Vertical · Y',
  x: 'Horizontal · X',
  w: 'Width',
  h: 'Height',
  opacity: 'Opacity',
  rotation: 'Rotation',
}
const verdicts = { passed: 'Consistent', failed: 'Different', inconclusive: 'Inconclusive' }
const reasons = {
  duration: 'duration',
  curve: 'curve',
  direction: 'direction',
  distance: 'travel',
  incomplete: 'incomplete trace',
  peak: 'same-time peak',
  durationMs: 'duration',
  training: 'training error',
  holdout: 'held-out error',
  'playback-range': 'outside playback range',
  baseline: 'design baseline',
}
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const percent = (x) => (100 * x).toFixed(2) + '%'

function labeled(node, label) {
  node.setAttribute('aria-label', label)
  return node
}
function menu(items, label) {
  const node = labeled(select([]), label)
  for (const [key, name] of Object.entries(items)) node.add(new Option(name, key))
  return node
}
function samplingArea() {
  const enabled = field('', '', 'checkbox')
  const fields = el('div', 'mw-fields')
  const inputs = ['Left', 'Top', 'Width', 'Height'].map((name, i) => {
    const input = labeled(field('', i < 2 ? '0' : '1', 'number'), 'Sample ' + name.toLowerCase())
    Object.assign(input, { min: '0', max: '1', step: 'any', required: true })
    fields.append(el('label', '', name, input))
    return input
  })
  const panel = el(
    'div',
    'mw-sampling',
    fields,
    el(
      'small',
      'mw-hint',
      'Use window fractions from 0 to 1. Only targets intersecting this area are sampled. Screen recordings and pixel comparison settings stay unchanged.',
    ),
  )
  panel.hidden = true
  enabled.onchange = () => {
    panel.hidden = !enabled.checked
  }
  function options() {
    if (!enabled.checked) return {}
    const region = inputs.map((input) => input.valueAsNumber)
    const [left, top, width, height] = region
    if (
      !region.every(Number.isFinite) ||
      left < 0 ||
      top < 0 ||
      width <= 0 ||
      height <= 0 ||
      left + width > 1 ||
      top + height > 1
    )
      throw Error('Keep the sampling area inside the window. Width and height must be positive.')
    return { region }
  }
  return { toggle: el('label', '', enabled, 'Limit sampling area'), panel, options }
}
function download(name, data, mime = 'application/json') {
  const link = el('a')
  link.download = name
  link.href = URL.createObjectURL(new Blob([data], { type: mime }))
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 30000)
}
async function saveReport(report, analysis, signal) {
  const response = await fetch('/motion-template.txt', { redirect: 'error', credentials: 'omit', signal })
  if (!response.ok) throw Error('Cannot load the offline report template.')
  const template = await response.text()
  if (analysis.shots) report.visual.shots = await analysis.shots(signal)
  signal.throwIfAborted()
  const data = JSON.stringify(report)
    .replaceAll('<', '\\u003c')
    .replaceAll('>', '\\u003e')
    .replaceAll('&', '\\u0026')
  download(
    'motion-' + report.channel + '.html',
    template.replace('__MOTION_JSON__', () => data),
    'text/html;charset=utf-8',
  )
}

// Native and paired devices use their existing write receipts. Only the host knows the HDC binding.
function watch(local, key, operation, args = {}) {
  const write = ['start', 'stop', 'animate'].includes(operation)
  const id = write ? crypto.randomUUID() : undefined
  if (key === 'ios') return call('touchrig.watch', { operation, ...args }, id)
  if (key === 'android') return call('android.touchrig.watch.' + operation, args, id)
  return local(
    'harmony.touchrig.watch.' + operation,
    write ? { ...args, requestId: id.replaceAll('-', '') } : args,
  )
}

function card(key, enabled, writable) {
  const name = names[key]
  const root = el('div', 'mw-card mw-' + key)
  const selected = labeled(field('', '', 'checkbox'), 'Include ' + name)
  selected.checked = enabled
  const status = el('span', 'mw-state', enabled ? 'Checking…' : 'Not paired')
  root.append(el('div', 'mw-head', el('label', '', selected, name), status))
  if (!enabled) {
    selected.disabled = true
    root.append(
      el(
        'p',
        'mw-hint',
        {
          ios: 'Launch an iOS Debug build with TouchRig enabled.',
          android: 'Pair an Android Debug app with TouchRig enabled.',
          harmony: 'Start the console with --harmony-target and --harmony-bundle to enable ArkUI recording.',
        }[key],
      ),
    )
    return { key, root, enabled, selected }
  }
  const scene = menu(scenes, name + ' scene')
  const target = labeled(field('Target IDs, comma separated', 'lab-sheet'), name + ' targets')
  target.title = 'Up to 8 target IDs'
  target.hidden = true
  const capture = button('Record', 'video', null, 'border')
  const history = labeled(select([]), name + ' recording')
  const node = labeled(select([]), name + ' node')
  const save = button('', 'down', null, 'border icon')
  save.title = 'Download ' + name + ' trace'
  labeled(save, save.title)
  const note = el('small', 'mw-note')
  note.setAttribute('role', 'status')
  const setup = el('div', 'mw-inline', scene, capture)
  setup.hidden = !writable
  root.append(setup, target, el('div', 'mw-inline', history, save), node, note)
  return { key, enabled, writable, root, selected, status, scene, target, capture, history, node, note, save }
}

function fitResult(bundle, verify) {
  const { report, html, playback, sources } = bundle
  const { outcome, model, errors } = report
  const label = verify ? 'Replay' : 'Reference fit'
  const status = { passed: 'Passed', failed: 'Failed', inconclusive: 'Inconclusive' }
  const result = el(
    'div',
    'mw-fit-result',
    el('div', 'mw-fit-row', el('strong', '', label), el('span', 'mw-badge ' + outcome, status[outcome])),
  )
  if (report.reasons?.length)
    result.append(
      el(
        'p',
        '',
        report.reasons
          .map((reason) => (Object.hasOwn(reasons, reason) ? reasons[reason] : reason))
          .join(' · '),
      ),
    )
  if (model) {
    const parameters = Object.entries(model.parameters).map(([key, value]) => key + ' = ' + value)
    result.append(el('code', '', [model.family, ...parameters].join(' · ')))
    const hold = model.holdout
    result.append(
      el(
        'p',
        '',
        `Held out · ${hold.count} samples · RMSE ${percent(hold.rmse)} · peak ${percent(hold.maxAbs)}`,
      ),
    )
  }
  if (errors) {
    const unit = report.unit ? ' ' + report.unit : ''
    const number = (v) => Number(v.toFixed(4))
    const metrics = [
      `Same-time peak ${number(errors.peak)}${unit} at ${number(errors.peakMs)} ms`,
      `Curve ${percent(errors.normalizedPeak)}`,
      `Duration difference ${number(errors.durationMs)} ms`,
      `Endpoint difference ${number(errors.distance)}${unit}`,
    ]
    result.append(el('p', '', metrics.join(' · ')))
  }
  if (report.calibration) {
    const { clock, knots } = report.calibration
    result.append(
      el(
        'p',
        '',
        'Export calibrated for ' + (clock === 'pixel-ms' ? 'integer pixels and ms' : clock === 'display' ? 'display ticks' : 'whole milliseconds') +
          ' · ' + knots + ' knots. Scores above describe the original fit. The export uses all reference samples. Verify it with a fresh recording.',
      ),
    )
  }
  const files = el('div', 'mw-fit-row')
  function save(text, name, content, type) {
    files.append(button(text, 'down', () => download(name, content, type), 'border'))
  }
  if (html)
    save(
      verify ? 'Replay HTML' : 'Fit HTML',
      verify ? 'motion-verify.html' : 'motion-fit.html',
      html,
      'text/html;charset=utf-8',
    )
  if (playback) save('Playback JSON', 'SimHarborMotion.json', JSON.stringify(playback))
  for (const [ext, language] of [
    ['swift', 'Swift'],
    ['kt', 'Kotlin'],
    ['ts', 'TypeScript'],
  ]) {
    const file = 'SimHarborMotion.' + ext
    if (typeof sources?.[file] === 'string') save(language, file, sources[file], 'text/plain;charset=utf-8')
  }
  if (files.childElementCount) result.append(files)
  return result
}

function fittingPanel(devices, channel, local, run) {
  const available = devices.filter((d) => d.enabled)
  const platform = menu(Object.fromEntries(available.map((d) => [d.key, names[d.key]])), 'Fitting device')
  const fit = button('Fit reference', null, null, 'primary')
  const calibration = menu(
    { model: 'Fitted curve', display: 'Calibrate · display ticks', milliseconds: 'Calibrate · whole ms',
      'pixel-ms': 'Android · 160 dpi viscous scroll' },
    'Playback export',
  )
  const verify = button('Verify replay', null, null, 'border')
  const pin = el('span', 'mw-fit-pin')
  const current = el('p')
  const guidance = el('p')
  const limits = el('p')
  const output = el('div', 'mw-fit-output')
  output.setAttribute('role', 'status')
  const root = el(
    'details',
    'mw-fit',
    el('summary', '', 'Fit and verify motion', pin),
    el(
      'div',
      'mw-fit-body',
      el('div', 'mw-fit-row', platform, calibration, fit, verify),
      current,
      guidance,
      output,
      limits,
    ),
  )
  let pinned, replay
  function selected() {
    const d = available.find((d) => d.key === platform.value)
    if (!d?.trace || d.running) return null
    const { recordingId, node } = d.trace
    return { recordingId, node }
  }
  function update() {
    const target = selected()
    const pixels = platform.value === 'android' && ['x', 'y'].includes(channel.value)
    calibration.querySelector('[value="pixel-ms"]').disabled = !pixels
    if (!pixels && calibration.value === 'pixel-ms') calibration.value = 'model'
    const matches = pinned && pinned.platform === platform.value && pinned.channel === channel.value
    const same = matches && target?.recordingId === pinned.reference.recordingId
    fit.disabled = !target
    verify.disabled = !target || !matches || same
    current.textContent = target
      ? ['Selected', channels[channel.value], target.node, target.recordingId.slice(0, 7)].join(' · ')
      : 'Choose a finished recording and target in the device card above.'
    current.title = target?.recordingId || ''
    guidance.textContent = !pinned
      ? 'Fit a measured system animation, then select a separate replay recording on the same device.'
      : !matches
        ? 'Switch back to the pinned device and channel to verify, or fit a new reference.'
        : same
          ? 'Select another recording on this device to verify the replay. Fitting again replaces the reference.'
          : 'Verify the selected replay against the pinned reference, or fit it as a new reference.'
    const [distance, peak] = channel.value === 'opacity' ? [0.01, 0.02] : [1, 2]
    limits.textContent = `Independent limits · 20 ms duration · ${distance} endpoint · ${peak} same-time peak · 3% curve · 50 ms maximum gap`
    if (replay && (!matches || target?.recordingId !== replay.recordingId || target.node !== replay.node))
      replay = null
    output.replaceChildren()
    if (same && target.node === pinned.reference.node) output.append(pinned.result)
    if (replay) output.append(replay.result)
  }
  function analyze(check) {
    const target = selected()
    const args = {
      platform: platform.value,
      channel: channel.value,
      reference: check ? pinned.reference : target,
    }
    if (check) args.candidate = target
    else if (calibration.value !== 'model') args.calibrate = calibration.value
    replay = null
    if (!check) {
      pinned = null
      pin.textContent = pin.title = ''
    }
    run(
      check ? 'Verifying replay…' : 'Fitting reference…',
      async () => {
        const mode = check ? 'verify' : 'fit'
        const data = await local('motion.' + mode, args)
        const { report } = data
        const mismatch = (actual, expected) =>
          actual &&
          ((actual.platform && actual.platform !== args.platform) ||
            (actual.recordingId && actual.recordingId !== expected.recordingId) ||
            (actual.node && actual.node !== expected.node))
        if (
          !['passed', 'failed', 'inconclusive'].includes(report?.outcome) ||
          (report.channel && report.channel !== args.channel) ||
          (report.mode && report.mode !== mode) ||
          (!check && report.outcome === 'passed' && report.calibration?.clock !== args.calibrate) ||
          mismatch(report.reference, args.reference) ||
          (check && mismatch(report.candidate, target))
        )
          throw Error('Recording changed. Check the selected trace and try again.')
        const result = fitResult(data, check)
        if (check) replay = { ...target, result }
        else {
          pinned = { ...args, result }
          pin.textContent = [
            'Pinned',
            names[args.platform],
            channels[args.channel],
            target.node,
            target.recordingId.slice(0, 7),
          ].join(' · ')
          pin.title = target.recordingId
        }
      },
      update,
    )
  }
  platform.onchange = update
  fit.onclick = () => analyze(false)
  verify.onclick = () => analyze(true)
  return { root, update }
}

function reportView(report, player) {
  const section = el('div', 'mw-results')
  if (report.baseline) {
    const b = report.baseline
    const box = el(
      'div',
      'mw-baseline',
      el('strong', '', 'Design baseline · ' + scenes[b.scene] + ' · ' + b.durationMs + ' ms · ' + b.revision),
    )
    for (const [key, check] of Object.entries(b.checks)) {
      const errors = check.errors
      const detail = errors
        ? ' · duration Δ ' +
          errors.durationMs.toFixed(1) +
          ' ms · curve Δ ' +
          percent(errors.curve) +
          ' · travel Δ ' +
          errors.travel.toFixed(1) +
          ' · size Δ ' +
          errors.size.toFixed(1)
        : ''
      box.append(
        el(
          'small',
          check.outcome === 'failed' ? 'mw-problem' : '',
          names[key] +
            ' · ' +
            verdicts[check.outcome] +
            detail +
            (check.reasons.length ? ' · ' + check.reasons.join(', ') : ''),
        ),
      )
    }
    section.append(box)
  }
  for (const pair of report.pairs) {
    const label = pair.platforms.map((k) => names[k]).join(' / ')
    const panel = el(
      'div',
      'mw-pair',
      el(
        'div',
        'mw-head',
        el('strong', '', label),
        el('span', 'mw-badge ' + pair.outcome, verdicts[pair.outcome]),
      ),
    )
    if (pair.visual) {
      const v = pair.visual
      panel.append(
        el('small', '', 'Trace · ' + verdicts[pair.traceOutcome] + '   /   Screen · ' + verdicts[v.outcome]),
      )
      if (v.uncertain)
        panel.append(
          el(
            'small',
            'mw-sync-warning',
            v.uncertain + ' uncertain · check PTS gaps and video sync before retesting',
          ),
        )
      if (v.count)
        panel.append(
          el(
            'small',
            v.over ? 'mw-problem' : '',
            'Screen peak ' + percent(v.peak) + ' · ' + v.over + ' / ' + v.count + ' over',
          ),
        )
    }
    if (pair.durationDeltaMs == null) {
      const missing = pair.platforms.filter((k) => report.tracks[k].reason)
      panel.append(
        el('small', '', missing.map((k) => names[k] + ' · ' + report.tracks[k].reason).join(' / ')),
      )
    } else {
      const text = [
        pair.durationDeltaMs.toFixed(1) + ' ms apart',
        percent(pair.maxCurveDelta) + ' curve delta',
      ]
      if (report.limits.distance != null) text.push('Δ travel ' + pair.distanceDelta.toFixed(2))
      panel.append(el('small', '', text.join(' · ')))
      if (pair.reasons.length)
        panel.append(
          el('small', 'mw-problem', 'Mismatch in ' + pair.reasons.map((k) => reasons[k]).join(', ')),
        )
      if (pair.maxCurveDelta > 0)
        panel.append(
          button(
            'Peak at ' + percent(pair.atProgress),
            'target',
            () => {
              player.seek(pair.atProgress)
              player.root.scrollIntoView({ block: 'nearest' })
            },
            'mw-jump',
          ),
        )
    }
    section.append(panel)
  }
  return section
}

export function animationWatch(current, features, local) {
  const opener = $('motion-watch')
  const recordedScenes = new Map()
  opener.hidden = false
  opener.onclick = async () => {
    if (current.checking || current.busy || !current.info)
      return notify('Wait for the current device operation to finish.', true)
    current.motionOpen = true
    const root = el('div', 'mw')
    const dialog = modal('Animation Watch', root)
    let showResult, exporting
    const player = motionPlayer((analysis) => showResult?.(analysis))
    let closed = false,
      pending = false
    const timers = new Map()
    const controls = el('fieldset', 'mw-controls')
    const note = el('div', 'mw-message')
    note.setAttribute('role', 'status')
    const channel = menu(channels, 'Comparison channel')
    const limits = {}
    const options = el('details', 'mw-options', el('summary', '', 'Tolerances'))
    const fields = el('div', 'mw-fields')
    for (const [key, label, value] of [
      ['durationMs', 'Duration (ms)', '80'],
      ['curve', 'Curve (%)', '8'],
      ['distance', 'Travel (units)', ''],
      ['maxGapMs', 'Max gap (ms)', '100'],
    ]) {
      const input = field('Off', value, 'number')
      input.min = key === 'maxGapMs' ? '0.01' : '0'
      input.step = 'any'
      input.required = key !== 'distance'
      limits[key] = input
      fields.append(el('label', '', label, input))
    }
    options.append(fields)
    const results = el('div', 'mw-output')
    const badge = el('span', 'mw-badge')
    const save = button('Save report', 'down', null)
    save.title =
      'Save a self-contained report with curves and full-screen screenshots from the selected recordings.'
    const elapsed = button('Original time', 'clock', null)
    const compare = button('Compare', 'pulse', null, 'primary')
    const recordAll = button('Record all', 'video', null)
    const reload = button('Refresh', 'refresh', null)
    const actions = el('div', 'mw-actions', badge, elapsed, save, reload, recordAll, compare)
    const cards = el('div', 'mw-cards')
    const devices = []
    const active = () => devices.filter((d) => d.enabled && d.selected.checked)
    const traces = () =>
      Object.fromEntries(
        active()
          .filter((d) => d.trace)
          .map((d) => [d.key, d.trace]),
      )
    const baseline = menu(
      {
        auto: 'Baseline · Auto',
        off: 'Baseline · Off',
        ...Object.fromEntries(
          Object.entries(designScenes).map(([k, name]) => [k, 'Ref · ' + name]),
        ),
      },
      'Design baseline',
    )
    baseline.title =
      'Auto checks newly recorded, matching MotionLab Y presets. Choose a reference explicitly for saved traces.'
    const bar = el('div', 'mw-toolbar', channel, baseline, options, actions)
    const captureScreens = field('', '', 'checkbox')
    const linkScenes = field('', '', 'checkbox')
    linkScenes.checked = true
    const linkOption = el('label', '', linkScenes, 'Link scenes')
    captureScreens.disabled = !features.screenRecording
    const sampling = samplingArea()
    const screenOption = el(
      'div',
      'mw-screen-option',
      el('label', '', captureScreens, 'Record screens'),
      linkOption,
      sampling.toggle,
      el(
        'small',
        '',
        features.screenRecording
          ? 'Includes the entire device display, including notifications. No audio.'
          : 'Set up FFmpeg and ffprobe on the Mac for video.',
      ),
    )
    if (features.screenRecording === undefined) screenOption.replaceChildren(linkOption, sampling.toggle)
    const playbackHint = el(
      'p',
      'mw-hint mw-intro',
      'Before recording Fitted scroll, copy SimHarborMotion.json into the private app storage on each playback device.',
    )
    controls.append(screenOption, sampling.panel, playbackHint, cards, bar)
    const hint = el(
      'div',
      'mw-hint mw-intro',
      'Choose a preset to use the same animation on each device. Record all runs each scene in turn and compares the results. Choose Manual interaction for your own targets.',
    )
    root.append(
      controls,
      note,
      hint,
      player.root,
      results,
      el(
        'small',
        'mw-foot',
        'Red marks confirm violations. Amber marks indicate unreliable capture timing. The verdict combines trace and screen checks across all included pairs. Reports contain full-screen screenshots, even when an area is selected.',
      ),
    )
    dialog.addEventListener(
      'close',
      () => {
        closed = true
        current.motionOpen = false
        exporting?.abort()
        for (const timer of timers.values()) clearTimeout(timer)
        player.destroy()
        devices.forEach(releaseMovie)
        opener.disabled = pending
      },
      { once: true },
    )

    function render(report = null, original) {
      if (closed) return
      exporting?.abort()
      showResult = null
      save.onclick = null
      const chosen = active()
      for (const d of devices.filter((d) => d.enabled)) {
        d.root.classList.toggle('mw-muted', !d.selected.checked)
        d.history.disabled = !d.history.value || !!d.running
        d.save.disabled = !d.trace
        d.node.disabled = d.node.options.length < 2 || !!d.running
        d.node.hidden = !d.node.options.length
        d.target.disabled = !!d.running
        d.scene.disabled = !!d.running || !!d.manualOnly
        const label = d.running
          ? d.finished
            ? 'Collect'
            : 'Stop'
          : d.scene.value === 'manual'
            ? 'Start'
            : 'Record'
        d.capture.replaceChildren(icon(d.running ? 'stop' : 'video'), label)
        labeled(d.capture, label + ' ' + names[d.key])
        d.capture.classList.toggle('mw-live', !!d.running)
        const summary = d.trace ? d.trace.samples.length + ' samples' : d.writable ? 'Ready' : ''
        d.status.textContent = d.running
          ? d.finished
            ? 'Ready to collect'
            : d.recordVideo
              ? 'Recording screen + trace'
              : 'Recording'
          : d.writable
            ? summary
            : [summary, 'Read only'].filter(Boolean).join(' · ')
        d.status.classList.toggle('mw-live', !!d.running)
      }
      fitting.update()
      playbackHint.hidden = !devices.some((d) => d.writable && d.scene.value === 'fitted-scroll')
      recordAll.disabled =
        chosen.length < 2 || chosen.some((d) => !d.writable || d.running || d.scene.value === 'manual')
      recordAll.hidden = devices.filter((d) => d.writable).length < 2
      recordAll.replaceChildren(icon('video'), chosen.length === 3 ? 'Record all' : 'Record selected')
      hint.hidden = pending || chosen.some((d) => d.trace || d.running)
      recordAll.classList.toggle('primary', !hint.hidden && !recordAll.disabled)
      compare.disabled = chosen.length < 2 || chosen.some((d) => d.running || !d.trace)
      const movies = {}
      for (const d of chosen) {
        if (d.movie && d.trace?.recordingId === d.movie.recordingId) movies[d.key] = d.movie
      }
      // Keep every recording visible if a gap rules a trace out of the normalized comparison.
      const partialVideo = report && Object.keys(movies).some((k) => !report.tracks[k]?.points.length)
      const raw = original ?? partialVideo
      elapsed.hidden = !report || !Object.values(report.tracks).some((t) => t.points.length)
      save.hidden = badge.hidden = !report
      if (report) {
        elapsed.replaceChildren(
          icon('clock'),
          raw ? (partialVideo ? 'Align complete traces' : 'Align progress') : 'Original time',
        )
        elapsed.onclick = () => render(report, !raw)
        showResult = (analysis) => {
          exporting?.abort()
          if (['scanning', 'invalid'].includes(analysis.status)) {
            badge.textContent = analysis.status === 'scanning' ? 'Checking screens…' : 'Check limit'
            badge.className = 'mw-badge'
            save.disabled = true
            save.onclick = null
            results.replaceChildren()
            return
          }
          const result = judgeScreens(report, analysis)
          badge.textContent = verdicts[result.outcome]
          badge.className = 'mw-badge ' + result.outcome
          badge.title =
            'Trace · ' + verdicts[result.traceOutcome] + ' / Screen · ' + verdicts[result.visual.outcome]
          save.disabled = false
          save.onclick = async () => {
            const task = (exporting = new AbortController())
            save.disabled = true
            try {
              await saveReport(result, analysis, task.signal)
            } catch (error) {
              if (!task.signal.aborted) notify('Report export failed. ' + error.message, true)
            } finally {
              if (exporting === task && !task.signal.aborted) save.disabled = false
              task.abort()
            }
          }
          results.replaceChildren(
            reportView(result, {
              root: player.root,
              seek(at) {
                if (raw) render(report, false)
                player.seek(at)
              },
            }),
          )
        }
      } else {
        elapsed.onclick = null
        save.onclick = null
        results.replaceChildren()
      }
      // Wait until recording and loading are finished before starting extra decoders.
      player.set(
        traces(),
        channel.value,
        raw ? null : report,
        movies,
        !pending && !devices.some((d) => d.running),
      )
    }

    async function run(info, work, repaint = render) {
      if (pending || closed) return
      pending = controls.disabled = true
      note.classList.remove('mw-problem')
      note.textContent = info
      let result
      try {
        repaint()
        result = await work()
        note.textContent = ''
      } catch (error) {
        note.textContent = error.message
        note.classList.add('mw-problem')
      } finally {
        pending = controls.disabled = false
        if (closed) opener.disabled = false
        else repaint(result?.report)
      }
    }

    function releaseMovie(d) {
      if (d.movie) URL.revokeObjectURL(d.movie.url)
      d.movie = null
      if (d.download) d.download.hidden = true
    }
    async function loadMovie(d) {
      if (
        features.screenRecording === undefined ||
        closed ||
        !d.trace ||
        d.movie?.recordingId === d.trace.recordingId
      )
        return
      const recordingId = d.trace.recordingId
      const { movie } = await local('motion.video', { platform: d.key, recordingId })
      if (!movie || closed) return
      if (
        movie.recordingId !== recordingId ||
        movie.platform !== d.key ||
        !/^[0-9a-f]{32}$/.test(recordingId)
      )
        throw Error('Unexpected movie identity.')
      const { blob, sha256 } = await request('/local/motion/' + d.key + '/' + recordingId + '.mp4')
      if (closed) return
      if (blob?.type !== 'video/mp4' || blob.size !== movie.bytes || sha256 !== movie.sha256)
        throw Error('Video changed. Refresh the recording.')
      d.movie = { ...movie, url: URL.createObjectURL(blob) }
      d.download.hidden = false
      d.download.textContent = movie.ptsMs.length + ' frames · MP4'
    }

    async function loadTrace(d) {
      d.trace = null
      if (!d.node.value || !d.history.value) return
      const trace = await local('motion.trace', {
        platform: d.key,
        recordingId: d.history.value,
        node: d.node.value,
      })
      if (trace.platform !== d.key || trace.node !== d.node.value || trace.recordingId !== d.history.value)
        throw Error('The selected recording changed. Refresh and select it again.')
      d.trace = trace
      if (d.movie?.recordingId !== trace.recordingId) releaseMovie(d)
      try {
        await loadMovie(d)
      } catch (error) {
        d.note.textContent = 'Trace only. ' + error.message
      }
    }
    async function loadNodes(d, report) {
      const old = d.node.value
      d.node.replaceChildren()
      d.trace = null
      if (d.movie?.recordingId !== d.history.value) releaseMovie(d)
      if (!d.history.value) return
      const data = report || (await watch(local, d.key, 'report', { recordingId: d.history.value }))
      if (data.recordingId !== d.history.value) throw Error('Recording changed. Refresh and try again.')
      const nodes = data.nodes || []
      for (const n of nodes) {
        const id = n.id || n.target
        const selector =
          id && nodes.filter((other) => (other.id || other.target) === id).length === 1 ? id : n.ref
        d.node.add(new Option((id || n.class || 'Node') + (selector === n.ref ? ' ' + n.ref : ''), selector))
      }
      if (!nodes.length) throw Error('No targets found. Check the registered IDs and record again.')
      if (Array.from(d.node.options).some((o) => o.value === old)) d.node.value = old
      await loadTrace(d)
    }
    async function history(d, report) {
      const previous = report?.recordingId || d.history.value
      releaseMovie(d)
      d.history.replaceChildren()
      d.node.replaceChildren()
      d.trace = null
      const list = await watch(local, d.key, 'list')
      for (const [i, r] of list.recordings.entries()) {
        const tag = scenes[recordedScenes.get(r.recordingId)] || r.targets?.join(', ') || 'Window'
        const option = new Option(
          (i ? '' : 'Latest · ') + tag + ' · ' + r.recordingId.slice(0, 7),
          r.recordingId,
        )
        option.title = r.recordingId + ' · ' + duration(r.durationMs)
        d.history.add(option)
      }
      if (!d.history.options.length) d.history.add(new Option('No recordings yet', ''))
      if (previous && list.recordings.some((r) => r.recordingId === previous)) d.history.value = previous
      if (report && previous !== d.history.value)
        throw Error('Recording not retained. Refresh to check the session.')
      await loadNodes(d, report)
    }

    function schedule(d, timeout) {
      clearTimeout(timers.get(d))
      if (closed || !d.running || d.finished) return
      timers.set(
        d,
        setTimeout(async () => {
          if (closed) return
          if (pending) return schedule(d, 500)
          await run('Checking recording…', async () => {
            const id = d.running
            await recover(d)
            if (!d.running) {
              d.history.add(new Option('Captured', id), 0)
              d.history.value = id
              await history(d)
            }
          })
        }, timeout),
      )
    }
    async function recover(d) {
      if (!d.writable) return
      let status
      try {
        status = await watch(local, d.key, 'status')
      } catch (error) {
        if (error.code !== 'WATCH_NOT_FOUND') throw error
      }
      d.finished = status?.state === 'finished' && status.retained === false
      d.running = d.finished || ['recording', 'pending'].includes(status?.state) ? status.recordingId : null
      if (d.running) {
        if (features.screenRecording !== undefined) {
          const pendingVideo = await local('motion.capture.status', { platform: d.key })
          d.recordVideo = pendingVideo.recordingId === d.running
        }
        d.note.textContent = d.finished
          ? 'Capture ended. Collect the recording.'
          : 'Stop to save this capture.'
        schedule(d, 2500)
      } else if (status?.state === 'interrupted') d.note.textContent = 'The app restarted. Record again.'
    }
    async function refresh() {
      await Promise.all(
        devices
          .filter((d) => d.enabled)
          .map(async (d) => {
            d.note.textContent = ''
            try {
              await history(d)
            } catch (error) {
              d.note.textContent = error.message
            }
            try {
              await recover(d)
            } catch (error) {
              d.note.textContent = error.message
            }
          }),
      )
    }

    async function finish(d) {
      const recordingId = d.running
      clearTimeout(timers.get(d))
      const report = d.recordVideo
        ? await local('motion.capture.stop', {
            platform: d.key,
            recordingId,
            requestId: crypto.randomUUID().replaceAll('-', ''),
          })
        : await watch(local, d.key, 'stop', { recordingId })
      if (report.recordingId !== recordingId)
        throw Error('Unexpected stop receipt. Refresh to check the session.')
      d.running = null
      d.finished = false
      d.note.textContent = ''
      if (!closed) {
        const summary = report.nodes ? report : await watch(local, d.key, 'report', { recordingId })
        await history(d, summary)
      }
    }

    async function capture(d, samplingOptions) {
      const key = d.key
      d.note.textContent = ''
      d.selected.checked = true
      if (d.running) return finish(d)
      const scene = d.scene.value
      const manual = scene === 'manual'
      const targets = manual
        ? d.target.value
            .split(',')
            .map((s) => s.trim())
            .filter(Boolean)
        : scene.startsWith('pair')
          ? ['lab-pair-a', 'lab-pair-b']
          : [scene.endsWith('-scroll') && key !== 'ios' ? 'lab-scroll' : 'lab-sheet']
      if (!targets.length || targets.length > 8 || new Set(targets).size !== targets.length)
        throw Error('Enter 1 to 8 different target IDs.')
      const perform = (name, args = {}) =>
        call(
          key === 'ios' ? 'runtime.perform' : 'android.touchrig.runtime.perform',
          { name, args },
          crypto.randomUUID(),
        )
      const prepare = !manual && key === 'ios'
      if (prepare) await perform('prepareMotion', { scene })
      try {
        if (closed) return
        d.recordVideo = captureScreens.checked && features.screenRecording
        const start = d.recordVideo
          ? await local('motion.capture.start', {
              platform: key,
              targets,
              ...samplingOptions,
              requestId: crypto.randomUUID().replaceAll('-', ''),
            })
          : await watch(local, key, 'start', { targets, durationMs: 15000, ...samplingOptions })
        d.running = start.recordingId
        releaseMovie(d)
        if (!manual) {
          recordedScenes.set(d.running, scene)
          if (recordedScenes.size > 60) recordedScenes.delete(recordedScenes.keys().next().value)
        }
        d.finished = false
        d.trace = null
        render()
        if (manual) {
          d.note.textContent = 'Trigger the interaction on the device, then stop within 15 s.'
          schedule(d, 15200)
          return
        }
        // A new sequence owns only the capture it started. Stop even after a failed scene trigger.
        try {
          // Let the native scroll viewport lay out and record a stationary baseline.
          if (scene.endsWith('-scroll')) await wait(160)
          if (!closed) {
            if (key === 'harmony') await watch(local, key, 'animate', { scene, recordingId: d.running })
            else await perform('animate', { scene })
            // The fitted table can span up to five seconds. Keep a stationary tail.
            await wait(['fitted-scroll', 'linear-scroll', 'paired-scroll'].includes(scene) ? 5500 :
              scene === 'system-scroll' ? 1300 : (features.motionDurationMs ?? 800) + 500)
          }
        } finally {
          await finish(d)
        }
      } finally {
        if (prepare && !d.running) await perform('resetMotion')
      }
    }

    async function sequence(chosen) {
      // Serial capture keeps other emulators and the screen preview from distorting sample times.
      // Validate before preparing any device. A stop must always remain available.
      const samplingOptions = chosen.some((d) => !d.running) ? sampling.options() : {}
      const failed = []
      for (const d of chosen) {
        if (closed) return
        const label = names[d.key]
        note.textContent = (d.running ? 'Saving ' : 'Recording ') + label + '…'
        try {
          await capture(d, samplingOptions)
        } catch (error) {
          failed.push(label)
          try {
            await recover(d)
          } catch {
            /* Keep the original failure visible. */
          }
          d.note.textContent = error.message
          d.selected.checked = false
        }
      }
      if (failed.length)
        throw Error(failed.join(' / ') + ' could not complete. Check the recording status before retrying.')
      if (chosen.length > 1 && !closed) return compareSelected()
    }

    async function compareSelected() {
      const args = { channel: channel.value }
      for (const [key, input] of Object.entries(limits)) {
        if (
          input.validity.badInput ||
          (input.value === ''
            ? input.required
            : !Number.isFinite(input.valueAsNumber) || input.valueAsNumber < Number(input.min))
        ) {
          options.open = true
          throw Error('Check the comparison tolerances. The maximum gap must be positive.')
        }
        if (input.value !== '') args[key] = Number(input.value) / (key === 'curve' ? 100 : 1)
      }
      for (const d of active()) {
        if (!d.trace || d.running) throw Error('Choose one finished recording per device.')
        args[d.key] = { recordingId: d.trace.recordingId, node: d.trace.node }
      }
      const presets = active().map((d) => recordedScenes.get(d.trace.recordingId))
      const selected =
        baseline.value === 'auto'
          ? Object.hasOwn(designScenes, presets[0]) && presets.every((k) => k === presets[0])
            ? presets[0]
            : null
          : baseline.value
      if (channel.value === 'y' && selected && selected !== 'off') args.baseline = selected
      const report = await local('motion.compare', args)
      return { report }
    }

    const caps = current.info.capabilities
    const ios = !!caps['touchrig.watch']
    const android = !!caps['android.touchrig.watch.list']
    devices.push(
      card(
        'ios',
        ios,
        ios &&
          current.info.sandbox.state === 'Booted' &&
          !!current.info.sandbox.installed?.pid &&
          current.info.debug?.state !== 'stopped',
      ),
      card(
        'android',
        android,
        !!caps['android.touchrig.watch.start'] && !!caps['android.touchrig.watch.stop'],
      ),
      card('harmony', features.harmony === true, features.harmony === true),
    )
    const fitting = fittingPanel(devices, channel, local, run)
    controls.append(fitting.root)
    for (const d of devices) {
      cards.append(d.root)
      if (!d.enabled) continue
      if (
        (d.key === 'ios' && !caps['runtime.perform']) ||
        (d.key === 'android' && !caps['android.touchrig.runtime.perform'])
      ) {
        d.scene.value = 'manual'
        d.target.hidden = !d.writable
        d.manualOnly = true
      }
      const update = () => {
        note.textContent = ''
        render()
      }
      d.selected.onchange = update
      d.scene.onchange = () => {
        d.target.hidden = d.scene.value !== 'manual'
        if (linkScenes.checked && d.target.hidden) linkPreset(d.scene.value)
        d.capture.title = d.target.hidden
          ? 'Start, run the example scene and stop automatically'
          : 'Record the next interaction'
        update()
      }
      d.history.onchange = () =>
        run('Loading recording…', async () => {
          d.note.textContent = ''
          d.selected.checked = true
          await loadNodes(d)
        })
      d.node.onchange = () =>
        run('Loading target…', async () => {
          d.selected.checked = true
          await loadTrace(d)
        })
      d.capture.onclick = () => run('', () => sequence([d]))
      d.download = button(
        '',
        null,
        () => {
          if (!d.movie) return
          const a = el('a')
          a.download = d.key + '-' + d.movie.recordingId.slice(0, 7) + '.mp4'
          a.href = d.movie.url
          a.click()
        },
        'mw-mp4',
      )
      d.download.hidden = true
      labeled(d.download, 'Download ' + names[d.key] + ' video')
      d.root.append(d.download)
      d.save.onclick = () => {
        if (d.trace)
          download(d.key + '-' + d.trace.recordingId.slice(0, 7) + '.json', JSON.stringify(d.trace))
      }
    }
    function linkPreset(scene) {
      for (const d of devices) {
        if (!d.writable || d.manualOnly || d.running || d.scene.value === 'manual') continue
        d.scene.value = scene
      }
    }
    linkOption.hidden = devices.filter((d) => d.writable && !d.manualOnly).length < 2
    linkScenes.onchange = () => {
      const source = active().find((d) => d.writable && !d.manualOnly && d.scene.value !== 'manual')
      if (linkScenes.checked && source) linkPreset(source.scene.value)
      render()
    }
    baseline.onchange = () => render()
    channel.onchange = () => {
      baseline.disabled = channel.value !== 'y'
      render()
    }
    fields.oninput = () => render()
    compare.onclick = () => run('Comparing selected traces…', compareSelected)
    reload.onclick = () => run('Checking recordings…', refresh)
    recordAll.onclick = () => run('', () => sequence(active()))
    await run('Checking recordings…', refresh)
  }
}
