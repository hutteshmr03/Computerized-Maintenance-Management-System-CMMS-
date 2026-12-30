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
  clearOfflineDataOnLogout,
  clearOfflineQueue,
  DIFFERENT_USER_QUEUE_DISCARDED_MSG,
  flushOfflineQueue,
  getCurrentUserId,
  getOfflineQueue,
  isOfflineQueueAllowed,
  OFFLINE_BLOCKED_ERROR,
  OFFLINE_PASSWORD_ERROR,
  OFFLINE_QUEUED_MSG,
  reconcileUserOnLogin,
  setCurrentUserId,
  setToken,
} = await import('../src/api.js')

describe('offline queue hardening (api.js)', () => {
  beforeEach(() => {
    mocks.store.clear()
    mocks.events.length = 0
    globalThis.navigator.onLine = true
    globalThis.window.location.href = '/'
  })

  it('never queues password or Part 11 e-signature requests when offline and emits toast error', async () => {
    setToken('tok-1')
    setCurrentUserId(10)
    globalThis.navigator.onLine = false

    const blockedCalls = [
      () => api.post('/api/jobs/42/action/close', { breakdown_reason: 'bearing', signature_password: 'Secret@123', signature_meaning: 'Closed' }),
      () => api.post('/api/jobs/42/loto/sign', { signature_password: 'Secret@123', signature_meaning: 'LOTO Verified' }),
      () => api.post('/api/sops/7/action/approve', { signature_password: 'Secret@123', signature_meaning: 'Approved' }),
      () => api.post('/api/login', { email: 'u@cmms.test', password: 'Secret@123' }),
      () => api.post('/api/auth/reset-password', { current_password: 'Old', new_password: 'NewPassword@123' }),
      () => api.post('/api/admin/users', { name: 'Bob', email: 'b@cmms.test', password: 'TempPassword1' }),
    ]

    for (const call of blockedCalls) {
      await assert.rejects(call, (err) => {
        assert.equal(err.message, OFFLINE_PASSWORD_ERROR)
        return true
      })
    }

    assert.equal(getOfflineQueue().length, 0)
    const rawQueue = localStorage.getItem('cmms_offline_queue')
    assert.ok(!rawQueue || rawQueue === '[]')

    const toasts = mocks.events.filter((e) => e.type === 'cmms_toast').map((e) => e.detail.message)
    assert.equal(toasts.length, blockedCalls.length)
    assert.ok(toasts.every((m) => m === OFFLINE_PASSWORD_ERROR))
  })

  it('never queues sensitive calls even when navigator.onLine is true and fetch throws a network error', async () => {
    setToken('tok-1')
    setCurrentUserId(10)
    globalThis.navigator.onLine = true
    globalThis.fetch = async () => {
      throw new TypeError('Failed to fetch')
    }

    await assert.rejects(
      () => api.post('/api/jobs/99/action/close', { signature_password: 'Secret@123', signature_meaning: 'Done' }),
      (err) => err.message === OFFLINE_PASSWORD_ERROR,
    )
    assert.equal(getOfflineQueue().length, 0)
  })

  it('strips sensitive password fields on load and drops items that cannot work without them', () => {
    const dirty = [
      { id: '1', user_id: 1, method: 'POST', url: '/api/login', body: { email: 'a@b.c', password: 'pw1' } },
      { id: '2', user_id: 1, method: 'POST', url: '/api/jobs/5/action/close', body: { action_taken: 'done', signature_password: 'pw2' } },
      { id: '3', user_id: 1, method: 'POST', url: '/api/jobs/5/loto/sign', body: { signature_password: 'pw3', signature_meaning: 'LOTO' } },
      { id: '4', user_id: 1, method: 'POST', url: '/api/auth/reset-password', body: { new_password: 'pw4' } },
      { id: '5', user_id: 1, method: 'POST', url: '/api/admin/users', body: { email: 'x@y.z', password: 'pw5' } },
      { id: '6', user_id: 1, method: 'PUT', url: '/api/admin/users/8', body: { full_name: 'Updated Name', password: 'pw6' } },
      { id: '7', user_id: 1, method: 'PUT', url: '/api/jobs/5/work', body: { action_taken: 'Replaced seal' } },
    ]
    localStorage.setItem('cmms_offline_queue', JSON.stringify(dirty))

    const loaded = getOfflineQueue()
    assert.equal(loaded.length, 2)
    assert.deepEqual(
      loaded.map((x) => x.id),
      ['6', '7'],
    )
    assert.equal('password' in loaded[0].body, false)
    assert.equal(loaded[0].body.full_name, 'Updated Name')
    assert.equal(loaded[1].body.action_taken, 'Replaced seal')

    const persistedRaw = localStorage.getItem('cmms_offline_queue')
    assert.ok(!persistedRaw.includes('pw1'))
    assert.ok(!persistedRaw.includes('pw6'))
    assert.ok(!persistedRaw.includes('signature_password'))
  })

  it('stores user_id on queued items and flushOfflineQueue never replays another user items', async () => {
    setToken('tok-a')
    setCurrentUserId(101)
    globalThis.navigator.onLine = false

    const res = await api.put('/api/jobs/12/work', { action_taken: 'Tightened flange' })
    assert.equal(res._offlineQueued, true)

    const queued = getOfflineQueue()
    assert.equal(queued.length, 1)
    assert.equal(queued[0].user_id, 101)

    // Switch active user to 202 without going through reconcileUserOnLogin
    setToken('tok-b')
    setCurrentUserId(202)
    globalThis.navigator.onLine = true

    const fetchCalls = []
    globalThis.fetch = async (url, init) => {
      fetchCalls.push({ url, init })
      return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }

    const flushRes = await flushOfflineQueue()
    assert.equal(fetchCalls.length, 0)
    assert.equal(flushRes.processed, 0)
    assert.equal(flushRes.discardedOtherUser, 1)
    assert.equal(getOfflineQueue().length, 0)

    const discardToasts = mocks.events.filter(
      (e) => e.type === 'cmms_toast' && e.detail.message === DIFFERENT_USER_QUEUE_DISCARDED_MSG,
    )
    assert.equal(discardToasts.length, 1)
  })

  it('logout clears offline queue and all cmms_cache_* entries', async () => {
    setToken('tok-a')
    setCurrentUserId(101)
    localStorage.setItem('cmms_cache_/api/jobs', JSON.stringify([{ id: 1 }]))
    localStorage.setItem('cmms_cache_/api/assets', JSON.stringify([{ id: 2 }]))
    localStorage.setItem('cmms_sidebar_collapsed', '1')

    globalThis.navigator.onLine = false
    await api.put('/api/jobs/12/work', { action_taken: 'Checked gauge' })
    assert.equal(getOfflineQueue().length, 1)

    clearOfflineDataOnLogout()

    assert.equal(getOfflineQueue().length, 0)
    assert.equal(localStorage.getItem('cmms_cache_/api/jobs'), null)
    assert.equal(localStorage.getItem('cmms_cache_/api/assets'), null)
    assert.equal(getCurrentUserId(), null)
    assert.equal(localStorage.getItem('cmms_sidebar_collapsed'), '1')
  })

  it('preserves queue on same-user relogin after session expiry and discards on different-user login', async () => {
    setToken('tok-a')
    setCurrentUserId(101)
    localStorage.setItem('cmms_cache_/api/jobs', JSON.stringify([{ id: 1 }]))
    globalThis.navigator.onLine = false
    await api.put('/api/jobs/12/work', { action_taken: 'Logged while offline' })

    // Simulate session expiry (NOT explicit logout)
    setToken(null)
    setCurrentUserId(null, { preserveLastUser: true })

    // Same user logs back in
    const sameRes = reconcileUserOnLogin(101)
    assert.equal(sameRes.discarded, 0)
    assert.equal(getOfflineQueue().length, 1)
    assert.notEqual(localStorage.getItem('cmms_cache_/api/jobs'), null)
    assert.equal(
      mocks.events.filter((e) => e.type === 'cmms_toast' && e.detail.message === DIFFERENT_USER_QUEUE_DISCARDED_MSG).length,
      0,
    )

    // Session expires again, then a DIFFERENT user logs in
    setToken(null)
    setCurrentUserId(null, { preserveLastUser: true })
    const diffRes = reconcileUserOnLogin(202)
    assert.equal(diffRes.discarded, 1)
    assert.equal(diffRes.cacheCleared, true)
    assert.equal(getOfflineQueue().length, 0)
    assert.equal(localStorage.getItem('cmms_cache_/api/jobs'), null)
    assert.equal(
      mocks.events.filter((e) => e.type === 'cmms_toast' && e.detail.message === DIFFERENT_USER_QUEUE_DISCARDED_MSG).length,
      1,
    )
    clearOfflineQueue()
  })

  it('blocks non-allowlisted admin/governance mutations offline and on network errors without queueing', async () => {
    setToken('tok-a')
    setCurrentUserId(101)
    globalThis.navigator.onLine = false

    const blockedCalls = [
      () => api.put('/api/admin/users/5', { phone: '+49 123' }),
      () => api.post('/api/roles', { name: 'r1', display_name: 'R1', privileges: [] }),
      () => api.put('/api/sites/1', { name: 'Renamed Site' }),
      () => api.put('/api/security-settings', { lockout_minutes: 15 }),
      () => api.post('/api/procurement/requests/2/action/approve', {}),
      () => api.post('/api/sops/3/action/reject', { reason: 'No', content_rev: 1 }),
      () => api.post('/api/reports/schedule-email', { email: 'a@b.c' }),
      () => api.post('/api/transfers/4/approve', {}),
      () => api.post('/api/contracts', { name: 'AMC' }),
      () => api.post('/api/jobs/5/action/approve', {}),
    ]

    for (const call of blockedCalls) {
      await assert.rejects(call, (err) => {
        assert.equal(err.offlineBlocked, true)
        assert.equal(err.message, OFFLINE_BLOCKED_ERROR)
        return true
      })
    }
    assert.equal(getOfflineQueue().length, 0)

    // Network failure on non-allowlisted route while navigator.onLine is true must also block without queueing
    globalThis.navigator.onLine = true
    globalThis.fetch = async () => {
      throw new TypeError('Failed to fetch')
    }
    await assert.rejects(
      () => api.put('/api/sites/1', { name: 'Offline Rename' }),
      (err) => err.offlineBlocked === true && err.message === OFFLINE_BLOCKED_ERROR,
    )
    assert.equal(getOfflineQueue().length, 0)
  })

  it('queues allow-listed field operations and emits honest offline warning toast centrally', async () => {
    setToken('tok-a')
    setCurrentUserId(101)
    globalThis.navigator.onLine = false

    const res1 = await api.put('/api/jobs/12/work', { action_taken: 'Replaced gasket' })
    const res2 = await api.post('/api/jobs/12/checklists/4/toggle', {})
    const res3 = await api.post('/api/jobs/12/parts', { part_id: 2, qty: 1 })
    const res4 = await api.put('/api/breakdowns/9/rca', { failure_cause: 'Wear' })
    const res5 = await api.post('/api/requests', { asset_id: 1, title: 'Leak' })
    const res6 = await api.post('/api/assets/1/running-hours', { delta_hours: 5 })
    const res7 = await api.post('/api/condition/readings', { asset_id: 1, value: 12 })

    for (const res of [res1, res2, res3, res4, res5, res6, res7]) {
      assert.equal(res._offlineQueued, true)
      assert.equal(res.message, OFFLINE_QUEUED_MSG)
    }
    assert.equal(getOfflineQueue().length, 7)

    const warnToasts = mocks.events.filter((e) => e.type === 'cmms_toast' && e.detail.tone === 'warn')
    assert.equal(warnToasts.length, 7)
    assert.ok(warnToasts.every((e) => e.detail.message === OFFLINE_QUEUED_MSG))
    assert.equal(isOfflineQueueAllowed('PUT', '/api/jobs/12/work?x=1'), true)
    assert.equal(isOfflineQueueAllowed('PUT', '/api/admin/users/1'), false)
    clearOfflineQueue()
  })
})
