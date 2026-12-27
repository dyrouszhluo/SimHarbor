import { $, active, button, duration, el, field, icon, modal, notify, request, row, select } from './ui.js'
import { animationWatch } from './motion.js'

const local = (op, args = {}) =>
  request('/local/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ op, args }),
  })
const names = { build: 'Build', run: 'Build & Run', launch: 'Relaunch', verify: 'Verify', test: 'Run tests' }
const iosOps = { build: 'build', run: 'run', launch: 'app.launch', verify: 'agent.verify', test: 'test' }
function download(url, filename) {
  const link = el('a')
  link.href = url
  link.download = filename
  link.click()
}
function asset(title, blob, movie, filename) {
  const media = el(movie ? 'video' : 'img'),
    url = URL.createObjectURL(blob)
  if (movie) {
    media.controls = true
    media.playsInline = true
    media.preload = 'metadata'
  }
  media.src = url
  media.alt = title
  const info = el('small', '', (blob.size / 1048576).toFixed(2) + ' MiB')
  const actions = el(
    'div',
    'dialog-actions',
    info,
    el('span', 'stretch'),
    button(movie ? 'Save MP4' : 'Save PNG', 'down', () => download(url, filename), 'primary'),
  )
  const dialog = modal(title, media, actions)
  dialog.addEventListener(
    'close',
    () => {
      media.removeAttribute('src')
      URL.revokeObjectURL(url)
    },
    { once: true },
  )
  return { info, actions }
}
function offerTransfer(platform, sha256, actions, inspect) {
  const toAndroid = platform === 'ios'
  const target = toAndroid ? 'Android' : 'iOS'
  const library = toAndroid ? 'Movies' : 'Photos'
  const message = el('div')
  message.setAttribute('role', 'status')
  const panel = el('div', 'movie-transfer', message)
  panel.hidden = true
  actions.after(panel)
  actions.classList.add('movie-actions')

  const copy = button(
    'Copy to ' + target,
    'copy',
    () => {
      copy.disabled = inspect.disabled = true
      message.className = ''
      message.textContent = `Copy this MP4 to ${library} on ${target}? Your current edit won’t change.`
      panel.append(choices)
      panel.hidden = false
      cancel.focus()
    },
    'border movie-copy',
  )
  const cancel = button('Cancel', null, () => {
    panel.hidden = true
    copy.disabled = inspect.disabled = false
    copy.focus()
  })
  const send = button(
    'Copy to ' + library,
    'copy',
    async () => {
      if (!choices.isConnected) return
      choices.remove()
      message.textContent = `Copying to ${library} on ${target}…`
      try {
        const result = await local('movie.transfer', { platform, sha256 })
        const outcome = result.replayed ? 'Already copied' : 'Copied'
        const item = result.destination === 'android' && result.name ? result.name : 'the video'
        message.textContent = `${outcome} to ${target}. Your edit is unchanged. Tap Import on ${target} and select ${item} in ${library}.`
        message.className = 'good-text'
      } catch (error) {
        message.textContent =
          error.code === 'DOCUMENT_CHANGED'
            ? 'The export changed. Reopen the latest MP4 before copying.'
            : 'Couldn’t confirm the copy. ' + error.message
        message.className = 'bad-text'
      } finally {
        copy.disabled = inspect.disabled = false
        if (panel.isConnected) panel.scrollIntoView({ block: 'nearest' })
        else notify(message.textContent, message.className === 'bad-text')
      }
    },
    'primary',
  )
  const choices = row(cancel, send)
  actions.insertBefore(copy, actions.lastElementChild)
  return copy
}

async function playback(platform, features, expected) {
  const title = platform === 'ios' ? 'iOS' : 'Android'
  const { blob, sha256 } = await request('/local/' + platform + '.mp4')
  if (expected && sha256 !== expected)
    throw Error(
      'The export changed after acceptance. Run checks again or open the latest export from the device toolbar.',
    )
  const { info, actions } = asset(title + ' export', blob, true, platform + '-' + features.movie)
  const inspect = button('Check tracks', 'test', async () => {
    inspect.disabled = true
    if (copy) copy.disabled = true
    try {
      const report = await local('movie.inspect', { platform, sha256 }),
        m = report.media
      info.textContent =
        m.width +
        ' × ' +
        m.height +
        ' · ' +
        m.duration.toFixed(3) +
        's · ' +
        m.video +
        ' · ' +
        (m.audio || 'silent')
      info.className = report.passed ? 'good-text' : 'bad-text'
      if (!report.passed)
        notify(
          'Check failed: ' +
            Object.keys(report.checks)
              .filter((k) => !report.checks[k])
              .join(', '),
          true,
        )
      inspect.remove()
    } finally {
      inspect.disabled = false
      if (copy) copy.disabled = false
    }
  })
  const copy = features.transfer === true && offerTransfer(platform, sha256, actions, inspect)
  if (features.inspectMovie) actions.insertBefore(inspect, actions.lastElementChild)
}

function planner(current, perform, android, features) {
  const platform = select(
    features.android ? ['iOS', 'Android'] : ['iOS'],
    document.body.dataset.scene === 'android' ? 'Android' : 'iOS',
  )
  const instruction = field('Build and run the app')
  instruction.maxLength = 600
  const prompt = el(
    'form',
    'form cli-form',
    el(
      'p',
      '',
      'Only your instruction and the list of supported actions are sent via codex exec. The CLI receives no project source, screenshots or build logs.',
    ),
    el('label', '', 'Device', platform),
    el('label', '', 'Build, run, relaunch, test or verify', instruction),
  )
  const status = el('p', 'cli-status', features.model)
  const submit = el('button', 'primary', icon('spark'), 'Preview command')
  submit.type = 'submit'
  prompt.append(row(status, submit))
  const dialog = modal('Astra CLI', prompt)
  instruction.focus()
  prompt.onsubmit = async (event) => {
    event.preventDefault()
    if (!instruction.value.trim() || submit.disabled) return
    instruction.disabled = platform.disabled = submit.disabled = true
    status.textContent = 'Waiting for Astra…'
    try {
      const plan = await local('codex.plan', {
        platform: platform.value.toLowerCase(),
        text: instruction.value,
      })
      if (!dialog.open || !prompt.isConnected) return
      const isIOS = plan.platform === 'ios',
        op = iosOps[plan.op]
      if (!names[plan.op] || (isIOS && !(op in current.info.capabilities)))
        throw Error('This operation is unavailable on the connected device.')
      const action = button(
        names[plan.op],
        'play',
        async () => {
          dialog.close()
          if (isIOS) {
            const result = await perform(op, {}, names[plan.op])
            if (result) {
              const verdict = plan.op === 'verify' ? result.phase : 'completed'
              notify(
                platform.value + ' · ' + names[plan.op] + ' · ' + verdict,
                plan.op === 'verify' && verdict !== 'verified',
              )
            }
          } else await android(plan.op)
        },
        'primary',
      )
      const label = platform.value + ' · ' + names[plan.op]
      prompt.replaceChildren(
        el('strong', 'cli-command', label),
        el('code', 'cli-op', isIOS ? op : 'android.' + plan.op),
        el('p', '', plan.model + ' · ' + duration(plan.durationMs) + ' · No action taken yet.'),
        el(
          'div',
          'dialog-actions',
          button('Cancel', null, () => dialog.close()),
          action,
        ),
      )
      action.focus()
    } catch (error) {
      status.textContent = error.message
      instruction.disabled = platform.disabled = submit.disabled = false
    }
  }
}

function acceptance(features, current) {
  const title = features.android ? 'Check both apps' : 'Check iOS edits'
  const trigger = $('suite')
  trigger.hidden = false
  const platforms = features.android ? ['ios', 'android'] : ['ios']
  const update = (report) => {
    const state = report.phase
    current.checking = state === 'running'
    document.querySelector('main').inert = current.checking
    $('astra').disabled = current.checking
    trigger.querySelector('span').textContent =
      state === 'running'
        ? 'Checking…'
        : state === 'verified'
          ? 'Verified'
          : state === 'failed' || state === 'blocked'
            ? 'Check results'
            : 'Acceptance'
    trigger.classList.toggle('good-text', state === 'verified')
    trigger.classList.toggle('bad-text', ['failed', 'blocked'].includes(state))
  }
  let watching = false
  const watch = async () => {
    if (watching) return
    watching = true
    try {
      const report = await local('acceptance.status')
      update(report)
      if (report.phase === 'running') setTimeout(watch, 1500)
    } catch (e) {
      notify(e.message, true)
    } finally {
      watching = false
    }
  }
  trigger.onclick = async () => {
    const box = el('div', 'suite-results'),
      message = el(
        'p',
        '',
        'This relaunches the sample, resets the timeline and replaces its test export. It checks the controls, then decodes the new MP4 against the original footage.',
      )
    const footer = el('div', 'dialog-actions'),
      label = el('small', '', platforms.length + ' device' + (features.android ? 's' : ''))
    const dialog = modal(title, el('div', 'form', message, box, footer))
    let pending = false,
      refreshTimer
    const draw = (report) => {
      if (!box.isConnected) return
      update(report)
      const state = report.phase
      pending = state === 'running'
      if (state !== 'idle')
        message.textContent = pending
          ? 'Checking the editor and the exported movie…'
          : state === 'verified'
            ? 'The edit and the new MP4 passed on every connected device.'
            : 'Review the failed checks. The result requires both the editor and the new MP4 to pass.'
      label.textContent = report.durationMs
        ? duration(report.durationMs) + ' elapsed'
        : pending
          ? 'Running'
          : label.textContent
      box.replaceChildren()
      for (const platform of platforms) {
        const item = report.platforms[platform]
        if (!item) continue
        const display = platform === 'ios' ? 'iOS' : 'Android'
        const header = row(
          el('strong', '', display),
          el('span', 'stretch'),
          el('span', 'badge ' + item.phase, item.phase),
        )
        const card = el('div', 'suite-card', header)
        if (item.media) {
          const m = item.media,
            checks = Object.entries(item.checks),
            fails = checks.filter(([, value]) => !value).map(([key]) => key)
          card.append(
            el(
              'p',
              '',
              item.assertions +
                ' UI & runtime checks · ' +
                (checks.length - fails.length) +
                ' / ' +
                checks.length +
                ' media checks',
            ),
            el(
              'code',
              '',
              m.width +
                ' × ' +
                m.height +
                ' · ' +
                m.duration.toFixed(3) +
                ' s · ' +
                m.video +
                ' + ' +
                (m.audio || 'silent'),
            ),
          )
          if (fails.length) card.append(el('p', 'bad-text', fails.join(', ')))
          card.append(
            button(
              'View ' + display + ' export',
              'video',
              () => playback(platform, features, item.sha256),
              'action',
            ),
          )
        } else
          card.append(
            el('p', item.error ? 'bad-text' : '', item.stage + (item.error ? ' · ' + item.error : '')),
          )
        box.append(card)
      }
      const run = button(
        state === 'idle' ? 'Run checks' : pending ? 'Checking…' : 'Run again',
        'play',
        async () => {
          if (pending) return
          run.disabled = true
          pending = true
          update({ phase: 'running' })
          refreshTimer = setTimeout(poll, 500)
          try {
            const latest = await local('acceptance.run')
            clearTimeout(refreshTimer)
            update(latest)
            draw(latest)
          } catch (e) {
            notify(e.message, true)
            await poll()
          }
        },
        'primary',
      )
      run.disabled = pending
      footer.replaceChildren(label, el('span', 'stretch'), run)
    }
    const poll = async () => {
      clearTimeout(refreshTimer)
      if (!box.isConnected) {
        watch()
        return
      }
      try {
        const report = await local('acceptance.status')
        draw(report)
        if (report.phase === 'running') refreshTimer = setTimeout(poll, 1500)
      } catch (e) {
        notify(e.message, true)
      }
    }
    dialog.addEventListener(
      'close',
      () => {
        clearTimeout(refreshTimer)
        if (pending) watch()
      },
      { once: true },
    )
    await poll()
  }
  watch()
}

export async function studio(current, perform, layout) {
  const features = await request('/local/features')
  current.lab = features.lab === true
  if (features.motion) animationWatch(current, features, local)
  if (features.acceptance) acceptance(features, current)
  if (features.movie) {
    $('ios-movie').hidden = false
    $('ios-movie').onclick = () => playback('ios', features).catch((e) => notify(e.message, true))
  }
  if (features.model) {
    $('astra').hidden = false
    $('astra').onclick = () => planner(current, perform, android, features)
  }
  if (!features.android) return
  const view = $('android-viewport'),
    screen = $('android-screen'),
    phone = $('android-phone')
  const activity = $('android-result'),
    live = $('android-live')
  const narrow = matchMedia('(max-width: 1023px)')
  let busy = false,
    paused = false,
    frameURL,
    start,
    lastImage = 0
  const androidControls = [...document.querySelectorAll('[data-android]')]
  $('platforms').hidden = false
  $('android-side').hidden = false
  $('companion').hidden = false
  const scene = (value) => {
    if (value === 'pair' && narrow.matches) value = 'ios'
    document.body.dataset.scene = value
    $('ios-title').hidden = value !== 'pair'
    active('platforms', 'scene', value)
    if (innerWidth <= 810) layout('screen')
  }
  $('platforms')
    .querySelectorAll('[data-scene]')
    .forEach((b) => (b.onclick = () => scene(b.dataset.scene)))
  narrow.addEventListener('change', () => scene(document.body.dataset.scene))
  scene(narrow.matches ? 'ios' : 'pair')
  if (features.movie) {
    for (const id of ['android-movie', 'android-playback']) {
      $(id).hidden = false
      $(id).onclick = () => playback('android', features).catch((e) => notify(e.message, true))
    }
  }
  function result(label, state = '', ms) {
    const mark = icon(state === 'good' ? 'check' : state === 'bad' ? 'alert' : 'clock')
    mark.classList.add(state ? state + '-text' : 'pending')
    activity.replaceChildren(mark, el('strong', '', label))
    if (ms != null) activity.append(el('time', '', duration(ms)))
  }
  async function status() {
    try {
      const data = await local('android.status')
      $('android-device').textContent = data.serial
      $('android-size').textContent = data.width
        ? data.width + ' × ' + data.height + ' · ' + data.state
        : data.state
      $('android-package').textContent = data.package
      $('android-package').title = data.package
      const badge = $('android-side').querySelector('.app-icon'),
        cutleaf = data.package === 'dev.simharbor.cutleaf'
      badge.classList.toggle('cutleaf', cutleaf)
      badge.replaceChildren(icon(cutleaf ? 'leaf' : 'layers'))
      const app = data.package.split('.').pop()
      $('android-name').textContent = app[0].toUpperCase() + app.slice(1)
      $('android-power').className = 'dot ' + (data.state === 'booted' ? 'good' : '')
    } catch (e) {
      if (e.code !== 'BUSY') result(e.message, 'bad')
    } finally {
      setTimeout(scheduleStatus, $('android-package').textContent ? 20000 : 1800)
    }
  }
  function scheduleStatus() {
    if (!busy && !current.checking && !document.hidden && view.offsetWidth) status()
    else setTimeout(scheduleStatus, 3000)
  }
  async function android(op, args = {}) {
    if (busy || current.checking) return
    busy = true
    const began = Date.now()
    androidControls.forEach((b) => (b.disabled = true))
    const label =
      names[op] || { back: 'Back', logs: 'Logcat', tree: 'Elements', tap: 'Tap', swipe: 'Swipe' }[op]
    result(label + '…')
    try {
      const data = await local('android.' + op, args)
      let report = label
      if (data.phase) report = data.assertions + ' checks · ' + data.phase
      if (data.summary) report = data.summary.tests - data.summary.skipped + ' tests passed'
      if (data.launched) report = 'App launched'
      if (op === 'tree' || op === 'logs') {
        const rows =
          op === 'logs'
            ? data.lines
            : data.nodes.map((n) => [n.id, n.label, n.value].filter(Boolean).join('  ·  ')).filter(Boolean)
        modal('Android ' + label, el('pre', 'android-dump', rows.join('\n') || 'No entries yet'))
      }
      result(report, 'good', Date.now() - began)
    } catch (error) {
      result(error.code || 'Unavailable', 'bad')
      notify(error.message, true)
    } finally {
      busy = false
      androidControls.forEach((b) => (b.disabled = false))
    }
  }
  androidControls.forEach((b) => (b.onclick = () => android(b.dataset.android)))
  $('android-shot').onclick = async () => {
    try {
      asset('Android screenshot', await request('/local/android.png'), false, 'android.png')
    } catch (e) {
      notify(e.message, true)
    }
  }
  function resize() {
    if (!screen.naturalWidth) return
    const ratio = screen.naturalWidth / screen.naturalHeight
    const width = Math.max(
      1,
      Math.min(view.clientWidth - 34, (view.clientHeight - 38) * ratio, screen.naturalWidth),
    )
    phone.style.width = width + 'px'
    phone.style.height = width / ratio + 'px'
  }
  new ResizeObserver(resize).observe(view)
  screen.onload = resize
  function state(label, online) {
    live.replaceChildren(el('b', 'dot ' + (online ? 'good' : '')), el('span', '', label))
    live.title = paused ? 'Resume Android preview' : 'Pause Android preview'
  }
  live.onclick = () => {
    paused = !paused
    state(paused ? 'Paused' : 'Connecting', false)
  }
  $('android-expand').onclick = () => $('expand').click()
  async function frame() {
    try {
      if (document.hidden || paused || !view.offsetWidth || busy || current.motionOpen) return
      if (current.checking) {
        state('Checking…', false)
        return
      }
      const blob = await request('/local/android.png')
      if (paused) return
      const old = frameURL
      frameURL = URL.createObjectURL(blob)
      screen.src = frameURL
      if (old) URL.revokeObjectURL(old)
      phone.hidden = false
      $('android-loading').hidden = true
      lastImage = Date.now()
      state('Live', true)
    } catch (error) {
      if (error.code !== 'BUSY' && Date.now() - lastImage > 4000) {
        state('Offline', false)
        phone.hidden = true
        $('android-loading').hidden = false
        $('android-loading').querySelector('p').textContent = error.message
      }
    } finally {
      setTimeout(frame, document.hidden || paused ? 1200 : 680)
    }
  }
  function coords(e) {
    const bounds = screen.getBoundingClientRect()
    const scale = (point, total, dimension) =>
      Math.max(0, Math.min(dimension - 1, Math.floor((point * dimension) / total)))
    return {
      x: scale(e.clientX - bounds.left, bounds.width, screen.naturalWidth),
      y: scale(e.clientY - bounds.top, bounds.height, screen.naturalHeight),
    }
  }
  screen.onpointerdown = (e) => {
    if (e.button !== 0 || paused || busy) return
    screen.setPointerCapture(e.pointerId)
    start = { ...coords(e), at: Date.now() }
  }
  screen.onpointercancel = () => (start = null)
  screen.onpointerup = (e) => {
    if (!start || !screen.hasPointerCapture(e.pointerId)) return
    const { x, y, at } = start,
      end = coords(e)
    start = null
    if (Math.hypot(end.x - x, end.y - y) < screen.naturalWidth * 0.018) android('tap', { x, y })
    else
      android('swipe', {
        x1: x,
        y1: y,
        x2: end.x,
        y2: end.y,
        duration: Math.max(150, Math.min(3000, Date.now() - at)),
      })
  }
  await status()
  frame()
}
