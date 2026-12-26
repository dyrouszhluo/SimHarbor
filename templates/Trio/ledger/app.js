// Daybook is a self-contained demonstration. Monetary values use integer cents.
'use strict'
const root = document.getElementById('app')
const storageKey = 'daybook.entries.v1'
const seed = [
  { category: 0, cents: 2480, title: 'Garden Café' },
  { category: 1, cents: 5120, title: 'Fresh Market' },
  { category: 2, cents: 820, title: 'Metro' }
]
const category = [
  { name: 'Food', icon: 'cup', color: '#ee9b63', tint: '#ffeadb', ink: '#9b4f1c' },
  { name: 'Shopping', icon: 'bag', color: '#639b88', tint: '#dceee5', ink: '#22614d' },
  { name: 'Travel', icon: 'train', color: '#9d8bce', tint: '#ebe5fa', ink: '#62508d' }
]
const paths = {
  plus: 'M12 5v14M5 12h14',
  list: 'M8 6h12M8 12h12M8 18h12M4 6h.1M4 12h.1M4 18h.1',
  back: 'M20 12H4m7-7-7 7 7 7',
  cup: 'M4 9h13v6a5 5 0 0 1-5 5H9a5 5 0 0 1-5-5zM17 10h2a3 3 0 0 1 0 6h-2M8 6V3m5 3V3',
  train: 'M5 8h14M5 13h14M8 16h.1M16 16h.1M9 19l-3 3m9-3 3 3M12 8v5M9 3h6q4 0 4 4v8q0 4-4 4H9q-4 0-4-4V7q0-4 4-4Z',
  bag: 'M6 7h12l2 13H4ZM9 10V6a3 3 0 0 1 6 0v4',
  erase: 'M9 5h12v14H9l-7-7zm3 5 5 5m0-5-5 5',
  wallet: 'M20 9V7H5a2 2 0 0 1 0-4h12v4M3 5v13a2 2 0 0 0 2 2h15v-5m1-5h-5a3 3 0 0 0 0 6h5Zm-5 3h.2',
  reset: 'M3 5v6h6M4 10a8 8 0 1 1 1 7',
  next: 'm9 6 6 6-6 6'
}
const icon = (id, size = 22) => '<svg aria-hidden="true" width="' + size + '" height="' + size +
  '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="' + paths[id] + '"/></svg>'
const mark = '<svg aria-hidden="true" viewBox="0 0 40 40"><rect width="40" height="40" rx="13" fill="#143e36"/><path d="M9 15l11-6 11 6-11 6zM9 21l11 6 11-6M9 27l11 6 11-6" fill="none" stroke="#d2f67c" stroke-linejoin="round" stroke-linecap="round" stroke-width="2.4"/></svg>'
const art = '<svg class="terrain" viewBox="0 0 352 174" fill="none" aria-hidden="true">' +
  '<circle cx="293" cy="51" r="22" fill="#e6faac"/>' +
  '<path d="M176 164Q214 94 258 97T372 30V184H152" fill="#2e6e5b"/>' +
  '<path d="M130 180C194 159 202 87 245 87S311 133 391 43V180" fill="#528d70"/>' +
  '<path d="M125 187C207 160 209 121 273 120S326 66 370 76V185" fill="#83ba81"/>' +
  '<path d="M162 186C229 118 277 167 358 97V180" fill="#c4e987"/>' +
  '<path d="M222 180Q310 164 307 134T375 93M176 164Q203 153 216 117T283 100M194 114Q232 69 258 81" stroke="#e6faac" opacity=".6" stroke-width="1.3"/>' +
  '<path d="M233 47l6 3 5-5m-25 17 4 2 4-3" stroke="#dbeddb" stroke-linecap="round" stroke-width="1.7"/></svg>'
const amount = cents => '$' + (cents / 100).toFixed(2)
let stored = true
let entries = seed.slice()
let draft = '', choice = 0, undo = null
const limit = 1000
try {
  const data = localStorage.getItem(storageKey)
  if (data !== null) {
    const rows = JSON.parse(data)
    if (!Array.isArray(rows) || rows.length > limit || !rows.every(row =>
      row && Number.isInteger(row.category) && category[row.category] &&
      Number.isInteger(row.cents) && row.cents > 0 && row.cents <= 9999999 &&
      (row.title === undefined || seed.some(x => x.title === row.title)))) throw Error('Invalid data')
    entries = rows
  }
} catch (_) { stored = false }

function save() {
  if (!stored) return
  try { localStorage.setItem(storageKey, JSON.stringify(entries)) } catch (_) { stored = false }
}
let viewport
function fit() {
  const width = viewport?.width || window.visualViewport?.width || innerWidth
  const height = viewport?.height || window.visualViewport?.height || innerHeight
  const scale = Math.min(width / 390, height / 740)
  root.style.transform = 'translate(' + (width - 390 * scale) / 2 + 'px,' +
    (height - 740 * scale) / 2 + 'px) scale(' + scale + ')'
}
addEventListener('simharbor-viewport', event => {
  viewport = event.detail
  fit()
})
addEventListener('resize', fit)
if (window.visualViewport) visualViewport.addEventListener('resize', fit)
fit()
const total = () => entries.reduce((n, e) => n + e.cents, 0)
const badge = (idx, size = 22) => {
  const c = category[idx]
  return '<span class="icon" style="background:' + c.tint + ';color:' + c.ink + '">' + icon(c.icon, size) + '</span>'
}
const header = title => '<header><button class="round" data-action="home" aria-label="Back">' +
  icon('back') + '</button><h1>' + title + '</h1><span class="balance"></span></header>'
const action = (id, text, classes = 'primary', disabled = false) =>
  '<button class="' + classes + '" data-action="' + id + '"' + (disabled ? ' disabled' : '') + '>' + text + '</button>'
function draw(html) {
  root.innerHTML = html + (stored ? '' : '<div class="warning" role="alert">Storage unavailable · changes are temporary</div>')
  document.title = 'Ledger|' + total() + '|' + entries.length
}
function list(full) {
  if (!entries.length) return '<p class="empty">No expenses yet.<br>Add one to start tracking.</p>'
  return '<ul class="list' + (full ? ' full' : '') + '">' +
    entries.slice(0, full ? limit : 3).map((item, i) =>
      '<li><button class="item" data-action="detail-' + i + '">' + badge(item.category) +
      '<div><strong>' + (item.title || category[item.category].name) + '</strong><small>' +
      (item.title ? category[item.category].name : 'Personal expense') +
      '</small></div><strong class="price">' + amount(item.cents) + '</strong></button></li>').join('') + '</ul>'
}
function home() {
  const sum = total()
  const portions = category.map((_, i) => entries.reduce((n, e) => e.category === i ? n + e.cents : n, 0))
  draw('<header><div class="brand">' + mark + '__APP__</div><button class="round" data-action="history" aria-label="All expenses">' +
    icon('list') + '</button></header><section class="card">' + art +
    '<div class="label">' + icon('wallet', 17) + 'Total spent</div><div class="total' + (sum>=1000000 ? ' small' : '') + '">' +
    amount(sum) + '</div><span class="count"><i class="dot"></i>' + entries.length +
    (entries.length === 1 ? ' expense' : ' expenses') + '</span></section>' +
    '<section class="overview"><div class="line"><h2>Breakdown</h2><span class="muted">By category</span></div>' +
    '<div class="track" aria-hidden="true">' + (sum ? category.map((c,i) => portions[i] ?
      '<span style="background:' + c.color + ';flex:' + portions[i] + '"></span>' : '').join('') :
      '<span style="flex:1;background:#d5ded6"></span>') + '</div><div class="spread">' +
    category.map((c,i) => '<div class="key"><i class="dot" style="color:' + c.color + '"></i>' +
      c.name + ' <strong>' + (sum ? Math.round(portions[i] * 100 / sum) : 0) + '%</strong></div>').join('') + '</div></section>' +
    '<div class="line"><h2>Recent expenses</h2>' + action('history', 'See all' + icon('next',16),'textlink') +
    '</div>' + list(false) +
    '<footer class="actions">' + action('add',icon('plus',24) + 'Add expense','primary',entries.length >= limit) + '</footer>' +
    (undo ? '<div class="toast line" role="status">Expense removed' + action('undo','Undo','') + '</div>' : ''))
}
function editor() {
  draw(header('Add expense') + '<div class="muted amount-label">Amount</div><div class="amount"><span class="currency">$</span>' +
    '<span id="amount" aria-live="polite">' + (draft || '0') + '</span></div><h2>Category</h2>' +
    '<div class="category-list">' + category.map((c,i) => '<button aria-pressed="' + (choice === i) +
      '" data-action="category-' + i + '">' + icon(c.icon, 24) + c.name + '</button>').join('') +
    '</div><div class="pad">' + '123456789.0'.split('').map(n => action('key-' + n,n,'')).join('') +
    '<button aria-label="Backspace" data-action="backspace">' + icon('erase',26) + '</button></div>' +
    '<footer class="actions">' + action('save', 'Save expense', 'primary', !Number(draft)) + '</footer>')
}
function detail(index) {
  const item = entries[index]
  draw(header('Expense details') + '<div class="detail">' + badge(item.category, 37) +
    '<h1>' + (item.title || category[item.category].name) + '</h1><div class="total">' +
    amount(item.cents) + '</div><p class="muted">' + category[item.category].name + '</p></div>' +
    '<footer class="actions">' + action('remove-' + index, 'Remove expense', 'outline danger') + action('home','Done') + '</footer>')
}
root.addEventListener('click', e => {
  const button = e.target.closest('button[data-action]')
  if (!button || button.disabled) return
  const [op, value] = button.dataset.action.split('-')
  if (op !== 'undo') undo = null
  switch (op) {
    case 'home': home(); break
    case 'history':
      draw(header('All expenses') + '<div class="line"><h2>' + amount(total()) + '</h2><small>' +
        entries.length + ' of ' + limit + ' entries</small></div>' + list(true) +
        '<footer class="actions">' + action('reset','Restore sample data','outline') + '</footer>')
      break
    case 'add': choice = 0; draft = ''; editor(); break
    case 'category': choice = Number(value); editor(); break
    case 'key':
    case 'backspace': {
      const next = op === 'backspace' ? draft.slice(0,-1) :
        (value === '.' && !draft ? '0.' : draft === '0' && value !== '.' ? value : draft + value)
      if (!/^\d{0,5}(\.\d{0,2})?$/.test(next)) return
      draft = next
      root.querySelector('#amount').textContent = draft || '0'
      root.querySelector('[data-action="save"]').disabled = !Number(draft)
      break
    }
    case 'save':
      if (!Number(draft) || entries.length >= limit) return
      entries.unshift({category: choice, cents: Math.round(Number(draft) * 100)})
      draft = ''
      save(); home(); break
    case 'detail': detail(Number(value)); break
    case 'remove':
      undo = { index:Number(value), item:entries.splice(Number(value),1)[0] }
      save(); home(); break
    case 'undo':
      if (undo) entries.splice(undo.index,0,undo.item)
      undo = null; save(); home(); break
    case 'reset':
      draw(header('Restore sample data') + '<section class="detail"><h1>Replace all expenses?</h1>' +
        '<p class="hint">This will remove your local entries and<br>restore the three original examples.</p></section>' +
        '<footer class="actions">' + action('confirm','Restore examples','outline danger') + action('home','Cancel') + '</footer>')
      break
    case 'confirm':
      if (!stored) {
        try { localStorage.removeItem(storageKey); stored = true } catch (_) {}
      }
      entries = seed.slice(); save(); home(); break
  }
})
home()
