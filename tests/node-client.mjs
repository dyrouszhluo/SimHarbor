import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { test } from 'node:test'
import { HarborClient, HarborError } from '../clients/node/index.mjs'

test('the SDK accepts only a pinned loopback URL and bounded evidence paths', () => {
  for (const source of [
    'https://127.0.0.1:3010/#secret',
    'http://127.0.0.1.example.com:3020/#secret',
    'http://x:3030/',
    'http://127.0.0.1:3010/other',
  ])
    assert.throws(() => new HarborClient(source))
  const client = new HarborClient('http://127.0.0.1:3010/#secret')
  assert.throws(() => client.evidence('/v1/proof/1/1-../out'))
  assert(!JSON.stringify(client).includes('secret'))
})

test('requests include auth, preserve request keys, surface failures and return image bytes', async () => {
  const received = []
  const server = createServer(async (req, res) => {
    if (req.headers.authorization !== 'Bearer secret') {
      res.writeHead(401, { 'Content-Type': 'application/json' })
      return res.end(JSON.stringify({ ok: false, error: { code: 'AUTH_REQUIRED', message: 'Denied' } }))
    }
    if (req.url === '/v1/frame.jpg') {
      res.writeHead(200, { 'Content-Type': 'image/jpeg' })
      return res.end(Buffer.from([255, 216, 255, 217]))
    }
    let input = ''
    for await (const chunk of req) input += chunk
    received.push(JSON.parse(input))
    res.writeHead(200, { 'Content-Type': 'application/json' })
    res.end(JSON.stringify({ ok: true, data: { platform: 'ios' } }))
  })
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
  try {
    const url = 'http://127.0.0.1:' + server.address().port
    const client = new HarborClient(url, { token: 'secret' })
    assert.deepEqual(await client.call('ui.tap', { target: 'save' }, 'check-1'), { platform: 'ios' })
    assert.deepEqual(received, [{ op: 'ui.tap', args: { target: 'save' }, requestId: 'check-1' }])
    assert.deepEqual([...(await client.frame())], [255, 216, 255, 217])
    await assert.rejects(
      new HarborClient(url + '/#bad').call('describe'),
      (err) => err instanceof HarborError && err.status === 401 && err.code === 'AUTH_REQUIRED',
    )
  } finally {
    server.closeAllConnections?.()
    await new Promise((resolve) => server.close(resolve))
  }
})
