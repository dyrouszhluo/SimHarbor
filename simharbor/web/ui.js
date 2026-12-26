// All data from a project, device or tool goes through textContent or a text node.
const paths = {
  bell: 'M18 10a6 6 0 1 0-12 0q0 4-3 7h18q-3-3-3-7M10 20q2 3 4 0M12 2v2',
  box: 'M12 2 3 7v10l9 5 9-5V7zM3 7l9 5 9-5m-9 5v10M7.5 4.5l9 5',
  leaf: 'M3 12Q3 2 14 2H22L3 21ZM6 22L22 6V12Q22 22 12 22Z',
  terminal: 'm4 5 7 7-7 7m9 0h7',
  layers: 'm12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5',
  waves: 'M2 6q2 2 5 0 2-2 5 0t5 0 5 0M2 12q2 2 5 0 2-2 5 0t5 0 5 0M2 18q2 2 5 0 2-2 5 0t5 0 5 0',
  play: 'M5 4q0-1.8 1.7-1L20 11q1.6 1 0 2L6.7 21Q5 22 5 20Z',
  stop: 'M6 5H18Q19 5 19 6V18Q19 19 18 19H6Q5 19 5 18V6Q5 5 6 5Z',
  pause: 'M7 4h3v16H7zm7 0h3v16h-3z',
  restart: 'M4 10a8 8 0 1 1 1.2 7M4 4v6h6',
  test: 'M9 3h6M10 3v6L4 19q-1 2 1.4 2h13.2q2.4 0 1.4-2L14 9V3M7.7 13h8.6',
  phone: 'M8 2h8q3 0 3 3v14q0 3-3 3H8q-3 0-3-3V5q0-3 3-3ZM11 19h2',
  sun: 'M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.6 1.6m10.8 10.8L19 19M5 19l1.6-1.6M17.4 6.6 19 5',
  moon: 'M20.8 14.2A9 9 0 0 1 9.8 3.3a9 9 0 1 0 11 10.9Z',
  link: 'm10 7 2.8-2.8a5 5 0 0 1 7 7L17 14M7 10l-2.8 2.8a5 5 0 0 0 7 7L14 17m-5-2 6-6',
  right: 'm9 6 6 6-6 6',
  location: 'M19 10q0 5-7 12-7-7-7-12a7 7 0 1 1 14 0Zm-4.5 0a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0',
  shield: 'M12 2q4 3 8 3v6q0 7-8 11-8-4-8-11V5q4 0 8-3Zm-3 10 2 2 4-4',
  file: 'M14 3H6q-2 0-2 2v14q0 2 2 2h12q2 0 2-2V9Zm0 0v6h6M8 13h8m-8 4h6',
  expand: 'M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5',
  shrink: 'M9 4v5H4m16 0h-5V4m0 16v-5h5M4 15h5v5',
  camera: 'M9 4h6l2 3h3q2 0 2 2v9q0 2-2 2H4q-2 0-2-2V9q0-2 2-2h3zM16 13a4 4 0 1 1-8 0 4 4 0 1 1 8 0',
  video: 'M4 5h10q2 0 2 2v10q0 2-2 2H4q-2 0-2-2V7q0-2 2-2Zm12 6 6-4v10l-6-4',
  home: 'M3 11 12 3l9 8v8q0 2-2 2h-5v-7h-4v7H5q-2 0-2-2z',
  focus: 'M3 8V5q0-2 2-2h3m8 0h3q2 0 2 2v3m0 8v3q0 2-2 2h-3m-8 0H5q-2 0-2-2v-3M8 8h8v8H8z',
  pulse: 'M2 12h5l3-9 4 18 3-9h5',
  refresh: 'M4 10a8 8 0 0 1 14-3l2 3m0-6v6h-6M20 14a8 8 0 0 1-14 3l-2-3m0 6v-6h6',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6',
  text: 'M4 8V5h16v3M12 5v14m-4 0h8',
  tap: 'm5 4 15 6-6 2-3 7zM14 13l6 7',
  pic: 'M4 3h16q1 0 1 1v16q0 1-1 1H4q-1 0-1-1V4q0-1 1-1Zm-1 14 6-6 5 5 3-3 4 4M17 8a1.6 1.6 0 1 1-3.2 0 1.6 1.6 0 1 1 3.2 0',
  copy: 'M10 8h9q2 0 2 2v9q0 2-2 2h-9q-2 0-2-2v-9q0-2 2-2ZM4 16l-1-1V5q0-2 2-2h10l1 1',
  check: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM8 12l3 3 5-6',
  alert: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 7v6m0 3v.5',
  close: 'm6 6 12 12M18 6 6 18',
  code: 'M8 6l-6 6 6 6m8 0 6-6-6-6M14 4l-4 16',
  down: 'M12 3v14m-5-5 5 5 5-5m-12 9h14',
  next: 'M4 14a8 8 0 0 1 16 0m-4-3 4 4 3-5M11 19h2',
  out: 'M12 20V5M7 10l5-5 5 5',
  clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 7v6l3 2',
  target: 'M19 12a7 7 0 1 1-14 0 7 7 0 1 1 14 0ZM12 2v5m0 10v5M2 12h5m10 0h5',
  build: 'm3 6 3-3 15 15-3 3zM17 8l4-4M3 21l7-7M14 7l3-3 3 3-3 3',
  spark: 'm10 4 2.5 7 6.5 2-6.5 2L10 22l-2.5-7L1 13l6.5-2zM19 2v6m-3-3h6',
  comment: 'M5 4h14q2 0 2 2v9q0 2-2 2h-8l-6 4v-4q-2 0-2-2V6q0-2 2-2ZM8 9h8m-8 4h5',
  eye: 'M2 12q10-16 20 0-10 16-20 0ZM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
}
export const $ = (id) => document.getElementById(id)
export function el(tag, cls, ...children) {
  const node = document.createElement(tag)
  if (cls) node.className = cls
  node.append(...children.filter((c) => c != null))
  return node
}
export function icon(name) {
  const ns = 'http://www.w3.org/2000/svg'
  const svg = document.createElementNS(ns, 'svg')
  svg.setAttribute('viewBox', '0 0 24 24')
  svg.setAttribute('aria-hidden', 'true')
  const path = document.createElementNS(ns, 'path')
  if (['play', 'stop', 'pause'].includes(name)) path.setAttribute('fill', 'currentColor')
  if (name === 'leaf') {
    path.setAttribute('fill', 'currentColor')
    path.setAttribute('stroke', 'none')
  }
  path.setAttribute('d', paths[name] || paths.box)
  svg.append(path)
  return svg
}
document.querySelectorAll('[data-icon]').forEach((i) => i.replaceWith(icon(i.dataset.icon)))
export const row = (...items) => el('div', 'row', ...items)
export const pair = (name, value) =>
  el('div', 'pair', el('span', '', name), el('code', '', String(value ?? '—')))
export const part = (title, ...items) => el('section', '', el('h2', '', title), ...items)
export const empty = (message, symbol = 'layers') => el('div', 'empty', icon(symbol), el('p', '', message))
export const duration = (ms) =>
  ms == null ? '' : ms < 1000 ? Math.round(ms) + ' ms' : (ms / 1000).toFixed(1) + ' s'
export const badge = (value) => el('span', 'badge ' + value, value)
export const active = (id, name, value) =>
  $(id)
    .querySelectorAll('[data-' + name + ']')
    .forEach((b) => {
      b.classList.toggle('active', b.dataset[name] === value)
      b.setAttribute('aria-pressed', b.dataset[name] === value ? 'true' : 'false')
    })
export function button(text, symbol, fn, cls = 'border') {
  const node = el('button', cls, symbol && icon(symbol), text)
  node.type = 'button'
  node.onclick = async (event) => {
    try {
      await fn(event)
    } catch (error) {
      notify(error.message, true)
    }
  }
  return node
}
export function select(items, value) {
  const node = el('select')
  for (const item of items) node.append(new Option(item, item))
  if (value != null && items.includes(value)) node.value = value
  return node
}
export function field(placeholder, value = '', type = 'text') {
  const node = el('input')
  Object.assign(node, { placeholder, value, type, autocomplete: 'off', spellcheck: false })
  return node
}
export function modal(title, ...children) {
  const dialog = $('dialog')
  const close = button('', 'close', () => dialog.close(), 'icon')
  close.setAttribute('aria-label', 'Close')
  const note = el('div')
  note.id = 'dialog-note'
  note.hidden = true
  note.setAttribute('role', 'status')
  $('dialog-body').replaceChildren(el('div', 'heading', el('strong', '', title), close), note, ...children)
  if (!dialog.open) dialog.showModal()
  return dialog
}
$('dialog').addEventListener('close', () => {
  if (!$('dialog').open) $('dialog-body').replaceChildren()
})
$('dialog').addEventListener('click', (event) => {
  if (event.target !== $('dialog')) return
  const rect = event.target.getBoundingClientRect()
  if (
    event.clientX < rect.left ||
    event.clientX > rect.right ||
    event.clientY < rect.top ||
    event.clientY > rect.bottom
  )
    event.target.close()
})
export function promptFor(title, controls, ok, callback, description = '') {
  const form = el('form', 'form')
  const entries = Object.entries(controls)
  if (description) form.append(el('p', '', description))
  for (const [label, control] of entries) form.append(el('label', '', label, control))
  const submit = el('button', 'primary', ok)
  form.append(
    el(
      'div',
      'dialog-actions',
      button('Cancel', null, () => dialog.close()),
      submit,
    ),
  )
  const dialog = modal(title, form)
  form.onsubmit = async (event) => {
    event.preventDefault()
    const values = entries.map(([, node]) => node.value)
    dialog.close()
    try {
      await callback(...values)
    } catch (error) {
      notify(error.message, true)
    }
  }
  entries[0][1].focus()
}
let timer
export function notify(message, error = false) {
  const toast = $('dialog').open && $('dialog-note') ? $('dialog-note') : $('toast')
  if (toast !== $('toast')) $('toast').hidden = true
  toast.textContent = message
  toast.classList.toggle('error', error)
  toast.hidden = false
  clearTimeout(timer)
  timer = setTimeout(() => (toast.hidden = true), error ? 6000 : 3200)
}
export async function copy(text) {
  await navigator.clipboard.writeText(text)
  notify('Copied to clipboard')
}

const key = 'simharbor.session'
let token = location.hash.slice(1)
if (token) {
  history.replaceState(null, '', '/')
  sessionStorage.setItem(key, token)
} else token = sessionStorage.getItem(key)
export async function request(path, options = {}) {
  if (!token) throw Error('Open the private link printed by harbor serve.')
  const response = await fetch(path, {
    ...options,
    cache: 'no-store',
    credentials: 'omit',
    redirect: 'error',
    headers: { Authorization: 'Bearer ' + token, ...(options.headers || {}) },
  })
  if (response.ok && response.headers.has('ETag') && path.startsWith('/local/') && path.endsWith('.mp4')) {
    return { blob: await response.blob(), sha256: response.headers.get('ETag').replaceAll('"', '') }
  }
  if (response.ok && /^(image\/|video\/mp4)/.test(response.headers.get('content-type'))) return response.blob()
  const result = await response.json()
  if (!result.ok) throw Object.assign(Error(result.error.message), result.error)
  return result.data
}
export const image = (path) => request(path)
export function call(op, args = {}, requestId) {
  return request('/v1/call', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ op, args, requestId }),
  })
}
export async function showImage(path, title, download) {
  const url = URL.createObjectURL(await image(path))
  const img = el('img')
  img.src = url
  img.alt = title
  const save = button(
    'Save PNG',
    'down',
    () => {
      const a = el('a')
      a.href = url
      a.download = download
      a.click()
    },
    'primary',
  )
  const dialog = modal(title, img, el('div', 'dialog-actions', save))
  dialog.addEventListener('close', () => URL.revokeObjectURL(url), { once: true })
}
