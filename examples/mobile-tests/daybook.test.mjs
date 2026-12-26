import assert from 'node:assert/strict'
import test from 'node:test'

test('Daybook opens the editor and returns home without saving', async () => {
  const url = process.env.SIMHARBOR_APPIUM_URL
  const caps = JSON.parse(process.env.SIMHARBOR_CAPABILITIES)
  assert.equal(caps['appium:appPackage'], 'dev.example.daybook')
  assert.equal(caps['appium:automationName'], 'UiAutomator2')

  async function request(method, route, payload) {
    const response = await fetch(url + route, {
      method,
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(payload)
    })
    const { value } = await response.json()
    assert.ok(response.ok, value?.message || 'WebDriver request failed')
    return value
  }

  const { sessionId } = await request('POST', '/session', {
    capabilities: { alwaysMatch: caps, firstMatch: [{}] }
  })
  const session = '/session/' + sessionId
  async function visible(label) {
    const element = await request('POST', session + '/element', {
      using: 'xpath',
      value: `//*[@text="${label}" or @content-desc="${label}"]`
    })
    const id = element['element-6066-11e4-a52e-4f735466cecf']
    assert.ok(id, label)
    const route = session + '/element/' + encodeURIComponent(id)
    assert.equal(await request('GET', route + '/displayed'), true, label)
    return route
  }

  try {
    await request('POST', session + '/timeouts', { implicit: 15000 })
    await visible('Recent expenses')
    await request('POST', await visible('Add expense') + '/click', {})
    await visible('Save expense')
    await request('POST', await visible('Back') + '/click', {})
    await visible('Recent expenses')
    await visible('Add expense')
  } finally {
    await request('DELETE', session)
  }
})
