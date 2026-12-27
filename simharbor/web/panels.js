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
  showImage,
  copy,
  duration,
  row,
  part,
  pair,
  empty,
  badge,
} from './ui.js'
import { notes } from './review.js'
import { debugPanel } from './debug.js'
import { touchRig } from './touchrig.js'

export function panels(current, perform, reconnect) {
  const rig = touchRig(current, reconnect)
  const debuggerUI = debugPanel(current, perform)
  let tree = null,
    sequence = 0,
    activeTask,
    agentVersion
  function open(tab, load = true) {
    current.tab = tab
    active('tabs', 'tab', tab)
    for (const name of ['inspect', 'agent', 'debug', 'logs']) $(name).hidden = name !== tab
    $('highlight').hidden = true
    if (load) refresh()
  }
  async function refresh() {
    if (!current.info) return
    const request = ++sequence
    if (current.tab === 'inspect' && current.mode === 'touchrig') return rig.open()
    const panel =
      current.tab === 'inspect'
        ? current.mode === 'elements'
          ? 'nodes'
          : 'runtime'
        : current.tab === 'logs'
          ? 'log-list'
          : current.tab
    const target = $(panel)
    const latest = () => request === sequence
    if (!target.childElementCount) target.append(empty('Reading from the simulator…', 'clock'))
    try {
      if (panel === 'debug') return await debuggerUI.refresh()
      if (panel === 'agent') return await agent(latest)
      if (panel === 'log-list') return await logs(latest)
      if (current.info.debug?.state === 'stopped') {
        target.replaceChildren(empty('Paused in LLDB. Continue from Debug to inspect the app.', 'pause'))
        return
      }
      if (!current.info.sandbox.installed?.pid) {
        tree = null
        target.replaceChildren(empty('Launch an app to inspect it.', 'phone'))
        return
      }
      if (panel === 'nodes') {
        const snapshot = await call('ui.tree')
        if (latest()) {
          tree = snapshot
          renderTree()
        }
      } else await runtime(latest)
    } catch (error) {
      if (!latest() || error.code === 'BUSY') return
      if (panel === 'nodes') {
        tree = null
        $('count').textContent = 'No elements'
      }
      const message =
        error.code === 'APP_NOT_FOREGROUND'
          ? 'Bring the app to the foreground to inspect its elements.'
          : error.message
      target.replaceChildren(empty(message, 'alert'), button('Try again', 'refresh', refresh, 'border full'))
      if (panel === 'agent') agentVersion = null
    }
  }
  function highlight(element) {
    const box = $('highlight')
    if (!tree || !element?.frame) {
      box.hidden = true
      return
    }
    const [x, y, w, h] = element.frame,
      [left, top, width, height] = tree.screen
    Object.assign(box.style, {
      left: (100 * (x - left)) / width + '%',
      top: (100 * (y - top)) / height + '%',
      width: (100 * w) / width + '%',
      height: (100 * h) / height + '%',
    })
    box.hidden = false
  }
  function inspect(element, selector, name) {
    const info = el(
      'div',
      '',
      pair('Type', element.role),
      pair('Identifier', element.id || '—'),
      pair('Label', element.label || '—'),
      pair('Enabled', element.enabled ? 'Yes' : 'No'),
      pair('Frame', element.frame.map((x) => x.toFixed(0)).join('  ')),
    )
    if (element.value) info.append(pair('Value', element.value))
    const actions = el(
      'div',
      'dialog-actions',
      button('Copy selector', 'copy', () => copy(JSON.stringify(selector))),
    )
    if (element.enabled && ['Button', 'Switch', 'Cell', 'Link'].includes(element.role))
      actions.append(
        button(
          'Tap',
          'tap',
          () => {
            $('dialog').close()
            perform('ui.tap', selector, 'Tapping')
          },
          'primary',
        ),
      )
    const dialog = modal(name, info, actions)
    highlight(element)
    dialog.addEventListener('close', () => highlight(null), { once: true })
  }
  function renderTree() {
    if (!tree) return
    highlight(null)
    const query = $('query').value.trim().toLowerCase()
    const named = $('named').checked
    const rows = tree.nodes.filter(
      (n) =>
        n.role !== 'Application' &&
        (n.id || n.label) &&
        (!named || n.id) &&
        [n.label, n.id, n.role, n.value].some((v) => v?.toLowerCase().includes(query)),
    )
    $('count').textContent =
      rows.length + (tree.truncated ? '+' : '') + (rows.length === 1 ? ' element' : ' elements')
    const panel = $('nodes')
    panel.replaceChildren()
    if (!rows.length) panel.append(empty('No matching elements.'))
    for (const node of rows) {
      const action = ['Button', 'Switch', 'Link', 'Cell', 'Key'].includes(node.role)
      const fieldType = ['TextField', 'SearchField', 'TextView'].includes(node.role)
      const selector = node.id ? { target: node.id } : { label: node.label }
      const name = node.label || node.id || node.role
      const kind = action ? 'tap' : node.role === 'Image' ? 'pic' : fieldType ? 'code' : 'text'
      const meta = el('span', 'meta', el('span', 'truncate', name))
      if (node.id && node.id !== name) meta.append(el('small', 'truncate', node.id))
      const control = button(
        '',
        null,
        () => {
          if (fieldType) {
            const input = field('Text to type')
            input.required = true
            promptFor('Type into field', { [name]: input }, 'Type', (text) =>
              perform('ui.type', { ...selector, text }, 'Typing'),
            )
          } else if (action && node.enabled) perform('ui.tap', selector, 'Tapping')
          else inspect(node, selector, name)
        },
        'node',
      )
      control.title = action ? 'Tap ' + name : fieldType ? 'Type into ' + name : 'Inspect ' + name
      control.append(el('span', 'symbol ' + kind, icon(kind)), meta, el('span', 'role', node.role))
      control.onmouseenter = control.onfocus = () => highlight(node)
      control.onmouseleave = control.onblur = () => highlight(null)
      panel.append(control)
    }
  }

  async function runtime(latest) {
    const target = $('runtime'),
      channels = current.info.plugins
    const sections = []
    if (channels.runtime) {
      const state = await call('runtime.inspect')
      const storage = Object.entries(state.storage).map(([key, value]) => pair(key, value))
      sections.push(
        part(
          'App state',
          pair('Route', state.route),
          pair('Login', state.login.alias || state.login.status),
          ...storage,
        ),
      )
      const endpoints = part('Network mocks')
      for (const [endpoint, status] of Object.entries(state.network)) {
        const options = select(['clear', 'success', 'http-500', 'timeout'], status.outcome || 'clear')
        options.setAttribute('aria-label', endpoint + ' outcome')
        options.onchange = () =>
          perform(
            'runtime.mock',
            { endpoint, outcome: options.value },
            'Setting mock',
            'Network outcome updated',
          )
        endpoints.append(pair(endpoint, status.hits + ' hits · ' + status.misses + ' misses'), options)
      }
      if (Object.keys(state.network).length) sections.push(endpoints)
      const actions = part('Registered actions')
      for (const name of state.actions) {
        const argumentsUI = Object.entries(state.actionSpecs?.[name] || {}).map(([key, values]) => {
          const input = select(values)
          return [key, el('label', '', key, input), input]
        })
        const apply = button(name, 'play', () => {
          const args = Object.fromEntries(argumentsUI.map(([key, , value]) => [key, value.value]))
          return perform('runtime.perform', { name, args }, 'Calling ' + name)
        })
        actions.append(row(...argumentsUI.map(([, label]) => label), apply))
      }
      actions.append(
        button(
          'Reset app fixtures',
          'restart',
          () => perform('runtime.reset', {}, 'Resetting fixtures'),
          'border full',
        ),
      )
      sections.push(actions)
    }
    if (channels.gatt) {
      const snapshot = await call('gatt', { action: 'inspect' })
      const ble = part('Virtual Bluetooth', pair('State', snapshot.state))
      const next = { idle: 'advertise', advertising: 'scan', scanned: 'connect', connected: 'disconnect' }[
        snapshot.state
      ]
      const use = (action, params = {}) => perform('gatt', { action, params }, 'Bluetooth · ' + action)
      if (next)
        ble.append(
          row(
            button(next, 'play', () => use(next)),
            button('Reset', 'restart', () => use('reset')),
          ),
        )
      for (const [key, c] of Object.entries(snapshot.characteristics)) {
        ble.append(pair(c.name + ' · ' + key, c.value))
        if (snapshot.state === 'connected') {
          const actions = el('div', 'grid')
          for (const op of c.properties) {
            const action = op === 'notify' && !c.subscribed ? 'subscribe' : op
            const invoke = () => {
              if (!['write', 'notify'].includes(action)) return use(action, { characteristic: key })
              const value = field('0 – 255', c.value, 'number')
              Object.assign(value, { min: 0, max: 255, required: true })
              promptFor('Virtual Bluetooth', { 'Byte value': value }, action, (v) =>
                use(action, { characteristic: key, value: Number(v) }),
              )
            }
            actions.append(button(action, null, invoke))
          }
          ble.append(actions)
        }
      }
      sections.push(ble)
    }
    if (!sections.length)
      sections.push(
        empty('Enable TouchRig in your app’s Debug build to see registered actions and mocks.', 'pulse'),
      )
    if (latest()) target.replaceChildren(...sections)
  }

  async function agent(latest) {
    const target = $('agent'),
      info = current.info
    const reviews = info.capabilities['review.list'] ? (await call('review.list', { limit: 8 })).reviews : []
    if (!latest()) return
    const noteKey = reviews.map((r) => r.id).join(':')
    if (!info.capabilities['agent.context']) {
      if (agentVersion === 'unassigned' + noteKey) return
      const cmd =
        info.sourceMode === 'copy'
          ? './harbor task ' + info.sandbox.name + ' path/to/task.json'
          : './harbor exercise repair'
      target.replaceChildren(
        part(
          'Agent task',
          el('h3', '', 'No task assigned'),
          el(
            'p',
            '',
            info.sourceMode === 'copy'
              ? 'Assign the editable files and acceptance steps on the Mac.'
              : 'Tasks use a separate source copy. Try a new sandbox with the built-in persistence exercise.',
          ),
          el('pre', '', cmd),
          button('Copy command', 'copy', () => copy(cmd), 'border full'),
        ),
        part(
          'Agent access',
          pair('Protocol', info.protocol),
          pair('Operations', Object.keys(info.capabilities).length),
          el('p', '', info.scopes.join(' · ')),
          button('Connect agent', 'terminal', () => $('connect').click(), 'border full'),
        ),
      )
      if (reviews.length) target.prepend(notes(reviews, info.sandbox.name))
      agentVersion = 'unassigned' + noteKey
      return
    }
    const data = await call('agent.context')
    const version = [data.taskId, data.attempts, data.phase, data.edits, noteKey].join(':')
    if (!latest() || version === agentVersion) return
    activeTask = data
    agentVersion = version
    const heading = el('h2', '', 'Agent task', el('span', 'stretch'), badge(data.phase))
    const intro = el(
      'section',
      '',
      heading,
      el('h3', '', data.goal),
      el('p', '', data.next),
      pair('Attempts', data.attempts + ' / ' + (data.attempts + data.remaining)),
      pair('Source edits', data.edits),
      pair('Frozen spec', data.frozenDigest.slice(0, 12)),
    )
    if (
      data.remaining &&
      !['verified', 'exhausted', 'verifying'].includes(data.phase) &&
      info.capabilities['agent.verify']
    ) {
      intro.append(
        button('Verify changes', 'check', () => perform('agent.verify', {}, 'Verifying task'), 'primary full'),
      )
    }
    if (info.capabilities['agent.diff'] && data.edits)
      intro.append(
        button(
          'Review patch',
          'code',
          async () => {
            const changes = await call('agent.diff')
            const text = el('pre', '', changes.patch)
            let next = changes.next
            const more = button('Load more', 'down', async () => {
              more.disabled = true
              try {
                const page = await call('agent.diff', next)
                text.append(document.createTextNode(page.patch))
                next = page.next
                more.hidden = !next
              } finally {
                more.disabled = false
              }
            })
            more.hidden = !next
            modal(
              'Source patch',
              text,
              more,
              el(
                'p',
                '',
                'Export the patch with harbor export or copy the verified project with harbor deliver.',
              ),
            )
          },
          'border full',
        ),
      )
    target.replaceChildren(intro)
    if (reviews.length) target.append(notes(reviews, info.sandbox.name))
    if (data.lessons.length)
      target.append(
        part(
          'Verified prior repairs',
          ...data.lessons.map((lesson) => pair(lesson.path, lesson.verifiedRepairs + ' fixes')),
        ),
      )
    if (data.last?.failure) {
      const failure = data.last.failure
      const details = part('Latest failure', el('p', 'notice', failure.message), el('code', '', failure.code))
      if (failure.expected)
        details.append(
          el('pre', '', JSON.stringify({ expected: failure.expected, actual: failure.actual }, null, 2)),
        )
      if (failure.diagnostics) details.append(el('pre', '', failure.diagnostics.join('\n')))
      target.append(details)
    }
    for (const attempt of [...(data.history || [])].reverse()) {
      const head = el('h2', '', 'Attempt ' + attempt.sequence, el('span', 'stretch'), badge(attempt.status))
      const block = el('section', '', head, pair('Elapsed', duration(attempt.durationMs)))
      if (attempt.failure?.code) {
        block.append(
          el(
            'p',
            'notice',
            attempt.failure.step
              ? 'Step ' + attempt.failure.step + ' · ' + attempt.failure.operation
              : attempt.failure.code,
          ),
        )
        if (attempt.failure.expected && attempt.sequence !== data.attempts) {
          block.append(
            el(
              'pre',
              '',
              JSON.stringify({ expected: attempt.failure.expected, actual: attempt.failure.actual }, null, 2),
            ),
          )
        }
      }
      if (attempt.status === 'verified') block.append(pair('Assertions passed', attempt.assertions))
      if (attempt.sequence === data.attempts && data.last.regressionCleared)
        block.append(el('div', 'check', icon('check'), 'Regression reproduced and cleared'))
      for (const { round, scenario: name, image: path } of attempt.proofs) {
        const title = name + ' · run ' + round
        block.append(button(title, 'pic', () => showImage(path, title, name + '.png'), 'action'))
      }
      target.append(block)
    }
    const tests = part('Acceptance checks')
    for (const check of activeTask.checks) tests.append(pair(check.name, check.assertions.length + ' per run'))
    target.append(tests)
  }
  async function logs(latest) {
    active('log-mode', 'log', current.log)
    const result = await call(current.log)
    if (!latest()) return
    const list = $('log-list')
    if (current.log === 'app.status') {
      const info = part('App process', pair('State', result.state))
      if (result.pid) info.append(pair('PID', result.pid))
      if (result.diagnosis) {
        const { message, crash } = result.diagnosis
        info.append(el('p', 'notice', message))
        if (crash) {
          info.append(pair('Signal', crash.signal), pair('Symbols', crash.symbolication))
          for (const frame of crash.frames) info.append(el('code', '', frame.file + ':' + frame.line))
        }
      }
      list.replaceChildren(info)
    } else if (result.events) {
      const events = result.events.reverse().map((ev) => {
        const ok = ev.outcome === 'ok',
          pending = ev.outcome === 'pending'
        const status = el(
          'span',
          ok ? 'good-text' : pending ? '' : 'bad-text',
          icon(ok ? 'check' : pending ? 'clock' : 'alert'),
        )
        const time = new Date(ev.created).toLocaleTimeString([], { hour12: false })
        return el(
          'div',
          'event',
          status,
          el('div', '', el('code', '', ev.op), el('small', '', time + (ok ? '' : ' · ' + ev.outcome))),
          el('small', '', duration(ev.durationMs)),
        )
      })
      list.replaceChildren(...(events.length ? events : [empty('No actions recorded yet.', 'clock')]))
    } else {
      const pinned = list.scrollTop + list.clientHeight >= list.scrollHeight - 15
      list.replaceChildren(
        result.lines?.length ? el('pre', '', result.lines.join('\n')) : empty('No recent output.', 'file'),
      )
      if (pinned) list.scrollTop = list.scrollHeight
    }
  }
  $('tabs')
    .querySelectorAll('button')
    .forEach((b) => (b.onclick = () => open(b.dataset.tab)))
  $('inspect-mode')
    .querySelectorAll('button')
    .forEach(
      (b) =>
        (b.onclick = () => {
          current.mode = b.dataset.mode
          active('inspect-mode', 'mode', current.mode)
          $('elements').hidden = current.mode !== 'elements'
          $('runtime').hidden = current.mode !== 'runtime'
          $('touchrig').hidden = current.mode !== 'touchrig'
          highlight(null)
          refresh()
        }),
    )
  $('log-mode')
    .querySelectorAll('button')
    .forEach(
      (b) =>
        (b.onclick = () => {
          current.log = b.dataset.log
          refresh()
        }),
    )
  $('refresh').onclick = () => (current.mode === 'touchrig' ? rig.refresh() : refresh())
  $('reload').onclick = refresh
  $('query').oninput = $('named').onchange = renderTree
  return { refresh, open, configureRig: rig.configure, followDebug: debuggerUI.follow }
}
