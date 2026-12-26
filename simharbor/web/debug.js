import { $, el, icon, field, select, button, notify, call, row, part, pair, empty, badge } from './ui.js'

const debug = (action, params = {}) => call('debug', { action, params })
const locationOf = (b) => b.symbol || b.path + ':' + b.line
const stripped = (b) => (b.symbol ? { symbol: b.symbol } : { path: b.path, line: b.line })

export function debugPanel(current, perform) {
  const target = $('debug')
  let planned = [],
    previous = {},
    version = 0

  async function follow() {
    if (!current.info.scopes.includes('debug') || current.busy) return
    const status = await debug('status')
    if (status.stopId !== previous.stopId || status.state !== previous.state) await refresh()
  }
  async function refresh() {
    const gen = ++version
    if (!current.info.scopes.includes('debug')) {
      target.replaceChildren(empty('This connection has no debugger scope.', 'shield'))
      return
    }
    const app = current.info.sandbox.installed
    const status = await debug('status')
    const attached = ['running', 'stopped'].includes(status.state)
    const stopId = status.stopId
    const stopped = status.state === 'stopped'
    const points = attached ? (await debug('breakpoints')).breakpoints : planned
    if (gen !== version) return
    previous = current.info.debug = status
    planned = points.map(stripped)
    function act(action, params = {}, title) {
      return perform('debug', { action, params }, title || 'Updating LLDB')
    }
    const heading = el('h2', '', 'LLDB', el('span', 'stretch'), badge(status.state))
    const summary = el(
      'section',
      '',
      heading,
      el('h3', '', app?.name || 'No active target'),
      el(
        'p',
        'code',
        app?.pid ? 'PID ' + app.pid + ' · ' + app.bundleId : 'Launch an app to attach the debugger.',
      ),
    )
    if (attached) {
      if (stopped) summary.append(pair('Stopped', status.reason || 'Paused'))
      summary.append(
        row(
          stopped
            ? button('Continue', 'play', () => act('continue', { stopId }), 'primary')
            : button('Pause', 'pause', () => act('pause'), 'primary'),
          button('Detach', null, () => act('detach')),
        ),
      )
      if (stopped) {
        const actions = el('div', 'grid')
        for (const [label, op, symbol] of [
          ['Step over', 'next', 'next'],
          ['Step into', 'stepIn', 'down'],
          ['Step out', 'stepOut', 'out'],
        ])
          actions.append(button(label, symbol, () => act(op, { stopId }, label)))
        actions.append(button('Refresh', 'refresh', refresh))
        summary.append(actions)
      }
    } else {
      const attach = button(
        'Attach debugger',
        'target',
        () => act('attach', { breakpoints: planned }, 'Attaching LLDB'),
        'primary full',
      )
      attach.disabled = !app?.pid
      const launch = button(
        'Relaunch and stop at entry',
        'restart',
        () => act('launch', { breakpoints: planned }, 'Starting app under LLDB'),
        'action',
      )
      launch.disabled = !app
      summary.append(attach, launch)
    }
    target.replaceChildren(summary)
    const edit = async (values) => {
      if (attached) await act('breakpoints', { breakpoints: values }, 'Updating breakpoints')
      else {
        planned = values
        await refresh()
      }
    }
    const inputs = part('Breakpoints')
    points.forEach((point, index) => {
      const remove = button('', 'close', () => edit(planned.filter((v, i) => i !== index)), 'icon')
      remove.title = 'Remove breakpoint'
      remove.setAttribute('aria-label', remove.title)
      const dot = el('b', 'dot ' + (point.verified ? 'good' : ''))
      dot.title = attached ? (point.verified ? 'Resolved' : 'Pending resolution') : 'Planned'
      const label = el('code', '', locationOf(point))
      label.style.flex = 1
      inputs.append(row(dot, label, remove))
    })
    const type = select(['File and line', 'Symbol'])
    type.setAttribute('aria-label', 'Breakpoint type')
    const path = field('Sources/App.swift')
    path.setAttribute('aria-label', 'Breakpoint file or symbol')
    const line = field('Line', '', 'number')
    line.min = 1
    line.max = 1e7
    line.style.maxWidth = '78px'
    line.setAttribute('aria-label', 'Line number')
    type.onchange = () => {
      line.hidden = type.value === 'Symbol'
      path.placeholder = line.hidden ? 'Function symbol' : 'Sources/App.swift'
    }
    const add = button(
      'Add breakpoint',
      'target',
      () => {
        const value = path.value.trim()
        if (!value || (!line.hidden && (!line.value || !line.checkValidity())))
          return notify('Enter a valid breakpoint.', true)
        const entry = line.hidden ? { symbol: value } : { path: value, line: Number(line.value) }
        if (planned.some((b) => locationOf(b) === locationOf(entry))) return notify('Breakpoint already set.')
        return edit([...planned, entry])
      },
      'border full',
    )
    inputs.append(type, row(path, line), add)
    if (!points.length && app?.bundleId === 'dev.simharbor.Beacon') {
      inputs.append(
        button(
          'Break on Save to journal',
          'play',
          () => edit([{ path: 'Sources/HarborStore.swift', line: 51 }]),
          'action',
        ),
      )
    }
    if (!stopped) {
      target.append(inputs)
      if (attached)
        target.append(
          el(
            'p',
            '',
            'Reproduce the issue in the simulator. The process will stop when a breakpoint is hit.',
          ),
        )
      return
    }
    const locals = part('Local variables')
    const stack = part('Call stack')
    target.append(locals, stack, inputs)
    const threadList = (await debug('threads', { stopId })).threads
    if (gen !== version) return
    const thread = select(
      threadList.map((t) => String(t.id)),
      String(status.threadId),
    )
    const frames = el('div')
    stack.append(el('label', '', 'Thread', thread), frames)
    let reference = 0
    async function inspect(frame, node) {
      const selected = ++reference
      for (const item of frames.children) item.classList.toggle('active', item === node)
      const title = el('h2', '', 'Local variables')
      locals.replaceChildren(title, el('small', '', 'Reading frame…'))
      const scopes = (await debug('scopes', { stopId, frameId: frame.id })).scopes
      const values = []
      for (const scope of scopes) {
        const vars = await debug('variables', {
          stopId,
          variablesReference: scope.variablesReference,
          count: 25,
        })
        for (const v of vars.variables) values.push(pair(v.name + ' · ' + v.type, v.value))
      }
      if (gen !== version || reference !== selected) return
      locals.replaceChildren(title, ...values)
      if (!values.length) locals.append(el('small', '', 'No locals in this frame.'))
    }
    async function trace() {
      const threadId = Number(thread.value)
      const { frames: list } = await debug('stack', { stopId, threadId, levels: 12 })
      if (gen !== version || Number(thread.value) !== threadId) return
      frames.replaceChildren()
      list.forEach((frame, i) => {
        const entry = button(i + '  ' + frame.name, null, () => inspect(frame, entry), 'frame')
        if (frame.path) entry.append(el('small', 'code', locationOf(frame)))
        frames.append(entry)
      })
      if (list.length) await inspect(list[0], frames.firstElementChild)
      else locals.append(el('small', '', 'No stack available.'))
    }
    thread.onchange = () => trace().catch((e) => notify(e.message, true))
    await trace()
  }
  return { refresh, follow }
}
