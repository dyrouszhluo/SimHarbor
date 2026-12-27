import type { Operations } from './operations.mjs'
export type { Operations } from './operations.mjs'

export type TaskPhase = 'baseline' | 'verifying' | 'failed' | 'blocked' | 'edited' | 'exhausted' | 'verified'
export interface TaskContext {
  taskId: string
  name: string
  goal: string
  phase: TaskPhase
  next: string
  remaining: number
  attempts: number
  editable: string[]
  readOnly?: string[]
  creatable?: string[]
  last?: Record<string, unknown>
  history?: Array<{
    sequence: number
    status: string
    proofs: Array<{ scenario: string; round: number; image: string }>
  }>
}
export interface Results {
  'touchrig.stream': TouchRigStream
  'android.touchrig.stream.snapshot': TouchRigStream
  'android.touchrig.stream.wait': TouchRigStream
  'android.touchrig.stream.changes': TouchRigStream
  'agent.context': TaskContext
  'agent.verify': TaskContext
  'agent.read': {
    text: string
    revision: string
    path: string
    start: number
    totalLines: number
    truncated: boolean
  }
  'agent.diff': { files: string[]; patch: string; truncated: boolean }
  'agent.evidence': {
    status: string
    assertions: number
    image?: string
    steps: Array<Record<string, unknown>>
  }
  'ui.tree': {
    nodes: Array<{ id: string; label: string; role: string; value?: string }>
    total: number
    truncated: boolean
  }
  describe: {
    platform: 'ios'
    platforms?: ['ios', 'android']
    workspaceRef?: { name: string; revision: string; runId?: string; subdir?: string }
    protocol: 'simharbor/v1'
    capabilities: Record<string, unknown>
    scopes: string[]
    plugins: Record<string, unknown>
  }
  'app.status': { state: 'running' | 'exited' | 'stopped'; pid?: number; diagnosis?: Record<string, unknown> }
}
export interface TouchRigStream {
  state?: string
  processInstance?: string | null
  seq?: number
  gap?: boolean
  connected?: boolean
  freshness?: string
  matched?: boolean
  snapshot?: Record<string, unknown>
  [key: string]: unknown
}
export type Result<T extends keyof Operations> = T extends keyof Results
  ? Results[T]
  : Record<string, unknown>
export interface ErrorDetail {
  code: string
  message: string
  requestId?: string
  written?: 'none' | 'partial' | 'unknown'
  [key: string]: unknown
}
export class HarborError extends Error {
  constructor(detail: ErrorDetail, status?: number)
  code: string
  status: number
  detail: ErrorDetail
}
export class HarborClient {
  constructor(url?: string, options?: { token?: string; timeoutMs?: number })
  call<T extends keyof Operations>(
    op: T,
    ...params: {} extends Operations[T]
      ? [args?: Operations[T], requestId?: string]
      : [args: Operations[T], requestId?: string]
  ): Promise<Result<T>>
  frame(): Promise<Uint8Array>
  androidFrame(): Promise<Uint8Array>
  evidence(path: string): Promise<Uint8Array>
}
