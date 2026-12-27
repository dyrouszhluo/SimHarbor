import { randomUUID } from 'node:crypto'

/** An operation failure. Inspect written and requestId before retrying a write. */
export class HarborError extends Error {
  constructor(detail, status = 0) {
    super(detail.message)
    this.name = 'HarborError'
    this.code = detail.code
    this.status = status
    this.detail = detail
  }
}

/** Client for a single loopback gateway. No redirects, no implicit retries. */
export class HarborClient {
  #base
  #token
  #timeout

  constructor(url = process.env.SIMHARBOR_URL, options = {}) {
    const parts = /^http:\/\/127\.0\.0\.1:([1-9]\d{0,4})\/?(?:#([a-zA-Z0-9_-]+))?$/.exec(url ?? '')
    if (!parts || Number(parts[1]) > 65535) throw new Error('Expected a local SimHarbor URL')
    this.#base = 'http://127.0.0.1:' + parts[1]
    this.#token = options.token ?? parts[2] ?? process.env.SIMHARBOR_TOKEN
    if (!this.#token || !/^[a-zA-Z0-9_-]+$/.test(this.#token)) throw new Error('Missing or invalid token')
    this.#timeout = options.timeoutMs ?? 3600000
    if (!Number.isSafeInteger(this.#timeout) || this.#timeout <= 0 || this.#timeout > 2 ** 31 - 1)
      throw new Error('Invalid timeout')
  }

  async #request(path, input) {
    const headers = { Authorization: 'Bearer ' + this.#token }
    const body = input ? JSON.stringify(input) : undefined
    if (input) headers['Content-Type'] = 'application/json'
    try {
      const response = await fetch(this.#base + path, {
        method: input ? 'POST' : 'GET',
        headers,
        body,
        redirect: 'error',
        credentials: 'omit',
        signal: AbortSignal.timeout(this.#timeout),
      })
      if (!input && response.ok) return new Uint8Array(await response.arrayBuffer())
      const result = await response.json()
      if (!response.ok || !result.ok) throw new HarborError(result.error, response.status)
      return result.data
    } catch (error) {
      if (error instanceof HarborError) throw error
      throw new HarborError({
        code: 'CONNECTION_LOST',
        message: 'Check the worker and request receipt.',
        requestId: input?.requestId,
        written: input ? 'unknown' : 'none',
      })
    }
  }

  call(op, args = {}, requestId = randomUUID()) {
    return this.#request('/v1/call', { op, args, requestId })
  }

  frame() {
    return this.#request('/v1/frame.jpg')
  }

  androidFrame() {
    return this.#request('/local/android.png')
  }

  evidence(path) {
    if (
      !/^\/v1\/(?:proof\/[1-9][0-9]?\/[12]-[A-Za-z0-9][A-Za-z0-9_-]{0,39}|review\/[0-9a-f]{32}|capture\/[0-9a-f]{32}\.png|video\/[0-9a-f]{32}\.mp4)$/.test(
        path,
      )
    )
      throw new Error('Expected a proof, review, capture or recording path')
    return this.#request(path)
  }
}
