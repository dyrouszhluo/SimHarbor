import { HarborClient } from '../clients/node/index.mjs'

const client = new HarborClient('http://127.0.0.1:7411/#sample')
const info = await client.call('describe')
const ios: 'ios' = info.platform
const { nodes } = await client.call('ui.tree', { compact: true })
await client.call('ui.tap', { target: nodes[0].id }, 'action-key')
await client.call('agent.read', { path: 'Sources/App.swift' })
await client.call('debug', { action: 'launch' })
await client.call('runtime.mock', { endpoint: 'forecast', outcome: 'timeout' })
await client.call('touchrig.inspect', { kind: 'process' })
await client.call('touchrig.stream', { operation: 'snapshot' })
await client.call('android.touchrig.stream.snapshot')
await client.call('android.touchrig.inspect', { kind: 'screen', views: true })
const revision: string | undefined = (await client.call('describe')).workspaceRef?.revision
// @ts-expect-error device serials are not part of in-app inspection
await client.call('android.touchrig.inspect', { kind: 'storage', serial: 'device' })
await client.call('android.touchrig.runtime.perform', { name: 'mute' }, 'from-the-agent')
// @ts-expect-error only the host may choose an Android serial
await client.call('android.status', { serial: 'emulator-5554' })
// @ts-expect-error pass one receipt key outside args
await client.call('android.touchrig.runtime.perform', { name: 'mute', requestId: 'x' })
// @ts-expect-error only registered operations can be requested
await client.call('exec')
// @ts-expect-error only known argument fields are accepted
await client.call('ui.tree', { query: 'text' })
// @ts-expect-error read requires an authorized file
await client.call('agent.read')
// @ts-expect-error expressions stay on the local host
await client.call('debug', { action: 'expression' })
