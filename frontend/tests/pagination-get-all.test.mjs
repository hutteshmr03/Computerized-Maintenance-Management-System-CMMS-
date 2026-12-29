import assert from 'node:assert/strict'
import { beforeEach, describe, it } from 'node:test'

function installBrowserMocks() {
  const store = new Map()
  const events = []

  globalThis.localStorage = {
    get length() {
      return store.size
    },
    key(index) {
      return Array.from(store.keys())[index] ?? null
    },
    getItem(k) {
      return store.has(k) ? store.get(k) : null
    },
    setItem(k, v) {
      store.set(k, String(v))
    },
    removeItem(k) {
      store.delete(k)
    },
    clear() {
      store.clear()
    },
  }

  const sessStore = new Map()
  globalThis.sessionStorage = {
    getItem: (k) => (sessStore.has(k) ? sessStore.get(k) : null),
    setItem: (k, v) => sessStore.set(k, String(v)),
    removeItem: (k) => sessStore.delete(k),
    clear: () => sessStore.clear(),
  }

  globalThis.CustomEvent = class CustomEvent {
    constructor(type, init = {}) {
      this.type = type
      this.detail = init.detail
    }
  }

  globalThis.window = {
    location: { href: '/' },
    dispatchEvent(ev) {
      events.push(ev)
      return true
    },
  }

  Object.defineProperty(globalThis, 'navigator', {
    value: { onLine: true },
    configurable: true,
    writable: true,
  })

  return { store, events }
}

const mocks = installBrowserMocks()

const {
  api,
  bumpSessionGeneration,
  setCurrentUserId,
  setToken,
} = await import('../src/api.js')

function makeToken(userId) {
  const payload = Buffer.from(JSON.stringify({ sub: String(userId) })).toString('base64url')
  return `h.${payload}.s`
}

function makeSliceResponse(totalCount, offset, effectiveLimit, { includeHeader = true, truncated = false } = {}) {
  const end = Math.min(totalCount, offset + effectiveLimit)
  const items = []
  for (let i = offset; i < end; i++) {
    items.push({ id: i + 1, name: `Rec-${i + 1}` })
  }
  const headers = new Map()
  if (includeHeader) headers.set('X-Total-Count', String(totalCount))
  if (truncated) headers.set('X-Result-Truncated', 'true')
  return {
    ok: true,
    status: 200,
    headers: { get: (k) => headers.get(k) ?? null },
    json: async () => items,
  }
}

function assertUniqueOrderedIds(rows, expectedCount) {
  assert.equal(rows.length, expectedCount)
  const seen = new Set()
  for (let i = 0; i < expectedCount; i++) {
    assert.equal(rows[i].id, i + 1, `Expected deterministic id ${i + 1} at index ${i}`)
    assert.equal(seen.has(rows[i].id), false, `Duplicate id ${rows[i].id}`)
    seen.add(rows[i].id)
  }
}

describe('api.getAll pagination completeness', () => {
  beforeEach(() => {
    mocks.store.clear()
    mocks.events.length = 0
    setToken(makeToken(1))
    setCurrentUserId(1)
  })

  for (const total of [0, 999, 1000, 1001, 25000, 25001, 50000]) {
    it(`loads all ${total} records cleanly without missing or duplicate items`, async () => {
      let calls = 0
      globalThis.fetch = async (url) => {
        calls += 1
        const u = new URL(url, 'http://localhost')
        const limit = Number(u.searchParams.get('limit'))
        const offset = Number(u.searchParams.get('offset'))
        return makeSliceResponse(total, offset, limit)
      }
      const rows = await api.getAll('/api/assets')
      assertUniqueOrderedIds(rows, total)
      const expectedCalls = total === 0 ? 1 : Math.ceil(total / 1000)
      assert.equal(calls, expectedCalls)
    })
  }

  it('continues fetching when server returns smaller pages than requested', async () => {
    let calls = 0
    globalThis.fetch = async (url) => {
      calls += 1
      const u = new URL(url, 'http://localhost')
      const offset = Number(u.searchParams.get('offset'))
      // Client asks 1000, server caps at 275 per page
      return makeSliceResponse(1250, offset, 275)
    }
    const rows = await api.getAll('/api/assets', { pageSize: 1000 })
    assertUniqueOrderedIds(rows, 1250)
    assert.equal(calls, 5)
  })

  it('detects repeated page responses and fails instead of looping or returning duplicates', async () => {
    globalThis.fetch = async () => makeSliceResponse(2000, 0, 1000)
    await assert.rejects(() => api.getAll('/api/assets'), /repeated page/i)
    assert.ok(mocks.events.some((ev) => ev.type === 'cmms_toast' && ev.detail.tone === 'bad'))
  })

  it('rejects responses missing pagination metadata', async () => {
    globalThis.fetch = async (url) => {
      const u = new URL(url, 'http://localhost')
      const limit = Number(u.searchParams.get('limit'))
      const offset = Number(u.searchParams.get('offset'))
      return makeSliceResponse(500, offset, limit, { includeHeader: false })
    }
    await assert.rejects(() => api.getAll('/api/assets'), /missing server pagination metadata/i)
    assert.ok(mocks.events.some((ev) => ev.type === 'cmms_toast' && ev.detail.tone === 'bad'))
  })

  it('rejects inconsistent totals and malformed JSON bodies', async () => {
    let call = 0
    globalThis.fetch = async () => {
      call += 1
      if (call === 1) return makeSliceResponse(1500, 0, 1000)
      return makeSliceResponse(1200, 1000, 200)
    }
    await assert.rejects(() => api.getAll('/api/assets'), /inconsistent server total/i)

    globalThis.fetch = async () => ({
      ok: true,
      status: 200,
      headers: { get: () => '10' },
      json: async () => ({ unexpected: true }),
    })
    await assert.rejects(() => api.getAll('/api/assets'), /malformed paginated response/i)
  })

  it('surfaces network failures during multi-page retrieval', async () => {
    let call = 0
    globalThis.fetch = async () => {
      call += 1
      if (call === 1) return makeSliceResponse(1500, 0, 1000)
      throw new Error('ECONNRESET')
    }
    await assert.rejects(() => api.getAll('/api/assets'), /Cannot reach the server/i)
    assert.ok(mocks.events.some((ev) => ev.type === 'cmms_toast' && ev.detail.tone === 'bad'))
  })

  it('preserves AbortController cancellation and session isolation', async () => {
    const ac = new AbortController()
    let calls = 0
    globalThis.fetch = async (_url, opts) => {
      calls += 1
      assert.ok(opts.signal)
      ac.abort()
      throw Object.assign(new Error('Aborted'), { name: 'AbortError' })
    }
    await assert.rejects(() => api.getAll('/api/assets', { signal: ac.signal }), { name: 'AbortError' })
    assert.equal(calls, 1)
    assert.equal(mocks.events.filter((e) => e.type === 'cmms_toast').length, 0)

    // Session switch mid-pagination aborts cleanly
    let call2 = 0
    globalThis.fetch = async () => {
      call2 += 1
      if (call2 === 1) {
        setCurrentUserId(2)
        bumpSessionGeneration()
        return makeSliceResponse(1500, 0, 1000)
      }
      return makeSliceResponse(1500, 1000, 500)
    }
    await assert.rejects(() => api.getAll('/api/assets'), /Session changed/i)
  })
})
