import {
  $,
  el,
  icon,
  field,
  select,
  button,
  active,
  notify,
  modal,
  promptFor,
  call,
  image,
  showImage,
  copy,
  duration,
} from './ui.js'
import { annotate } from './review.js'
import { panels } from './panels.js'
import { studio } from './studio.js'

const screen = $('screen')
const current = {
  info: null,
  paused: false,
  busy: false,
  checking: false,
  tab: 'inspect',
  mode: 'elements',
  log: 'events',
}
const tools = panels(current, perform, refresh)
let frameURL,
  receivedAt = 0,
  pointer,
  refreshId = 0,
  workerOnline = false
const titles = { xcode: 'Xcode', bazel: 'Bazel', device: 'Device only', app: 'Prebuilt' }
const available = (op) => current.info?.capabilities[op] != null

function setWorker(text, status = '') {
  workerOnline = status === 'good'
  $('worker').replaceChildren(el('b', 'dot ' + status), text)
}
function stageState(online, text) {
  $('live').replaceChildren(el('b', 'dot ' + (online ? 'good' : '')), el('span', '', text))
  $('live').title = current.paused ? 'Resume preview' : 'Pause preview'
}
function configure(info) {
  current.info = info
  tools.configureRig(info)
  const s = info.sandbox,
    app = s.installed,
    project = info.project
  const ref = info.workspaceRef
  $('box').textContent = ref ? ref.name + ' · ' + ref.revision.slice(0, 8) : s.name
  $('box').title = ref ? s.name + ' · Source revision ' + ref.revision : s.name
  if (info.recording?.state === 'recording') captureStatus(info.recording)
  document.title = s.name + ' · SimHarbor'
  setWorker('Local Mac', 'good')
  $('app').textContent = app?.name || project?.scheme || project?.target || 'No app installed'
  $('bundle').textContent = app?.bundleId || project?.path || 'Waiting for a build'
  $('bundle').title = $('bundle').textContent
  const beacon = app?.bundleId === 'dev.simharbor.Beacon'
  $('app-icon').classList.toggle('beacon', beacon)
  const cutleaf = app?.bundleId === 'dev.simharbor.cutleaf'
  $('app-icon').classList.toggle('cutleaf', cutleaf)
  $('app-icon').replaceChildren(icon(cutleaf ? 'leaf' : beacon ? 'waves' : 'layers'))
  const recipe = [icon('build'), titles[s.builder]]
  if (project) recipe.push(el('span', 'separator'), project.configuration || 'Debug')
  $('recipe').replaceChildren(...recipe)
  if (info.appearance) active('appearance', 'style', info.appearance)
  $('device').textContent = s.device
  $('ios').textContent = 'iOS ' + s.runtime
  $('power').className = 'dot ' + (s.state === 'Booted' ? 'good' : '')
  $('power').title = s.state
  $('run-label').textContent =
    s.state !== 'Booted' ? 'Boot simulator' : s.builder === 'app' ? 'Install & Run' : 'Build & Run'
  const build = s.lastBuild
  if (build) {
    const status = build.status
    const items = [
      icon({ passed: 'check', failed: 'alert' }[status] || 'clock'),
      el('strong', '', { passed: 'Succeeded', failed: 'Failed', running: 'Building' }[status] || status),
      el('time', '', duration(build.durationMs)),
    ]
    if (build.cache)
      items.push(
        el(
          'small',
          '',
          build.cache.diskHits + ' disk hits · ' + build.cache.incrementalHits + ' incremental hits',
        ),
      )
    if (build.tests)
      items.push(
        el('small', '', build.tests.passedTests + ' passed · ' + build.tests.failedTests + ' failed'),
      )
    $('result').replaceChildren(...items)
    $('result')
      .querySelector('svg')
      .classList.add(status === 'passed' ? 'good-text' : status === 'failed' ? 'bad-text' : 'pending')
  }
  screen.alt = s.device + ' simulator'
  $('phone').classList.toggle('island', /^iPhone (1[5-9]|[2-9]\d)( Pro| Plus| Max|$)/.test(s.device))
  $('phone').classList.toggle('tablet', s.device.startsWith('iPad'))
  if (s.state !== 'Booted') clearFrame('Simulator is offline', 'Boot the device to start the preview.')
  controls()
}
function controls() {
  if (!current.info) return
  const boot = current.info.sandbox.state === 'Booted'
  const attached = ['running', 'stopped', 'attaching'].includes(current.info.debug?.state)
  const permissions = {
    comment: 'review.freeze',
    run: boot ? 'run' : 'boot',
    test: 'test',
    stop: 'app.terminate',
    launch: 'app.launch',
    home: 'ui.home',
    activate: 'ui.activate',
    shot: 'screenshot',
    video: 'video.start',
    link: 'app.url',
    location: 'device.location',
    privacy: 'device.privacy',
    push: 'app.push',
    accessibility: 'device.textSize',
    biometric: 'device.biometric',
  }
  for (const [id, op] of Object.entries(permissions)) {
    const button = $(id)
    const busy = current.busy || (attached && ['run', 'test', 'launch', 'stop'].includes(id))
    button.disabled = busy || !available(op)
    if (!available(op)) button.title = current.info.unavailable[op] || 'Unavailable for this connection'
    else if (['run', 'test', 'launch'].includes(id)) button.title = attached ? 'Detach LLDB first' : ''
  }
  $('build-log').disabled = !current.info.sandbox.lastBuild
  $('appearance')
    .querySelectorAll('button')
    .forEach((b) => (b.disabled = !boot || current.busy))
}
async function refresh() {
  const id = ++refreshId
  try {
    const info = await call('describe')
    if (id !== refreshId) return
    configure(info)
    await tools.refresh()
  } catch (error) {
    if (id !== refreshId || error.code === 'BUSY') return
    setWorker('Disconnected', 'bad')
    clearFrame('Worker unavailable', error.message)
    $('nodes').replaceChildren(el('p', '', error.message))
  }
}
async function perform(op, args = {}, title, success) {
  if (current.busy || current.checking) return
  current.busy = true
  controls()
  $('progress').hidden = false
  $('progress').querySelector('strong').textContent = title || 'Working'
  try {
    const data = await call(op, args, crypto.randomUUID())
    if (success) notify(success)
    return data
  } catch (error) {
    if (error.code === 'DEBUGGER_STOPPED') {
      notify('Execution paused in LLDB')
      tools.open('debug', false)
    } else if (['BUILD_FAILED', 'TEST_FAILED'].includes(error.code)) {
      notify('Check the build log for diagnostics.', true)
      current.log = 'build.log'
      tools.open('logs', false)
    } else notify((error.code ? error.code + ' · ' : '') + error.message, true)
  } finally {
    $('progress').hidden = true
    current.busy = false
    controls()
    if (
      [
        'run',
        'app.launch',
        'app.terminate',
        'boot',
        'test',
        'agent.verify',
        'debug',
        'device.privacy',
      ].includes(op)
    )
      await refresh()
    else await tools.refresh()
  }
}

function resize() {
  if (!screen.naturalWidth) return
  const viewport = $('viewport')
  const ratio = screen.naturalWidth / screen.naturalHeight
  const width = Math.max(
    1,
    Math.min(viewport.clientWidth - 34, (viewport.clientHeight - 38) * ratio, screen.naturalWidth),
  )
  $('phone').style.width = width + 'px'
  $('phone').style.height = width / ratio + 'px'
}
new ResizeObserver(resize).observe($('viewport'))
screen.onload = resize
function clearFrame(title, detail) {
  $('phone').hidden = true
  $('loading').hidden = false
  $('loading-title').textContent = title
  $('loading-detail').textContent = detail
  stageState(false, 'Offline')
}
async function frame() {
  const view = $('viewport')
  try {
    if (document.hidden || current.paused || current.motionOpen || !view.offsetWidth || current.info?.sandbox.state !== 'Booted')
      return
    const data = await image('/v1/frame.jpg')
    if (current.paused) return
    const old = frameURL
    frameURL = URL.createObjectURL(data)
    screen.src = frameURL
    if (old) URL.revokeObjectURL(old)
    $('phone').hidden = false
    $('loading').hidden = true
    receivedAt = Date.now()
    stageState(true, 'Live')
  } catch (error) {
    if (Date.now() - receivedAt > 4500) clearFrame('Preview unavailable', error.message)
  } finally {
    setTimeout(frame, document.hidden || current.paused ? 1000 : 590)
  }
}
$('live').onclick = () => {
  current.paused = !current.paused
  stageState(false, current.paused ? 'Paused' : 'Connecting')
}
$('expand').onclick = () => {
  const focused = document.body.classList.toggle('focus')
  $('expand').replaceChildren(icon(focused ? 'shrink' : 'expand'))
}
function point(event) {
  const rect = screen.getBoundingClientRect()
  const bound = (n) => Math.min(1, Math.max(0, n))
  return {
    x: bound((event.clientX - rect.left) / rect.width),
    y: bound((event.clientY - rect.top) / rect.height),
  }
}
screen.onpointerdown = (event) => {
  if (current.paused || current.busy || event.button !== 0) return
  screen.setPointerCapture(event.pointerId)
  pointer = point(event)
}
screen.onpointercancel = () => (pointer = null)
screen.onpointerup = (event) => {
  if (!pointer || !screen.hasPointerCapture(event.pointerId)) return
  const start = pointer,
    end = point(event)
  pointer = null
  if (Math.hypot(end.x - start.x, end.y - start.y) < 0.018) perform('ui.point', start, 'Tapping')
  else perform('ui.drag', { ...start, endX: end.x, endY: end.y }, 'Dragging')
}

$('connect').onclick = () => {
  if (!current.info) return notify('Connect the local worker first.', true)
  const info = current.info,
    name = info.sandbox.name
  const flag = info.scopes.includes('edit')
    ? ' --edit'
    : info.scopes.includes('build')
      ? ''
      : ' --device-only'
  if (current.lab || info.platforms?.includes('android')) {
    const paired = info.platforms?.includes('android')
    const command = current.lab ? './scripts/lab connect' : './harbor client-mcp'
    const ref = current.lab && info.workspaceRef
    const evidence = ref ? './scripts/lab workspace mcp ' + ref.name + ' --evidence' : ''
    return modal(
      paired ? 'Connect to both devices' : 'Connect to this lab',
      el(
        'p',
        '',
        current.lab
          ? 'Run this in the checkout that started the lab. Add the returned mcpServers entry to your agent. It expires when the lab stops.'
          : 'Run this stdio server with SIMHARBOR_URL set privately to the current console link. It uses the same two devices.',
      ),
      el('pre', '', command),
      el(
        'p',
        '',
        'Start with harbor_discover. Read app state with harbor_inspect_app or harbor_android_inspect_app. Keep the private link out of the chat.',
      ),
      el('h2', '', 'Access'),
      el('p', 'code', info.scopes.join(' · ')),
      ...(ref
        ? [
            el('h2', '', 'Workspace evidence'),
            el(
              'p',
              '',
              'This build uses ' +
                ref.name +
                ' at ' +
                ref.revision.slice(0, 8) +
                '. Run ./scripts/lab verify --inspect to archive the export. The read-only server can then read this workspace’s screenshots and SDK states, even after the lab stops.',
            ),
            el('pre', '', evidence),
          ]
        : []),
      el(
        'div',
        'dialog-actions',
        ...(ref ? [button('Copy evidence command', 'copy', () => copy(evidence), 'border')] : []),
        button(ref ? 'Copy device command' : 'Copy command', 'copy', () => copy(command), 'primary'),
      ),
    )
  }
  if (document.body.dataset.scene === 'android') {
    const command = './harbor android mcp --read-only'
    return modal(
      'Connect an Android agent',
      el(
        'p',
        '',
        'Run this stdio server from the SimHarbor repository with the paired Android home. Read-only access includes discovery, status, screenshots, elements and logs.',
      ),
      el('pre', '', command),
      el(
        'p',
        '',
        'Omit --read-only to enable touch, build, launch, tests and the project’s fixed acceptance flow.',
      ),
      el(
        'div',
        'dialog-actions',
        button('Copy command', 'copy', () => copy(command), 'primary'),
      ),
    )
  }
  const command = './harbor connect ' + name + flag
  modal(
    'Connect an iOS agent',
    el(
      'p',
      '',
      'Run this command on the Mac. Add the returned mcpServers entry to your coding agent’s MCP configuration.',
    ),
    el('pre', '', command),
    el(
      'p',
      '',
      'The connection is pinned to this sandbox. The agent can discover device controls and app actions with harbor_discover.',
    ),
    el('h2', '', 'Access'),
    el('p', 'code', info.scopes.join(' · ')),
    el(
      'div',
      'dialog-actions',
      button('Copy command', 'copy', () => copy(command), 'primary'),
    ),
  )
}
$('run').onclick = () =>
  current.info?.sandbox.state === 'Booted'
    ? perform('run', {}, 'Building and launching', 'App launched')
    : perform('boot', {}, 'Booting the simulator', 'Simulator ready')
$('stop').onclick = () => perform('app.terminate', {}, 'Stopping the app', 'App terminated')
$('launch').onclick = () => perform('app.launch', {}, 'Relaunching', 'App relaunched')
$('test').onclick = () => perform('test', {}, 'Running tests', 'Test run passed')
$('home').onclick = () => perform('ui.home', {}, 'Opening Home')
$('activate').onclick = () => perform('ui.activate', {}, 'Activating app')
$('appearance')
  .querySelectorAll('button')
  .forEach(
    (b) =>
      (b.onclick = async () => {
        const style = b.dataset.style
        if (await perform('device.appearance', { style }, 'Switching appearance'))
          active('appearance', 'style', style)
      }),
  )
$('comment').onclick = () =>
  annotate(current, perform, () => tools.open('agent')).catch((e) => notify(e.message, true))
$('shot').onclick = async () => {
  const shot = await perform('screenshot', {}, 'Saving screenshot')
  if (shot) {
    const filename = shot.path.split('/').pop()
    try {
      await showImage('/v1/capture/' + filename, 'Screenshot', filename)
    } catch (error) {
      notify(error.message, true)
    }
  }
}
let recording
function captureStatus(data) {
  const active = data.state === 'recording'
  recording = active ? data : null
  $('video').replaceChildren(icon(active ? 'stop' : 'video'))
  $('video').classList.toggle('recording', active)
  $('video').title = active ? 'Stop recording' : 'Record video'
  $('video').setAttribute('aria-label', $('video').title)
  if (data.state === 'saved') showVideo(data)
  if (data.state === 'failed') notify('Recording failed to finalize.', true)
}
async function showVideo(data) {
  const body = el('p', '', 'Loading recording…')
  const actions = el(
    'div',
    'dialog-actions',
    button('Copy path', 'copy', () => copy(data.path), 'border'),
  )
  const dialog = modal('Recording saved', body, el('pre', '', data.path), actions)
  try {
    const clip = await image(data.url)
    if (!dialog.open || !body.isConnected) return
    const url = URL.createObjectURL(clip)
    const player = el('video')
    player.controls = true
    player.playsInline = true
    player.src = url
    body.replaceWith(player)
    actions.append(
      button(
        'Save MP4',
        'down',
        () => {
          const link = el('a')
          link.href = url
          link.download = data.recordingId + '.mp4'
          link.click()
        },
        'primary',
      ),
    )
    dialog.addEventListener('close', () => URL.revokeObjectURL(url), { once: true })
  } catch {
    body.textContent = 'Preview unavailable. Open the recording on the Mac.'
  }
}
$('video').onclick = async () => {
  if (recording) {
    const data = await perform('video.stop', { recordingId: recording.recordingId }, 'Saving video')
    if (data) captureStatus(data)
    return
  }
  promptFor(
    'Record simulator',
    { 'Maximum duration in seconds': select(['5', '10', '15', '30', '60', '120'], '30') },
    'Start recording',
    async (value) => {
      const data = await perform('video.start', { maxSeconds: Number(value) }, 'Starting recording')
      if (data) captureStatus(data)
    },
    'Keep interacting while the simulator records. Stop with the record button or wait for the time limit.',
  )
}
$('link').onclick = () =>
  promptFor(
    'Open URL',
    {
      'App link or website': field(
        'myapp://home',
        current.info.sandbox.installed?.bundleId === 'dev.simharbor.Beacon' ? 'beacon://journal' : '',
      ),
    },
    'Open',
    (url) => perform('app.url', { url }, 'Opening URL'),
  )
$('location').onclick = () =>
  promptFor(
    'Location',
    { Latitude: field('37.996', '', 'text'), Longitude: field('-123.019', '', 'text') },
    'Apply',
    (lat, lng) => {
      const values = [lat.trim(), lng.trim()]
      if (!values.every(Boolean) && values.some(Boolean)) throw Error('Enter both coordinates.')
      const args = values[0] ? { latitude: Number(values[0]), longitude: Number(values[1]) } : {}
      return perform('device.location', args, 'Updating location', 'Location updated')
    },
    'Enter decimal degrees or leave both fields empty to clear the simulated location.',
  )
$('privacy').onclick = () =>
  promptFor(
    'App permissions',
    {
      Service: select([
        'microphone',
        'photos',
        'photos-add',
        'contacts',
        'contacts-limited',
        'location',
        'location-always',
        'calendar',
        'media-library',
        'motion',
        'reminders',
        'siri',
      ]),
      Action: select(['grant', 'revoke', 'reset']),
    },
    'Apply',
    async (service, action) => {
      const result = await perform('device.privacy', { service, action }, 'Setting permission')
      if (!result) return
      if (result.nextOperation === 'app.launch')
        notify('Permission updated. App stopped. Use Relaunch app to continue.')
      else if (result.nextOperation === 'app.status')
        notify('Permission updated. Check Logs → Process before relaunching.')
      else notify('Permission updated')
    },
    'Changing a permission can close the app. Save your work before applying.',
  )
$('push').onclick = () => {
  const bundle = current.info.sandbox.installed.bundleId
  const example =
    bundle === 'dev.simharbor.Relay'
      ? {
          aps: { alert: { title: 'RL204 baggage update', body: 'Tap for your carousel.' } },
          flight: 'RL204',
          carousel: 'B7',
        }
      : { aps: { alert: { title: 'Test message', body: 'Hello from SimHarbor.' } } }
  const editor = el('textarea')
  editor.rows = 10
  editor.spellcheck = false
  editor.value = JSON.stringify(example, null, 2)
  const status = el('small')
  const file = el('input')
  file.type = 'file'
  file.accept = '.apns,.json'
  let loading = false
  function parse() {
    const payload = JSON.parse(editor.value)
    if (
      !payload?.aps ||
      typeof payload.aps !== 'object' ||
      Array.isArray(payload.aps) ||
      !Object.keys(payload.aps).length
    )
      throw Error('Enter a JSON object with a nonempty aps dictionary.')
    const { 'Simulator Target Bundle': target, ...body } = payload
    if (target !== undefined && target !== bundle) throw Error('Simulator Target Bundle must match ' + bundle)
    const bytes = new TextEncoder().encode(JSON.stringify(body)).length
    const title = payload.aps.alert?.title
    return { payload, bytes, title }
  }
  async function submit(openBanner) {
    if (loading || current.busy || current.checking) return
    const { payload, title } = parse()
    if (current.info.sandbox.installed?.bundleId !== bundle)
      throw Error('The installed app changed. Reopen this dialog.')
    // Pin the displayed app even if another client installs a build while the dialog is open.
    const args = { payload: { ...payload, 'Simulator Target Bundle': bundle } }
    const result = openBanner
      ? await perform(
          'flow',
          {
            steps: [
              { op: 'ui.tree', args: { limit: 1 } },
              { op: 'app.push', args },
              { op: 'ui.openNotification', args: { title } },
            ],
          },
          'Simulating and opening notification',
        )
      : await perform('app.push', args, 'Sending to Simulator')
    if (result && editor.isConnected) {
      dialog.close()
      notify(
        openBanner
          ? 'Banner tapped. Check the app response.'
          : 'Simulator accepted the push. Check the app for delivery.',
      )
    }
  }
  const send = button('Send locally', 'bell', () => submit(false), 'primary')
  const open = button('Send & open', null, () => submit(true))
  open.title = 'Requires a foreground app, a visible banner and an explicit alert title.'
  function validate() {
    send.disabled = open.disabled = true
    try {
      const { bytes, title } = parse()
      status.textContent = bytes + ' / 4096 UTF-8 bytes'
      status.classList.toggle('bad-text', bytes > 4096)
      send.disabled = loading || bytes > 4096
      open.disabled =
        send.disabled ||
        typeof title !== 'string' ||
        !title.trim() ||
        title.length > 256 ||
        !available('ui.openNotification') ||
        !available('flow')
    } catch (error) {
      status.textContent = error instanceof SyntaxError ? 'Enter valid APNs JSON.' : error.message
      status.classList.add('bad-text')
    }
  }
  editor.oninput = validate
  file.onchange = async () => {
    const fixture = file.files[0]
    if (!fixture) return
    editor.disabled = file.disabled = loading = true
    editor.value = ''
    validate()
    try {
      if (fixture.size > 65536) throw Error('Choose a fixture up to 64 KiB.')
      editor.value = await fixture.text()
    } catch (error) {
      notify(error.message, true)
    } finally {
      editor.disabled = file.disabled = loading = false
      validate()
    }
  }
  const answer = (decision) =>
    perform(
      'ui.notificationPermission',
      { decision },
      'Answering notification prompt',
      'Notification prompt answered',
    )
  const dialog = modal(
    'Push notification',
    el(
      'div',
      'form push-form',
      el('p', '', 'Local simulator only · ', bundle),
      available('ui.notificationPermission')
        ? el(
            'div',
            'row',
            'Visible prompt',
            button('Deny', null, () => answer('deny')),
            button('Allow', null, () => answer('allow')),
          )
        : null,
      el('label', '', 'Load .apns or JSON', file),
      el('label', '', 'Payload', editor, status),
      el('p', '', 'Send & open taps a titled banner for the foreground app. Enable alerts in the app first.'),
      el('div', 'dialog-actions', open, send),
    ),
  )
  validate()
}
$('accessibility').onclick = () =>
  promptFor(
    'Text & contrast',
    {
      Setting: select(
        [
          'Increase contrast',
          'Standard contrast',
          'extra-small',
          'small',
          'medium',
          'large',
          'extra-large',
          'extra-extra-large',
          'extra-extra-extra-large',
          'accessibility-medium',
          'accessibility-large',
          'accessibility-extra-large',
          'accessibility-extra-extra-large',
          'accessibility-extra-extra-extra-large',
        ],
        'large',
      ),
    },
    'Apply',
    (size) =>
      size.endsWith(' contrast')
        ? perform(
            'device.increaseContrast',
            { enabled: size === 'Increase contrast' },
            'Setting contrast',
            'Contrast updated',
          )
        : perform('device.textSize', { size }, 'Setting Dynamic Type', 'Text size updated'),
  )
$('biometric').onclick = () =>
  promptFor(
    'Simulate biometrics',
    { Action: select(['enroll', 'unenroll', 'faceMatch', 'faceNoMatch', 'touchMatch', 'touchNoMatch']) },
    'Apply',
    (action) =>
      perform('device.biometric', { action }, 'Simulating biometrics', 'Simulator accepted the event'),
    'Enroll first. Send a match or non-match only during an active Face ID or Touch ID prompt.',
  )
$('build-log').onclick = () => {
  current.log = 'build.log'
  tools.open('logs')
  if (innerWidth <= 810) layout('tools')
}
function layout(value) {
  if (document.body.classList.contains('focus')) $('expand').click()
  document.body.dataset.layout = value
  active('layout', 'layout', value)
  if (value === 'tools') tools.refresh()
}
$('layout')
  .querySelectorAll('button')
  .forEach((b) => (b.onclick = () => layout(b.dataset.layout)))
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && !$('dialog').open && document.body.classList.contains('focus'))
    $('expand').click()
  if (current.checking) return
  if ((event.metaKey || event.ctrlKey) && event.key === 'Enter' && !$('dialog').open) {
    if (document.body.dataset.scene === 'android') document.querySelector('[data-android="run"]').click()
    else $('run').click()
  }
})
let observing = false,
  openingStudio = false
async function connectStudio() {
  // /local/features can fail independently of describe. Only initialize the
  // panels and their preview timers once, even after a partial first load.
  if (openingStudio || current.lab !== undefined) return
  openingStudio = true
  try {
    await studio(current, perform, layout)
  } catch (error) {
    if (current.info && workerOnline) notify(error.message, true)
  } finally {
    openingStudio = false
  }
}
async function follow() {
  if (current.busy || current.checking || current.motionOpen || observing || document.hidden) return
  observing = true
  try {
    connectStudio()
    if (!workerOnline || !current.info) {
      await refresh()
      return
    }
    const status = await call('status')
    if (recording && status.state === 'Booted') {
      const video = await call('video.status')
      if (recording && video.state !== 'recording') captureStatus(video)
    }
    const before = current.info.sandbox
    if (
      before.installed?.pid !== status.installed?.pid ||
      before.state !== status.state ||
      before.lastBuild?.id !== status.lastBuild?.id ||
      before.lastBuild?.status !== status.lastBuild?.status
    ) {
      if (status.lastBuild?.status === 'running') configure({ ...current.info, sandbox: status })
      else await refresh()
    }
    if (current.tab === 'logs' || current.tab === 'agent') await tools.refresh()
    if (current.tab === 'debug') await tools.followDebug()
  } catch (error) {
    if (error.code !== 'BUSY') setWorker('Disconnected', 'bad')
  } finally {
    observing = false
  }
}
refresh()
frame()
connectStudio()
setInterval(follow, 4000)
