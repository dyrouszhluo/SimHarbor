import { $, button, call, copy, duration, el, empty, field, icon, modal, pair, row, select } from './ui.js'

// Inspector kinds are shared. Android advertises each watch, stream and timeline operation.
const inspections = {
  process: 'Process',
  screen: 'Screen',
  storage: 'Storage',
  database: 'Database',
  network: 'Network',
  push: 'Push notifications',
}
const streams = { status: 'Status', snapshot: 'Snapshot', changes: 'Changes', wait: 'Wait for value' }
const watches = {
  list: 'Recordings',
  start: 'Start recording',
  status: 'Recording status',
  stop: 'Stop recording',
  report: 'Motion report',
  frames: 'Layer frames',
  tree: 'Layer tree',
  compare: 'Compare layers',
}
const timeline = { list: 'Events', explain: 'Explain action', incident: 'Last incident' }
const iosGroups = {
  inspect: inspections,
  stream: streams,
  watch: watches,
  motion: { '': 'Check motion' },
  timeline,
}
const androidGroups = {
  runtime: { inspect: 'App state' },
  inspect: inspections,
  stream: { ...streams, connect: 'Connect', disconnect: 'Disconnect' },
  watch: { ...watches, frames: 'View frames', tree: 'View tree', compare: 'Compare views' },
  motion: iosGroups.motion,
  timeline,
  diagnostics: { '': 'Crashes & ANRs', checkpoint: 'Create checkpoint' },
}
const writes = new Set([
  'watch.start',
  'watch.stop',
  'stream.connect',
  'stream.disconnect',
  'diagnostics.checkpoint',
  'runtime.perform',
  'runtime.mock',
  'runtime.reset',
])
const androidOp = (key) => 'android.touchrig.' + (key.startsWith('inspect.') ? 'inspect' : key)
const describe = (text) => el('p', '', text)
const identifier = (title, value) => el('div', 'rig-id', el('small', '', title), el('code', '', value))

export function touchRig(current, reconnect) {
  const target = $('touchrig'),
    shortcut = $('android-touchrig')
  let version,
    device = 'iOS',
    views = {},
    dialogView
  function configure(info) {
    const app = info.sandbox.installed
    const enabled = info.scopes.includes('debug')
    const keys = Object.keys(info.capabilities).filter(
      (k) => k.startsWith('touchrig.') || k.startsWith('android.touchrig.'),
    )
    const signature = JSON.stringify([
      enabled,
      keys,
      info.debug?.state,
      app?.pid,
      app?.started,
      app?.bundleId,
      info.sandbox.state,
    ])
    if (signature === version) return
    version = signature
    views = {}
    target.replaceChildren()
    shortcut.hidden = !enabled || !keys.some((k) => k.startsWith('android.touchrig.'))
    if (shortcut.hidden) device = 'iOS'
    else if (!keys.some((k) => k.startsWith('touchrig.'))) device = 'Android'
    if (shortcut.hidden && dialogView?.isConnected) $('dialog').close()
  }
  function open() {
    const info = current.info
    if (!info.scopes.includes('debug')) {
      target.replaceChildren(
        empty('TouchRig needs debug access. Reconnect with a debug-enabled session.', 'shield'),
      )
      return
    }
    const picker = select(['iOS', 'Android'], device)
    picker.setAttribute('aria-label', 'TouchRig platform')
    picker.onchange = () => {
      device = picker.value
      open()
    }
    if (!views[device]) views[device] = inspector(current, device === 'Android')
    const view = views[device]
    if (target.contains(view.root)) return
    target.replaceChildren(...(shortcut.hidden ? [] : [picker]), view.root)
    target.scrollTop = 0
    view.load()
  }
  shortcut.onclick = () => {
    const view = inspector(current, true)
    dialogView = el('div', 'rig padded', view.root)
    modal('TouchRig · Android', dialogView).addEventListener('close', () => (dialogView = null), {
      once: true,
    })
    view.load()
  }
  async function refresh() {
    const previous = views[device]
    await reconnect()
    if (
      previous &&
      previous === views[device] &&
      target.contains(previous.root) &&
      current.mode === 'touchrig'
    )
      previous.reload()
  }
  return { configure, open, refresh }
}

function inspector(current, android) {
  const root = el('div')
  const available = (key) => {
    // Finished recordings stay available after the app exits.
    if (
      !android &&
      ['watch.start', 'watch.status', 'watch.stop'].includes(key) &&
      (!current.info.sandbox.installed?.pid || current.info.debug?.state === 'stopped')
    )
      return false
    const op = android ? androidOp(key) : 'touchrig.' + key.split('.')[0]
    return current.info.capabilities[op] != null
  }
  const groups = android ? androidGroups : iosGroups
  const menu = select([])
  menu.setAttribute('aria-label', 'TouchRig operation')
  for (const [channel, operations] of Object.entries(groups)) {
    const group = el('optgroup')
    group.label = {
      inspect: 'Inspect',
      stream: 'Stream',
      watch: 'Animation watch',
      motion: 'Motion',
      runtime: 'Runtime',
      diagnostics: 'Diagnostics',
      timeline: 'Timeline',
    }[channel]
    for (const [operation, label] of Object.entries(operations)) {
      const key = operation ? channel + '.' + operation : channel
      if (available(key)) group.append(new Option(group.label + ' · ' + label, key))
    }
    if (group.children.length) menu.append(group)
  }
  if (!menu.options.length) {
    const info = current.info
    const reason = android
      ? 'Enable TouchRig in the Android Debug build, then relaunch and refresh.'
      : info.debug?.state === 'stopped'
        ? 'Paused in LLDB. Continue in Debug and refresh.'
        : !info.sandbox.installed?.pid
          ? 'Launch the Debug app and refresh to inspect it.'
          : info.unavailable['touchrig.inspect'] ||
            'Enable TouchRig RuntimeKit in the Debug build, then relaunch and refresh.'
    root.append(empty(reason, 'pulse'))
    return { root, load() {}, reload() {} }
  }

  const form = el('form'),
    fields = el('div'),
    run = el('button', 'primary full')
  const output = el('div', 'rig-output'),
    controls = el('fieldset', '', menu, fields, run)
  const message = el('div')
  message.setAttribute('role', 'status')
  form.append(controls)
  root.append(form, message, output)
  const state = {}
  let loaded = false
  function choose(key, preset = {}, read = false) {
    if (controls.disabled || !available(key)) return
    menu.value = key
    fields.replaceChildren(...parameters(key, state, preset, android))
    if (key === 'stream.wait' && !state.processInstance && available('stream.status')) {
      const cursor = fields.querySelector('[name=after]')
      cursor.disabled = true
      cursor.placeholder = 'Latest'
      cursor.value = ''
    }
    output.replaceChildren()
    message.replaceChildren()
    const write = writes.has(key)
    run.replaceChildren(
      icon(write ? (key === 'watch.stop' ? 'stop' : 'play') : 'refresh'),
      write
        ? menu.selectedOptions[0].text.split(' · ')[1]
        : key === 'stream.wait'
          ? 'Wait'
          : key === 'motion'
            ? 'Check motion'
            : 'Read',
    )
    root.closest('.scroll, dialog')?.scrollTo(0, 0)
    if (read && !write) form.requestSubmit()
  }
  menu.onchange = () => choose(menu.value)
  const jump = (key, preset) => choose(key, preset, true)
  function problem(error, write) {
    const hint =
      android &&
      {
        WATCH_ACTIVE: 'An animation recording is already active. Check its status before starting another.',
        WATCH_PENDING: 'The app is saving the recording. Check its status, then collect it.',
        WATCH_NO_RECEIPT: 'No receipt came back. Check recording status before trying another action.',
        WATCH_TARGET_NOT_FOUND: 'Use a registered name or a View resource ID from the current Debug app.',
        WATCH_NOT_FOUND: 'No matching recording. Check the active recording or the list of saved recordings.',
      }[error.code]
    const detail = error.code
      ? error.code + ' · ' + (hint || error.message)
      : error.message === 'Failed to fetch'
        ? 'Could not reach the local worker. Reconnect and refresh.'
        : error.message
    message.replaceChildren(el('p', 'notice', detail))
    if (error.code === 'ANDROID_STREAM_UNAVAILABLE' && available('stream.connect'))
      message.append(button('Connect stream', 'link', () => execute('stream.connect', {}), 'border full'))
    if (
      hint &&
      error.code !== 'WATCH_TARGET_NOT_FOUND' &&
      available('watch.status') &&
      menu.value !== 'watch.status'
    )
      message.append(
        button('Recording status', 'refresh', () => jump('watch.status', { recordingId: '' }), 'border full'),
      )
    if (!hint && write && error.written !== false)
      message.append(describe('Check the current state before trying again.'))
  }
  async function execute(key, params) {
    if (controls.disabled || !available(key)) return
    if (current.busy || current.checking) {
      problem(Error('A simulator action is still running. Try again when it finishes.'))
      return
    }
    const [channel, operation] = key.split('.')
    const op = android ? androidOp(key) : 'touchrig.' + channel
    const args =
      channel === 'inspect'
        ? { kind: operation, ...params }
        : android || key === 'motion'
          ? params
          : { operation, ...params }
    const write = writes.has(key)
    controls.disabled = true
    output.replaceChildren()
    message.replaceChildren(
      el(
        'div',
        'rig-loading',
        icon('clock'),
        key === 'stream.wait' ? 'Waiting for a match…' : 'Contacting TouchRig…',
      ),
    )
    try {
      if (key === 'stream.wait' && !args.processInstance) {
        const status = android
          ? await call(androidOp('stream.status'))
          : await call(op, { operation: 'status' })
        if (!status.processInstance) throw Error('Connect the app stream before waiting for a value.')
        args.processInstance = status.processInstance
        args.after = status.seq
      }
      const data = await call(op, args, write ? crypto.randomUUID() : undefined)
      message.replaceChildren()
      if (key === 'runtime.inspect') {
        const snapshot = data.snapshot ?? data
        const spec = snapshot.actionSpecs?.animate
        state.scenes =
          snapshot.actions?.includes('animate') &&
          Array.isArray(spec?.scene) &&
          Object.keys(spec).length === 1
            ? spec.scene
            : []
      }
      if (channel === 'stream') {
        state.processInstance = data.processInstance
        state.after = data.nextCursor ?? data.seq ?? 0
        const after = form.elements.namedItem('after')
        if (after) {
          after.value = state.after
          after.disabled = false
        }
      }
      if (channel === 'watch' && data.recordingId) {
        if (data.recordingId !== state.recordingId) state.node = null
        if (key === 'watch.frames') state.node = data.ref
        state.recordingId = data.recordingId
        if (key === 'watch.start' || key === 'watch.stop') {
          controls.disabled = false
          choose(key === 'watch.start' ? 'watch.status' : 'watch.report')
          if (key === 'watch.start' && menu.value === 'watch.status') {
            // Check once after auto-stop. Never replay start or replace a different query.
            const status = form.elements.namedItem('recordingId')
            setTimeout(() => {
              if (
                status?.offsetWidth &&
                status.value === data.recordingId &&
                !current.busy &&
                !current.checking
              )
                reload()
            }, params.durationMs + 250)
          }
        }
      }
      if (key === 'diagnostics.checkpoint') {
        state.checkpointId = data.checkpointId
        if (available('diagnostics')) {
          controls.disabled = false
          choose('diagnostics')
        }
      }
      if (write && channel === 'runtime')
        message.append(el('div', 'check', icon('check'), 'App state updated'))
      if (
        android &&
        menu.value === 'watch.status' &&
        data.state === 'recording' &&
        state.scenes?.length &&
        available('runtime.perform')
      ) {
        const scene = select(state.scenes)
        output.append(
          el('label', '', 'Animation scene', scene),
          button(
            'Run scene',
            'play',
            () => execute('runtime.perform', { name: 'animate', args: { scene: scene.value } }),
            'border full',
          ),
        )
      }
      if (key === 'runtime.perform' && menu.value === 'watch.status' && state.recordingId) {
        const recordingId = state.recordingId
        output.append(link('Recording status', recordingId, () => jump('watch.status', { recordingId })))
        if (available('watch.stop'))
          output.append(
            button('Stop recording', 'stop', () => execute('watch.stop', { recordingId }), 'border full'),
          )
      }
      output.append(...results(key, data, params, jump, available, execute, android))
      if (channel === 'runtime' && menu.value !== 'watch.status')
        output.append(...runtimeActions(data.snapshot ?? data, available, execute))
      const raw = () => JSON.stringify(data, null, 2)
      output.append(
        el(
          'div',
          'rig-raw',
          details('Full JSON', raw),
          button('Copy', 'copy', () => copy(raw()), ''),
        ),
      )
    } catch (error) {
      problem(error, write)
    } finally {
      controls.disabled = false
    }
  }
  form.onsubmit = (event) => {
    event.preventDefault()
    try {
      const params = argumentsFor(menu.value, fields, state, android)
      execute(menu.value, params)
    } catch (error) {
      output.replaceChildren()
      problem(error)
    }
  }
  function load() {
    if (!loaded)
      choose(
        menu.value,
        {},
        ['inspect.process', 'watch.list', 'stream.status', 'runtime.inspect', 'timeline.list'].includes(
          menu.value,
        ),
      )
    loaded = true
  }
  function reload() {
    if (!controls.disabled && !writes.has(menu.value)) form.requestSubmit()
  }
  return { root, load, reload }
}

function parameters(key, state, preset, android) {
  const items = []
  const add = (name, title, input, required = false) => {
    input.name = name
    input.required = required
    if (preset[name] != null) input.value = preset[name]
    return el('label', '', title, input)
  }
  const text = (name, title, hint, required, value) => add(name, title, field(hint, value), required)
  const number = (name, title, min, max = Number.MAX_SAFE_INTEGER, value = '', step = 1) =>
    add(name, title, Object.assign(field('Optional', value, 'number'), { min, max, step }), value !== '')
  const after = (value) => number('after', 'After', 0, undefined, value)
  const limit = (max) => number('limit', 'Limit', 1, max)
  const id = (name, title, hint, value = '', required = false) =>
    add(
      name,
      title,
      Object.assign(field(hint, value), { pattern: '[0-9a-f]{32}', title: '32 lowercase hex digits' }),
      required,
    )
  if (android && (key.startsWith('watch.') || key === 'motion'))
    items.push(
      describe('View positions in dp, sampled before drawing. Screen presentation times are unknown.'),
    )
  if (key.startsWith('watch.') && !['watch.list', 'watch.start'].includes(key))
    items.push(id('recordingId', 'Recording ID', 'Latest recording', state.recordingId))
  switch (key) {
    case 'inspect.process':
      items.push(
        row(number('samples', 'Samples', 1, 20, 1), number('intervalMs', 'Interval (ms)', 100, 2000, 250)),
      )
      break
    case 'inspect.screen':
      items.push(add('views', 'Include view tree', field('', '', 'checkbox')))
      break
    case 'inspect.storage':
      items.push(
        text(
          'key',
          android ? 'Preference key' : 'Defaults key',
          android ? 'prefs/key' : 'All keys and files',
        ),
        text('path', 'Or file path', android ? 'files/example.txt' : 'Documents/example.txt'),
        row(number('offset', 'Offset (bytes)', 0), number('limit', 'Bytes', 1, 65536)),
      )
      break
    case 'inspect.database':
      items.push(
        text('path', 'Database path', 'List all databases'),
        text('sql', 'Read-only SQL', 'List tables in this database'),
        number('limit', 'Row limit', 1, 200),
      )
      break
    case 'inspect.network':
      items.push(row(after(), limit(100)), number('seq', 'Or request number', 0))
      break
    case 'stream.changes':
    case 'stream.wait': {
      const wait = key === 'stream.wait'
      if (wait) {
        items.push(
          text('path', 'Field', 'login.status', true),
          text('expected', 'Equals', 'signed-in', true),
          el('small', '', 'Use route, login.status, login.alias, storage.key or network.name.hits.'),
        )
      }
      items.push(row(after(state.after ?? 0), number('timeoutMs', 'Timeout (ms)', 0, 5000, wait ? 5000 : 0)))
      if (!wait) items.push(limit(20))
      if (!state.processInstance && !wait)
        items.push(describe('Read stream status first to resume from a nonzero sequence.'))
      break
    }
    case 'watch.start':
      items.push(
        android
          ? text('targets', 'View IDs or registered names', 'App defaults')
          : text('targets', 'Layer IDs or classes', 'All app windows'),
        el('small', '', 'Separate up to 8 targets with commas.'),
        number('durationMs', 'Duration (ms)', 100, 15000, 15000),
        describe('Start recording, then trigger the animation in the simulator.'),
      )
      break
    case 'watch.frames':
      items.push(
        text('node', android ? 'View ID or name' : 'Layer ID or class', '#1', true),
        row(after(), limit(240)),
      )
      break
    case 'watch.tree':
      items.push(number('atMs', 'Time (ms)', 0, undefined, 0, 'any'))
      break
    case 'watch.compare':
      items.push(
        row(
          text('first', android ? 'First view' : 'First layer', '#1', true),
          text('second', android ? 'Second view' : 'Second layer', '#2', true),
        ),
        id('otherRecordingId', 'Second recording ID', 'Same recording'),
        number('tolerance', android ? 'Tolerance (dp)' : 'Tolerance (pt)', 0, 100, 0.5, 'any'),
      )
      break
    case 'motion': {
      const editor = el('textarea')
      editor.rows = 6
      editor.spellcheck = false
      editor.value = JSON.stringify(
        android
          ? [{ id: 'one-way', type: 'noReversal', node: state.node ?? '#1', channel: 'y' }]
          : [{ id: 'card-enters', type: 'moves', node: '#12', channel: 'x', minDelta: 10 }],
        null,
        2,
      )
      items.push(
        id('recordingId', 'Recording ID', 'From a motion report', state.recordingId, true),
        add('checks', 'Motion checks (JSON)', editor, true),
        el('small', '', 'Use recorded node IDs. Missing evidence is inconclusive.'),
      )
      break
    }
    case 'timeline.list':
    case 'timeline.incident':
      items.push(row(after(), limit(100)))
      break
    case 'timeline.explain':
      items.push(id('actionId', 'Action ID', 'From a timeline event', '', true))
      break
    case 'diagnostics':
      items.push(
        id('checkpointId', 'Checkpoint ID', 'Recent events', state.checkpointId),
        row(number('pid', 'PID', 1, 2147483647), limit(20)),
      )
      break
    case 'diagnostics.checkpoint':
      items.push(describe('Mark the start of a new diagnostics window before reproducing a crash or hang.'))
      break
  }
  return items
}

function argumentsFor(key, fields, state, android) {
  const args = {}
  for (const input of fields.querySelectorAll('input')) {
    if (input.disabled) continue
    if (input.type === 'checkbox') args[input.name] = input.checked
    else if (input.value.trim())
      args[input.name] = input.type === 'number' ? input.valueAsNumber : input.value.trim()
    else if (input.required) throw Error('Fill in all required fields.')
  }
  if (key === 'motion') {
    const checks = JSON.parse(fields.querySelector('textarea').value)
    if (!Array.isArray(checks) || !checks.length || checks.length > 32)
      throw Error('Provide 1 to 32 checks in a JSON array.')
    return { ...args, checks }
  }
  if (key === 'inspect.process' && (args.samples - 1) * args.intervalMs > 8000)
    throw Error('Reduce the samples or interval to keep the total wait under 8 seconds.')
  if (key === 'inspect.storage') {
    if (args.key && args.path) throw Error('Choose a defaults key or a file path.')
    if (!args.path && (args.offset != null || args.limit)) throw Error('Enter a file path to read bytes.')
  }
  if (key === 'inspect.database') {
    if (args.sql && !args.path) throw Error('Select a database path before running SQL.')
    if (args.limit && !args.sql) throw Error('A row limit needs a SQL query.')
  }
  if (key === 'inspect.network' && args.seq != null && Object.keys(args).length > 1)
    throw Error('Clear After and Limit to read one request.')
  if (key === 'stream.changes' || key === 'stream.wait') {
    if (state.processInstance) args.processInstance = state.processInstance
    else if (args.after || (key === 'stream.wait' && args.after != null))
      throw Error('Read stream status to get the current process instance.')
    if (key === 'stream.wait') {
      const { expected, path, ...cursor } = args
      const value = /^(true|false|-?(0|[1-9]\d*))$/.test(expected) ? JSON.parse(expected) : expected
      if (typeof value === 'number' && !Number.isSafeInteger(value))
        throw Error('Expected integer is out of range.')
      return { ...cursor, where: { [path]: value } }
    }
  }
  if (key === 'watch.start' && args.targets) {
    args.targets = args.targets.split(',').map((t) => t.trim())
    if (args.targets.length > 8 || args.targets.some((t) => !t || t.length > 256))
      throw Error('Enter up to 8 nonempty targets.')
    if (android && args.targets.some((t) => !/^[A-Za-z][A-Za-z0-9_.-]{0,63}$/.test(t)))
      throw Error('Use View IDs or registered names of up to 64 characters, starting with a letter.')
    if (android && new Set(args.targets).size !== args.targets.length)
      throw Error('Enter each recording target only once.')
  }
  if (key === 'watch.compare') {
    const { first, second, ...rest } = args
    return { ...rest, nodes: [first, second] }
  }
  return args
}

function details(title, getText) {
  const block = el('details', '', el('summary', '', title))
  block.ontoggle = () => {
    if (block.open && block.childElementCount === 1) block.append(el('pre', '', getText()))
  }
  return block
}
const json = (label, value) => details(label, () => JSON.stringify(value, null, 2))
const bytes = (n) =>
  n == null
    ? '—'
    : n < 1024
      ? n + ' B'
      : n < 1048576
        ? (n / 1024).toFixed(1) + ' KiB'
        : (n / 1048576).toFixed(1) + ' MiB'
const percent = (n) => (n == null ? '—' : Number(n.toFixed(2)) + '%')
const metric = (title, value) => el('div', '', el('small', '', title), el('strong', '', value ?? '—'))
const metrics = (...items) => el('div', 'rig-metrics', ...items)
function list(title, entries, render) {
  const box = el('div', 'rig-list', el('h2', '', title, el('span', 'stretch'), String(entries.length)))
  let shown = 0
  const more = button('Show more', 'down', () => page(), 'full')
  function page() {
    more.remove()
    for (const item of entries.slice(shown, shown + 20)) {
      box.append(item == null ? el('small', '', 'Unavailable') : render(item, shown))
      shown++
    }
    if (shown < entries.length) box.append(more)
  }
  page()
  return box
}
function link(name, note, fn) {
  const action = button('', null, fn, 'rig-link')
  action.append(el('span', '', name, note ? el('small', '', note) : null), icon('right'))
  return action
}

function results(key, data, params, jump, available, execute, android) {
  const items = []
  if (data.gap || data.incident?.gap)
    items.push(el('p', 'notice', 'History has a gap. Some earlier events may be missing.'))
  if (data.truncated)
    items.push(el('p', 'notice', 'Partial result. Narrow the query or request another page.'))
  if (key.startsWith('inspect.')) items.push(...inspectionResults(key, data, params, jump, android))
  else if (key.startsWith('watch.') || key === 'motion')
    items.push(...watchResults(key, data, params, jump, available, execute, android))
  else items.push(...streamResults(key, data, params, jump, available, execute))
  return items
}

function inspectionResults(key, data, params, jump, android) {
  const items = []
  if (key === 'inspect.process') {
    const sample = data.samples?.at(-1) ?? data
    const mem = sample.memory,
      cpu = sample.cpu
    items.push(metrics(metric('CPU', percent(cpu?.percent)), metric('Footprint', bytes(mem?.footprintBytes))))
    if (data.summary)
      items.push(
        pair('Samples', data.samples.length),
        pair('Mean CPU', percent(data.summary.cpuPercent?.mean)),
        pair('Max footprint', bytes(data.summary.footprintBytes?.max)),
      )
    items.push(
      pair('Resident', bytes(mem?.residentBytes)),
      pair('Peak', bytes(mem?.peakFootprintBytes)),
      pair('Uptime', duration(sample.uptimeMs)),
      pair('Thermal state', sample.thermal),
      pair('Low power', sample.lowPower),
      pair('Thread count', cpu?.threadCount),
    )
    if (android)
      items.push(
        pair('Java heap', bytes(mem?.javaHeapBytes)),
        pair('Native heap', bytes(mem?.nativeHeapBytes)),
      )
    for (const thread of cpu?.threads ?? [])
      if (thread) items.push(pair(thread.name || 'Unnamed thread', percent(thread.percent)))
  } else if (key === 'inspect.screen') {
    items.push(
      pair(android ? 'Activity' : 'Top controller', data.top),
      pair('First responder', data.firstResponder),
      pair(android ? 'Size (px)' : 'Size (pt)', data.size?.join(' × ')),
      pair('Orientation', data.orientation),
      pair('Appearance', data.style),
      pair('Text size', data.textSize),
      list('Controllers', data.controllers ?? [], (c) => json(c.title || c.class, c)),
    )
    if (data.views) items.push(list('Views', data.views.nodes ?? [], (v) => json(v.identifier || v.class, v)))
  } else if (key === 'inspect.storage') {
    if (data.key != null)
      items.push(
        pair('Key', data.key),
        pair('Type', data.type),
        el('pre', '', JSON.stringify(data.value, null, 2)),
      )
    else if (data.path != null) {
      items.push(
        pair('Path', data.path),
        pair('Size', bytes(data.bytes)),
        pair('Encoding', data.encoding),
        el('pre', '', data.content),
      )
      if (data.next != null)
        items.push(
          button('Next bytes', 'down', () => jump(key, { ...params, offset: data.next }), 'border full'),
        )
    } else
      items.push(
        ...(android ? [] : [pair('Cookies', data.cookies)]),
        pair('Cache on disk', bytes(android ? data.cacheBytes : data.urlCache?.diskBytes)),
        list(android ? 'Preferences' : 'Defaults', data.defaults ?? [], (d) =>
          link(d.key, d.type, () => jump(key, { key: d.key })),
        ),
        list('Files', data.files ?? [], (f) =>
          link(f.path, bytes(f.bytes), () => jump(key, { path: f.path })),
        ),
      )
  } else if (key === 'inspect.database') {
    if (data.rows)
      items.push(
        list('Rows', data.rows, (r, i) =>
          details('Row ' + (i + 1), () =>
            data.columns.map((c, j) => c + ' = ' + JSON.stringify(r[j])).join('\n'),
          ),
        ),
      )
    else if (data.tables)
      items.push(list('Tables', data.tables, (t) => details(t.name + ' · ' + t.rows + ' rows', () => t.sql)))
    else
      items.push(
        list('Databases', data.databases ?? [], (d) =>
          link(d.path, bytes(d.bytes), () => jump(key, { path: d.path })),
        ),
      )
  } else if (key === 'inspect.network') {
    if (data.seq != null) {
      items.push(
        pair('Request', data.method + ' ' + data.url),
        pair('Status', data.status ?? data.state),
        pair('Elapsed', duration(data.durationMs)),
      )
      for (const side of ['request', 'response'])
        items.push(json(side + ' headers', data[side + 'Headers']), json(side + ' body', data[side + 'Body']))
    } else {
      items.push(
        pair('Capture', data.enabled ? 'Enabled' : 'Disabled'),
        pair('Dropped', data.dropped),
        list('Requests', data.requests ?? [], (r) =>
          link(r.method + ' · ' + (r.status ?? r.state), r.url, () => jump(key, { seq: r.seq })),
        ),
      )
      if (data.enabled === false)
        items.push(
          describe(
            android
              ? 'For a Debug app using OkHttp, add NetworkCapture.okHttpInterceptor() to the client.'
              : 'Call captureNetwork() before startIfEnabled() in the Debug build to record HTTP traffic.',
          ),
        )
      if (data.enabled && data.nextAfter != null)
        items.push(
          button(
            'Read newer requests',
            'refresh',
            () => jump(key, { ...params, after: data.nextAfter }),
            'border full',
          ),
        )
    }
  } else if (key === 'inspect.push') {
    items.push(pair('Authorization', data.authorization), pair('Registered', data.registered))
    for (const name of ['received', 'delivered', 'pending'])
      items.push(
        data[name]
          ? list(name, data[name], (n, i) => json(n.title || n.id || 'Notification ' + (i + 1), n))
          : pair(name, 'Unavailable'),
      )
  }
  return items
}

// Each position on the slider is one returned sample. A missing value breaks the line.
function framePlot({ frames, id, ref }, android) {
  const lengthUnit = android ? 'dp' : 'pt'
  const channels = ['y', 'x', 'w', 'h', 'opacity', 'rotation']
  const values = (key) => frames.map((f) => f.presentation?.[key]).filter(Number.isFinite)
  const channel = select(channels)
  channel.setAttribute('aria-label', 'Motion channel')
  channel.value = channels.find((key) => new Set(values(key)).size > 1) ?? 'y'
  const slider = Object.assign(field('', '', 'range'), { min: 0, max: frames.length - 1, step: 1, value: 0 })
  slider.setAttribute('aria-label', 'Recorded sample')
  slider.disabled = frames.length === 1
  const caption = el('strong')
  const output = el('div')
  const svg = (tag, attributes = {}) => {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag)
    for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value)
    return node
  }
  const chart = svg('svg', { viewBox: '0 0 300 100', preserveAspectRatio: 'none', 'aria-hidden': 'true' })
  const line = svg('path')
  const cursor = svg('line', { y1: 0, y2: 100 })
  const point = svg('circle', { r: 4 })
  chart.append(line, cursor, point)
  const x = (i) => (frames.length === 1 ? 150 : 6 + (288 * i) / (frames.length - 1))
  function redraw() {
    const key = channel.value
    const samples = values(key)
    const low = Math.min(...samples)
    const high = Math.max(...samples)
    const y = (value) => (high === low ? 50 : 94 - (88 * (value - low)) / (high - low))
    let path = '',
      verb = 'M'
    frames.forEach((frame, i) => {
      const value = frame.presentation?.[key]
      if (!Number.isFinite(value)) verb = 'M'
      else {
        path += verb + x(i) + ' ' + y(value)
        verb = 'L'
      }
    })
    line.setAttribute('d', path)
    const suffix = key === 'opacity' ? '' : key === 'rotation' ? '°' : ' ' + lengthUnit
    const format = (v) => (Number.isFinite(v) ? v + suffix : '—')
    slider.oninput = () => {
      const i = slider.valueAsNumber
      const frame = frames[i]
      const current = frame.presentation?.[key]
      cursor.setAttribute('x1', x(i))
      cursor.setAttribute('x2', x(i))
      point.setAttribute('visibility', Number.isFinite(current) ? 'visible' : 'hidden')
      point.setAttribute('cx', x(i))
      if (Number.isFinite(current)) point.setAttribute('cy', y(current))
      caption.textContent = 'Sample #' + frame.i + ' · ' + frame.tMs + ' ms'
      slider.setAttribute('aria-valuetext', caption.textContent + ' · ' + key + ' ' + format(current))
      output.replaceChildren(
        metrics(
          metric(android ? 'Before draw' : 'Presentation', format(current)),
          metric('Target', format(frame.model?.[key])),
        ),
      )
    }
    slider.oninput()
  }
  channel.onchange = redraw
  redraw()
  return el('div', 'rig-plot', row(el('strong', '', id || ref), channel), chart, caption, slider, output)
}

function watchResults(key, data, params, jump, available, execute, android) {
  const items = []
  if (key === 'motion') {
    items.push(
      el(
        'h3',
        { passed: 'good-text', failed: 'bad-text', inconclusive: 'notice' }[data.outcome],
        data.outcome,
      ),
      list('Checks', data.checks, (c) => json(c.id + ' · ' + c.outcome, c)),
    )
  } else {
    const { recordingId } = data
    if (key === 'watch.list') {
      items.push(
        data.recordings.length
          ? list('Recordings', data.recordings, (r) =>
              link(
                r.targets.join(', ') || (android ? 'App defaults' : 'All windows'),
                r.recordingId.slice(0, 8) + ' · ' + r.changedFrames + ' changed frames',
                () => jump('watch.report', { recordingId: r.recordingId }),
              ),
            )
          : describe(
              available('watch.start')
                ? 'No recordings yet. Choose Start recording to capture an animation.'
                : 'No saved recordings. Launch a Debug app to start recording.',
            ),
      )
    } else if (key === 'watch.compare') {
      items.push(
        pair('Aligned', data.aligned),
        pair('Compared samples', data.samplesCompared),
        pair('First divergence (ms)', data.firstDivergenceMs),
      )
      for (const [name, value] of Object.entries(data.channels))
        items.push(pair(name + ' max delta', value.maxDelta))
      if (data.constantOffset) {
        items.push(pair('Constant spacing', data.constantOffset.aligned))
        for (const axis of ['x', 'y'])
          items.push(
            pair(axis + ' drift (' + (android ? 'dp' : 'pt') + ')', data.constantOffset.maxDelta[axis]),
          )
      }
    } else {
      if (['recording', 'pending'].includes(data.state) && available('watch.stop'))
        items.push(
          row(button('Stop recording', 'stop', () => execute('watch.stop', { recordingId }), 'border')),
        )
      if (data.state) items.push(pair('State', data.state))
      if (data.samples != null)
        items.push(metrics(metric('Samples', data.samples), metric('Changed frames', data.changedFrames)))
      items.push(identifier('Recording ID', recordingId))
      if (data.state === 'finished' && data.retained === false) {
        items.push(describe('The recording ended on the device. Collect it to read its motion report.'))
        if (available('watch.stop'))
          items.push(
            button('Collect recording', 'down', () => execute('watch.stop', { recordingId }), 'border full'),
          )
      } else if (data.state === 'finished' && !data.nodes && available('watch.report'))
        items.push(link('Motion report', '', () => jump('watch.report', { recordingId })))
      if (data.durationMs != null) {
        items.push(pair('Duration', duration(data.durationMs)))
        if (!android) items.push(pair('Missed frames', data.late?.count))
      }
      if (data.reason) items.push(pair('Ended by', data.reason))
      if (key === 'watch.tree') items.push(pair('Sample', '#' + data.i + ' · ' + data.tMs + ' ms'))
      for (const note of data.coverage ?? []) items.push(el('p', 'notice', note))
      if (data.observations?.length)
        items.push(list('Observations', data.observations, (o) => json(o.node + ' · ' + o.type, o)))
      if (data.nodes)
        items.push(
          list(android ? 'Views' : 'Layers', data.nodes, (n) => {
            const name = n.ref + ' · ' + (n.id || n.class)
            if (!available('watch.frames')) return json(name, n)
            return link(name, 'View frames', () =>
              jump('watch.frames', { recordingId, node: n.ref, limit: 240 }),
            )
          }),
        )
      if (data.frames) {
        if (data.frames.length) items.push(framePlot(data, android))
        items.push(list('Frames', data.frames, (f) => json('#' + f.i + ' · ' + f.tMs + ' ms', f)))
        if (data.truncated && data.nextAfter != null)
          items.push(
            button(
              'Next frames',
              'down',
              () => jump(key, { ...params, after: data.nextAfter }),
              'border full',
            ),
          )
      }
    }
  }
  return items
}

function streamResults(key, data, params, jump, available, execute) {
  const items = []
  if (key.startsWith('stream.')) {
    if (data.matched != null)
      items.push(
        el(
          'p',
          data.matched ? 'good-text' : 'notice',
          data.matched ? 'Matched at sequence ' + data.matchSeq : 'No match in this interval.',
        ),
      )
    items.push(
      metrics(metric('Stream', data.state), metric('Freshness', data.freshness)),
      pair('Sequence', data.seq),
      pair('Snapshot age at read', duration(data.ageMs) || '—'),
      pair('Read at', new Date().toLocaleTimeString()),
    )
    if (data.connected === false && available('stream.connect'))
      items.push(button('Connect stream', 'link', () => execute('stream.connect', {}), 'border full'))
    if (data.staleReason) items.push(pair('Stale reason', data.staleReason))
    if (data.processInstance) items.push(identifier('Process instance', data.processInstance))
    if (data.gap && key !== 'stream.snapshot' && available('stream.snapshot'))
      items.push(button('Read latest snapshot', 'refresh', () => jump('stream.snapshot', {}), 'border full'))
  }
  const snapshot = data.snapshot ?? (key.startsWith('runtime.') ? data : null)
  if (snapshot) {
    items.push(pair('Route', snapshot.route), pair('Login', snapshot.login?.status))
    for (const [name, value] of Object.entries(snapshot.storage ?? {})) items.push(pair(name, value))
    if (snapshot.network) items.push(json('Network', snapshot.network))
    if (snapshot.logs?.length) items.push(list('App logs', snapshot.logs, (e) => json(e.event, e)))
  }
  if (data.checkpointId) items.push(identifier('Checkpoint', data.checkpointId))
  if (data.evidenceStatus) items.push(pair('Evidence', data.evidenceStatus))
  if (data.actionId) {
    items.push(identifier('Action ID', data.actionId))
    if (key.startsWith('runtime.') && available('timeline.explain'))
      items.push(link('Explain action', '', () => jump('timeline.explain', { actionId: data.actionId })))
  }
  if (data.action) items.push(json('Action', data.action))
  if (data.evidence) items.push(list('Evidence', data.evidence, (e) => json(e.association, e.event)))
  if (data.missing?.length) items.push(json('Missing evidence', data.missing))
  if (key === 'timeline.incident')
    items.push(data.incident ? pair('Incident', data.incident.reason) : describe('No incident recorded.'))
  const page = data.incident ?? data
  if (page.events)
    items.push(
      list('Events', page.events, (e, i) => {
        const title = [e.cursor ?? e.seq ?? i + 1, e.kind ?? e.type ?? e.event ?? 'Event', e.action]
          .filter(Boolean)
          .join(' · ')
        const entry = json(title, e)
        if (e.actionId && available('timeline.explain'))
          return el(
            'div',
            '',
            entry,
            link('Explain action', '', () => jump('timeline.explain', { actionId: e.actionId })),
          )
        return entry
      }),
    )
  if (page.hasMore)
    items.push(
      button('Next events', 'down', () => jump(key, { ...params, after: page.nextCursor }), 'border full'),
    )
  return items
}

function runtimeActions(snapshot, available, execute) {
  const items = []
  if (available('runtime.perform'))
    for (const name of snapshot.actions ?? []) {
      // Only the host can supply the private request and match the recording receipt.
      if (name === 'animationWatch') continue
      const inputs = Object.entries(snapshot.actionSpecs?.[name] ?? {}).map(([key, values]) => [
        key,
        select(values),
      ])
      const apply = button(
        name,
        'play',
        () =>
          execute('runtime.perform', {
            name,
            args: Object.fromEntries(inputs.map(([k, input]) => [k, input.value])),
          }),
        'border full',
      )
      items.push(el('div', '', ...inputs.map(([key, input]) => el('label', '', key, input)), apply))
    }
  if (available('runtime.mock'))
    for (const [endpoint, entry] of Object.entries(snapshot.network ?? {})) {
      const outcome = select(['clear', 'success', 'http-500', 'timeout'], entry.outcome ?? 'clear')
      items.push(
        el('label', '', endpoint + ' mock', outcome),
        button(
          'Apply mock',
          null,
          () => execute('runtime.mock', { endpoint, outcome: outcome.value }),
          'border full',
        ),
      )
    }
  if (available('runtime.reset'))
    items.push(button('Reset app fixtures', 'restart', () => execute('runtime.reset', {}), 'border full'))
  return items
}
