import { HarborClient } from '../clients/node/index.mjs'

const client = new HarborClient('http://127.0.0.1:7411/#sample')
const info = await client.call('describe')
const ios: 'ios' = info.platform
const { nodes } = await client.call('ui.tree', { compact: true })
await client.call('ui.tap', { target: nodes[0].id }, 'action-key')
await client.call('agent.read', { path: 'Sources/App.swift' })
await client.call('debug', { action: 'launch' })
await client.call('runtime.mock', { endpoint: 'forecast', outcome: 'timeout' })
// @ts-expect-error only registered operations can be requested
await client.call('exec')
// @ts-expect-error only known argument fields are accepted
await client.call('ui.tree', { query: 'text' })
// @ts-expect-error read requires an authorized file
await client.call('agent.read')
// @ts-expect-error expressions stay on the local host
await client.call('debug', { action: 'expression' })
