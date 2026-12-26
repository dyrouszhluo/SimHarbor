import { $, call, image, el, button, modal, notify, copy, part } from './ui.js'

function preview(blob, at) {
  const url = URL.createObjectURL(blob)
  const screen = el('img')
  screen.src = url
  screen.alt = 'Frozen review frame'
  const mark = el('div', 'pin')
  const panel = el('div', 'frozen', screen, mark)
  const move = (point) => {
    mark.hidden = !point
    if (!point) return
    mark.style.left = point.x * 100 + '%'
    mark.style.top = point.y * 100 + '%'
  }
  move(at)
  $('dialog').addEventListener('close', () => URL.revokeObjectURL(url), { once: true })
  return { panel, move }
}

async function show(record, sandbox) {
  const { panel } = preview(await image(record.image), record.note)
  const selector = record.note.element?.id || record.note.element?.label || 'Screen coordinate'
  const link = './harbor task ' + sandbox + ' path/to/task.json --review ' + record.id
  modal(
    'Review note',
    panel,
    el('p', 'notice', record.note.text),
    el('p', 'code', selector),
    el(
      'div',
      'dialog-actions',
      button('Copy ID', 'copy', () => copy(record.id)),
      button('Copy task command', 'terminal', () => copy(link), 'primary'),
    ),
  )
}

export async function annotate(current, perform, refresh) {
  if (!current.info?.capabilities['review.freeze']) return notify('Launch a review-enabled app first.', true)
  const snapshot = await perform('review.freeze', {}, 'Freezing the screen')
  if (!snapshot) return
  const { panel, move } = preview(await image(snapshot.image))
  let point = null
  const text = el('textarea')
  text.placeholder = 'What happened? What should change?'
  text.maxLength = 1200
  text.rows = 3
  const submit = button(
    'Save note',
    'check',
    async () => {
      submit.disabled = true
      const record = await call(
        'review.annotate',
        { id: snapshot.id, text: text.value, ...point },
        'note-' + snapshot.id,
      )
      $('dialog').close()
      notify('Saved a review note for this build.')
      refresh()
      await show(record, current.info.sandbox.name)
    },
    'primary',
  )
  const update = () => (submit.disabled = !point || !text.value.trim())
  text.oninput = update
  panel.classList.add('interactive')
  panel.onclick = (event) => {
    const r = panel.getBoundingClientRect()
    point = { x: (event.clientX - r.left) / r.width, y: (event.clientY - r.top) / r.height }
    move(point)
    update()
    text.focus()
  }
  update()
  modal(
    'Add review note',
    el('p', '', 'Pick a point on the frozen screen and describe the issue.'),
    panel,
    el('label', '', text),
    el(
      'div',
      'dialog-actions',
      button('Cancel', null, () => $('dialog').close()),
      submit,
    ),
  )
}

export function notes(records, sandbox) {
  const list = part('Review notes')
  for (const record of records) {
    const label = record.note.element?.id || 'Screen note'
    const control = button(label, 'comment', () => show(record, sandbox), 'action')
    list.append(control, el('p', '', record.note.text))
  }
  return list
}
