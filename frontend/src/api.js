const TOKEN_KEY = 'cmms_token'
const QUEUE_KEY = 'cmms_offline_queue'
const CACHE_PREFIX = 'cmms_cache_'
const TIMEOUT_MINUTES_KEY = 'cmms_session_timeout_minutes'
const SESSION_EXPIRED_MSG_KEY = 'cmms_session_expired_msg'
const USER_ID_KEY = 'cmms_user_id'
const LAST_USER_ID_KEY = 'cmms_last_user_id'
const SESSION_GEN_KEY = 'cmms_session_gen'

let memorySessionGen = 0

export function getSessionGeneration() {
  try {
    const raw = localStorage.getItem(SESSION_GEN_KEY)
    const parsed = parseInt(raw || '', 10)
    if (Number.isFinite(parsed) && parsed >= 0) {
      if (parsed > memorySessionGen) memorySessionGen = parsed
      return memorySessionGen
    }
  } catch { /* storage blocked */ }
  return memorySessionGen
}

export function bumpSessionGeneration() {
  const next = getSessionGeneration() + 1
  memorySessionGen = next
  try {
    localStorage.setItem(SESSION_GEN_KEY, String(next))
  } catch { /* storage blocked */ }
  return next
}

export const OFFLINE_PASSWORD_ERROR =
  'This action needs your password and cannot be saved offline. Reconnect and try again.'
export const DIFFERENT_USER_QUEUE_DISCARDED_MSG =
  'Offline changes from a different user were discarded.'

const SENSITIVE_BODY_KEYS = new Set([
  'password',
  'signature_password',
  'current_password',
  'new_password',
  'confirm_password',
])

function isSensitiveKey(key) {
  const k = String(key || '').toLowerCase()
  return SENSITIVE_BODY_KEYS.has(k) || k === 'signature_password' || k.endsWith('_password')
}

export function bodyHasSensitiveField(body) {
  if (!body || typeof body !== 'object') return false
  if (typeof FormData !== 'undefined' && body instanceof FormData) {
    for (const [k] of body.entries()) {
      if (isSensitiveKey(k)) return true
    }
    return false
  }
  if (Array.isArray(body)) {
    return body.some((item) => bodyHasSensitiveField(item))
  }
  for (const key of Object.keys(body)) {
    if (isSensitiveKey(key)) return true
    const val = body[key]
    if (val && typeof val === 'object' && bodyHasSensitiveField(val)) return true
  }
  return false
}

export function isSensitiveUrl(url) {
  const path = String(url || '').split('?')[0].toLowerCase()
  if (!path) return false
  if (/\/login(?:\/|$)/.test(path) || /\/(?:[^/]*-)?password(?:\/|$)/.test(path)) return true
  if (/\/loto\/sign(?:\/|$)/.test(path) || /\/sign(?:\/|$)/.test(path)) return true
  if (/\/jobs\/\d+\/action\/close(?:\/|$)/.test(path)) return true
  if (/\/sops\/\d+\/action\/approve(?:\/|$)/.test(path)) return true
  return false
}

export function isSensitiveRequest(url, body) {
  return isSensitiveUrl(url) || bodyHasSensitiveField(body)
}

function stripSensitiveFields(val) {
  if (!val || typeof val !== 'object') return { value: val, stripped: false }
  if (Array.isArray(val)) {
    let changed = false
    const next = val.map((el) => {
      const r = stripSensitiveFields(el)
      if (r.stripped) changed = true
      return r.value
    })
    return { value: next, stripped: changed }
  }
  let changed = false
  const next = {}
  for (const key of Object.keys(val)) {
    if (isSensitiveKey(key)) {
      changed = true
      continue
    }
    const child = stripSensitiveFields(val[key])
    if (child.stripped) changed = true
    next[key] = child.value
  }
  return { value: next, stripped: changed }
}

function emitToast(message, tone = 'ok') {
  try {
    if (typeof window !== 'undefined' && typeof CustomEvent !== 'undefined') {
      window.dispatchEvent(new CustomEvent('cmms_toast', { detail: { message, tone } }))
    }
  } catch { /* ignore in non-DOM envs */ }
}

function emitClearMemoryCache() {
  try {
    if (typeof window !== 'undefined' && typeof CustomEvent !== 'undefined') {
      window.dispatchEvent(new CustomEvent('cmms_clear_memory_cache'))
    }
  } catch { /* ignore in non-DOM envs */ }
}

export const getSessionTimeoutMinutes = () => {
  try {
    const v = parseInt(localStorage.getItem(TIMEOUT_MINUTES_KEY) || '', 10)
    return Number.isFinite(v) && v > 0 ? v : 30
  } catch {
    return 30
  }
}

export const setSessionTimeoutMinutes = (mins) => {
  try {
    if (mins && Number(mins) > 0) localStorage.setItem(TIMEOUT_MINUTES_KEY, String(mins))
  } catch { /* storage blocked */ }
}

export const setSessionExpiredMessage = (msg) => {
  try { sessionStorage.setItem(SESSION_EXPIRED_MSG_KEY, msg) } catch { /* ignore */ }
}

export const consumeSessionExpiredMessage = () => {
  try {
    const msg = sessionStorage.getItem(SESSION_EXPIRED_MSG_KEY) || ''
    if (msg) sessionStorage.removeItem(SESSION_EXPIRED_MSG_KEY)
    return msg
  } catch {
    return ''
  }
}

export const API_BASE = (import.meta.env?.VITE_API_URL || '').replace(/\/+$/, '')

export function resolveUrl(url) {
  if (url.startsWith('http://') || url.startsWith('https://')) return url
  return API_BASE ? `${API_BASE}${url.startsWith('/') ? '' : '/'}${url}` : url
}

export const getToken = () => {
  try { return localStorage.getItem(TOKEN_KEY) } catch { return null }
}
export const setToken = (t) => {
  try { t ? localStorage.setItem(TOKEN_KEY, t) : localStorage.removeItem(TOKEN_KEY) } catch { /* storage blocked */ }
}

function normalizeUserId(uid) {
  if (uid === null || uid === undefined || uid === '') return null
  const s = String(uid).trim()
  if (!s) return null
  const n = Number(s)
  return Number.isFinite(n) && String(n) === s ? n : s
}

function parseUserIdFromToken(token) {
  try {
    if (!token) return null
    const parts = String(token).split('.')
    if (parts.length < 2) return null
    const b64 = parts[1].replace(/-/g, '+').replace(/_/g, '/')
    const json = atob(b64)
    const payload = JSON.parse(json)
    return normalizeUserId(payload?.sub)
  } catch {
    return null
  }
}

export const getCurrentUserId = () => {
  try {
    const stored = normalizeUserId(localStorage.getItem(USER_ID_KEY))
    if (stored !== null) return stored
    return parseUserIdFromToken(getToken())
  } catch {
    return null
  }
}

export const setCurrentUserId = (uid, { preserveLastUser = false } = {}) => {
  try {
    const prevUid = normalizeUserId(localStorage.getItem(USER_ID_KEY))
    const prevLastUid = normalizeUserId(localStorage.getItem(LAST_USER_ID_KEY))
    const norm = normalizeUserId(uid)
    if (norm !== null) {
      if (
        (prevUid !== null && String(prevUid) !== String(norm)) ||
        (prevLastUid !== null && String(prevLastUid) !== String(norm))
      ) {
        bumpSessionGeneration()
      }
      localStorage.setItem(USER_ID_KEY, String(norm))
      localStorage.setItem(LAST_USER_ID_KEY, String(norm))
    } else {
      localStorage.removeItem(USER_ID_KEY)
      if (!preserveLastUser) {
        localStorage.removeItem(LAST_USER_ID_KEY)
      }
    }
  } catch { /* storage blocked */ }
}

export const clearApiCache = () => {
  try {
    const keysToRemove = []
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i)
      if (k && k.startsWith(CACHE_PREFIX)) {
        keysToRemove.push(k)
      }
    }
    for (const k of keysToRemove) {
      localStorage.removeItem(k)
    }
  } catch { /* storage blocked */ }
  emitClearMemoryCache()
}

function sanitizeOfflineQueueItems(rawItems) {
  if (!Array.isArray(rawItems)) return { items: [], changed: true }
  let changed = false
  const cleaned = []
  for (const item of rawItems) {
    if (!item || typeof item !== 'object' || !item.url || !item.method) {
      changed = true
      continue
    }
    // Any login, password, or Part 11 e-signature call cannot work without password/auth
    if (isSensitiveUrl(item.url)) {
      changed = true
      continue
    }
    const hadSensitive = bodyHasSensitiveField(item.body)
    const path = String(item.url || '').split('?')[0].toLowerCase()
    const requiresPassword =
      (String(item.method).toUpperCase() === 'POST' && /\/admin\/users\/?$/.test(path)) ||
      (item.body && typeof item.body === 'object' && 'signature_meaning' in item.body)
    if (hadSensitive && requiresPassword) {
      changed = true
      continue
    }
    if (hadSensitive) {
      const stripped = stripSensitiveFields(item.body)
      cleaned.push({ ...item, body: stripped.value })
      changed = true
    } else {
      cleaned.push(item)
    }
  }
  return { items: cleaned, changed }
}

export const getOfflineQueue = () => {
  try {
    const raw = localStorage.getItem(QUEUE_KEY)
    if (!raw) return []
    const parsed = JSON.parse(raw)
    const { items, changed } = sanitizeOfflineQueueItems(parsed)
    if (changed) {
      localStorage.setItem(QUEUE_KEY, JSON.stringify(items))
    }
    return items
  } catch {
    return []
  }
}

export const saveOfflineQueue = (queue) => {
  try {
    const { items } = sanitizeOfflineQueueItems(queue)
    localStorage.setItem(QUEUE_KEY, JSON.stringify(items))
    if (typeof window !== 'undefined' && typeof CustomEvent !== 'undefined') {
      window.dispatchEvent(new CustomEvent('cmms_queue_change', { detail: { count: items.length } }))
    }
  } catch { /* storage failed */ }
}

export const enqueueOfflineAction = (action) => {
  if (isSensitiveRequest(action?.url, action?.body)) {
    emitToast(OFFLINE_PASSWORD_ERROR, 'bad')
    const err = new Error(OFFLINE_PASSWORD_ERROR)
    err.offlineBlocked = true
    throw err
  }
  const queue = getOfflineQueue()
  const currentUserId = getCurrentUserId()
  const item = {
    id: 'act_' + Date.now() + '_' + Math.random().toString(36).slice(2, 7),
    timestamp: new Date().toISOString(),
    ...action,
    user_id: action?.user_id !== undefined ? normalizeUserId(action.user_id) : currentUserId,
  }
  queue.push(item)
  saveOfflineQueue(queue)
  return item
}

export const removeOfflineAction = (id) => {
  const queue = getOfflineQueue().filter((x) => x.id !== id)
  saveOfflineQueue(queue)
}

export const clearOfflineQueue = () => {
  saveOfflineQueue([])
}

export const clearOfflineDataOnLogout = () => {
  bumpSessionGeneration()
  clearOfflineQueue()
  clearApiCache()
  setCurrentUserId(null, { preserveLastUser: false })
}

export const reconcileUserOnLogin = (newUserId) => {
  const normNew = normalizeUserId(newUserId)
  if (normNew === null) return { discarded: 0 }
  const queue = getOfflineQueue()
  let lastUserId = null
  try {
    lastUserId = normalizeUserId(localStorage.getItem(LAST_USER_ID_KEY))
  } catch { /* ignore */ }

  const foreignItems = queue.filter((item) => {
    const itemUid = normalizeUserId(item.user_id)
    return itemUid === null || String(itemUid) !== String(normNew)
  })
  const userSwitched = lastUserId !== null && String(lastUserId) !== String(normNew)

  if (foreignItems.length > 0 || userSwitched) {
    if (userSwitched) bumpSessionGeneration()
    clearOfflineQueue()
    clearApiCache()
    if (foreignItems.length > 0) {
      emitToast(DIFFERENT_USER_QUEUE_DISCARDED_MSG, 'warn')
    }
    return { discarded: foreignItems.length, cacheCleared: true }
  }
  return { discarded: 0, cacheCleared: false }
}

// Replays queued actions when connection is restored
export async function flushOfflineQueue(onProgress) {
  const queue = getOfflineQueue()
  if (!queue.length) return { processed: 0, failed: 0, remaining: 0, discardedOtherUser: 0 }

  const startGen = getSessionGeneration()
  const startToken = getToken()
  const startTokenUid = parseUserIdFromToken(startToken)
  const startUserId = getCurrentUserId() ?? startTokenUid
  if (startUserId === null && !startToken) {
    return { processed: 0, failed: 0, remaining: queue.length, skippedNoUser: true, discardedOtherUser: 0 }
  }

  const isSessionUnchanged = () => {
    if (getSessionGeneration() !== startGen) return false
    const liveToken = getToken()
    const liveUserId = getCurrentUserId()
    const tokenUserId = parseUserIdFromToken(liveToken)
    if (!liveToken) return false
    if (startUserId === null) {
      return liveUserId === null && tokenUserId === null
    }
    return (
      liveUserId !== null &&
      String(liveUserId) === String(startUserId) &&
      (tokenUserId === null ? startTokenUid === null : String(tokenUserId) === String(startUserId))
    )
  }

  const ownQueue = []
  let discardedOtherUser = 0
  for (const item of queue) {
    const itemUid = normalizeUserId(item.user_id)
    if (startUserId !== null) {
      if (itemUid !== null && String(itemUid) === String(startUserId)) {
        ownQueue.push(item)
      } else {
        discardedOtherUser++
      }
    } else if (startToken && itemUid === null) {
      ownQueue.push(item)
    } else {
      discardedOtherUser++
    }
  }

  if (discardedOtherUser > 0) {
    emitToast(DIFFERENT_USER_QUEUE_DISCARDED_MSG, 'warn')
    if (!ownQueue.length) {
      if (isSessionUnchanged()) {
        clearOfflineQueue()
      }
      return { processed: 0, failed: 0, remaining: 0, discardedOtherUser }
    }
  }

  let processed = 0
  let failed = 0
  const remaining = []

  for (let i = 0; i < ownQueue.length; i++) {
    if (!isSessionUnchanged()) {
      const preserved = [...remaining, ...ownQueue.slice(i)]
      if (isSessionUnchanged()) {
        saveOfflineQueue(preserved)
      }
      if (getToken() !== null) {
        emitToast(DIFFERENT_USER_QUEUE_DISCARDED_MSG, 'warn')
      }
      return { processed, failed, remaining: preserved.length, userChanged: true, discardedOtherUser }
    }

    const item = ownQueue[i]
    const replayUid = normalizeUserId(item.user_id) ?? startUserId
    const replayHeaders = { 'X-Idempotency-Key': item.id }
    if (replayUid !== null) {
      replayHeaders['X-Offline-User-Id'] = String(replayUid)
    }
    try {
      if (onProgress) onProgress(item)
      await request(item.method, item.url, item.body, false, true, replayHeaders, true)
      processed++
    } catch (err) {
      console.warn('Failed to replay offline item', item, err)
      failed++
      // Preserve queued items on session expiry so they replay after re-login
      if (err?.status === 401) {
        const preserved = [...remaining, ...ownQueue.slice(i)]
        if (isSessionUnchanged()) {
          saveOfflineQueue(preserved)
          setToken(null)
          setCurrentUserId(null, { preserveLastUser: true })
          if (typeof window !== 'undefined' && window.location) window.location.href = '/login'
        }
        return { processed, failed, remaining: preserved.length, authExpired: true, discardedOtherUser }
      }
      // Treat 409 ownership mismatch as a user mismatch: keep remaining items, stop sync, show toast
      const isOwnershipMismatch =
        err?.status === 409 &&
        (err?.detail === 'Queued action belongs to a different user.' ||
          (typeof err?.message === 'string' &&
            err.message.startsWith('Queued action belongs to a different user.')))
      if (isOwnershipMismatch) {
        const preserved = [...remaining, ...ownQueue.slice(i)]
        if (isSessionUnchanged()) {
          saveOfflineQueue(preserved)
          emitToast(DIFFERENT_USER_QUEUE_DISCARDED_MSG, 'warn')
        }
        return {
          processed,
          failed,
          remaining: preserved.length,
          userChanged: true,
          ownershipMismatch: true,
          discardedOtherUser,
        }
      }
      // Discard permanent 4xx errors (e.g. 400 Bad Request, 404 Not Found, 422 Unprocessable)
      // Retain network failures and 5xx server errors for background retry
      const isPermanentError = err?.status >= 400 && err?.status < 500 && err?.status !== 408 && err?.status !== 429
      if (!isPermanentError) {
        remaining.push(item)
      }
    }
  }

  if (isSessionUnchanged()) {
    saveOfflineQueue(remaining)
  }
  return { processed, failed, remaining: remaining.length, discardedOtherUser }
}

async function requestWithMeta(method, url, body, isForm = false, skipQueue = false, extraHeaders = {}, skipAuthRedirect = false) {
  const headers = { ...extraHeaders }
  const token = getToken()
  if (token) headers.Authorization = `Bearer ${token}`
  if (body && !isForm) headers['Content-Type'] = 'application/json'

  // If client is known to be offline and it's a mutation, block sensitive actions or queue safe ones
  if (typeof navigator !== 'undefined' && !navigator.onLine && !skipQueue && method !== 'GET') {
    if (isSensitiveRequest(url, body)) {
      emitToast(OFFLINE_PASSWORD_ERROR, 'bad')
      const err = new Error(OFFLINE_PASSWORD_ERROR)
      err.offlineBlocked = true
      throw err
    }
    if (!isForm) {
      enqueueOfflineAction({ method, url, body })
      return { data: { _offlineQueued: true, message: 'Saved to offline sync queue.' }, total: null, truncated: false }
    }
  }

  let res
  try {
    const targetUrl = resolveUrl(url)
    res = await fetch(targetUrl, {
      method,
      headers,
      body: body ? (isForm ? body : JSON.stringify(body)) : undefined,
    })
  } catch {
    // Network failure while trying to request
    if (!skipQueue && method !== 'GET' && !isForm) {
      if (isSensitiveRequest(url, body)) {
        emitToast(OFFLINE_PASSWORD_ERROR, 'bad')
        const sensErr = new Error(OFFLINE_PASSWORD_ERROR)
        sensErr.offlineBlocked = true
        throw sensErr
      }
      enqueueOfflineAction({ method, url, body })
      return { data: { _offlineQueued: true, message: 'Connection lost. Saved to offline sync queue.' }, total: null, truncated: false }
    }
    // If GET failed, try returning cached copy
    if (method === 'GET') {
      try {
        const cached = localStorage.getItem(CACHE_PREFIX + url)
        if (cached) {
          const parsed = JSON.parse(cached)
          return {
            data: parsed,
            total: Array.isArray(parsed) ? parsed.length : null,
            truncated: false,
          }
        }
      } catch { /* ignore */ }
    }
    throw new Error('Cannot reach the server. Check your connection and try again.')
  }

  if (res.status === 401 && token && !url.endsWith('/login')) {
    const authReason = res.headers.get('X-Auth-Reason') || ''
    if (authReason === 'session_expired') {
      const mins = getSessionTimeoutMinutes()
      setSessionExpiredMessage(`Your session expired after ${mins} minutes of inactivity. Please log in again.`)
    }
    if (!skipAuthRedirect) {
      setToken(null)
      setCurrentUserId(null, { preserveLastUser: true })
      window.location.href = '/login'
    }
    const authErr = new Error('Your session has expired. Please log in again.')
    authErr.status = 401
    authErr.authReason = authReason
    throw authErr
  }

  const data = res.status === 204 ? null : await res.json().catch(() => null)
  if (!res.ok) {
    let msg = data?.detail
    if (Array.isArray(msg)) msg = 'Please check the form: ' + msg.map((e) => e.loc?.slice(-1)[0]).join(', ')
    const baseMsg = msg || `Something went wrong (${res.status}).`
    const finalMsg = data?.request_id ? `${baseMsg} (Ref: ${data.request_id})` : baseMsg
    const err = new Error(finalMsg)
    err.status = res.status
    err.detail = typeof data?.detail === 'string' ? data.detail : undefined
    err.code = data?.code
    err.requestId = data?.request_id
    throw err
  }

  if (token && !url.endsWith('/session/ping') && !url.endsWith('/health')) {
    window.dispatchEvent(new CustomEvent('cmms_api_activity'))
  }

  // Cache successful GET responses for offline reading
  if (method === 'GET' && data) {
    try {
      localStorage.setItem(CACHE_PREFIX + url, JSON.stringify(data))
    } catch { /* quota exceeded */ }
  }

  const rawTotal = res.headers?.get?.('X-Total-Count')
  const parsedTotal = rawTotal != null && rawTotal !== '' && !Number.isNaN(Number(rawTotal)) ? Number(rawTotal) : null
  const truncated = (res.headers?.get?.('X-Result-Truncated') || '').toLowerCase() === 'true'
  return { data, total: parsedTotal, truncated }
}

async function request(method, url, body, isForm = false, skipQueue = false, extraHeaders = {}, skipAuthRedirect = false) {
  const { data } = await requestWithMeta(method, url, body, isForm, skipQueue, extraHeaders, skipAuthRedirect)
  return data
}

function appendQueryParams(url, params) {
  const sep = url.includes('?') ? '&' : '?'
  const qs = new URLSearchParams(params).toString()
  return qs ? `${url}${sep}${qs}` : url
}

async function getPage(url, { limit = 100, offset = 0 } = {}) {
  const target = appendQueryParams(url, { limit: String(limit), offset: String(offset) })
  const { data, total, truncated } = await requestWithMeta('GET', target)
  const items = Array.isArray(data) ? data : (Array.isArray(data?.items) ? data.items : [])
  return {
    data,
    items,
    total: total ?? items.length,
    truncated,
  }
}

async function getAll(url, { pageSize = 1000, maxPages = 25 } = {}) {
  let offset = 0
  const allItems = []
  for (let page = 0; page < maxPages; page++) {
    const { items, total, truncated } = await getPage(url, { limit: pageSize, offset })
    allItems.push(...items)
    if (!items.length || (!truncated && allItems.length >= total) || items.length < pageSize) {
      break
    }
    offset += items.length
  }
  return allItems
}

export const api = {
  get: (u) => request('GET', u),
  getPage,
  getAll,
  post: (u, b = {}) => request('POST', u, b),
  put: (u, b) => request('PUT', u, b),
  patch: (u, b) => request('PATCH', u, b),
  del: (u) => request('DELETE', u),
  delete: (u) => request('DELETE', u),
  upload: (u, form) => request('POST', u, form, true),
}

// Sanitize any pre-existing queued items immediately on module load
if (typeof localStorage !== 'undefined') {
  getOfflineQueue()
}

// Clear offline queue & API cache in this tab if another tab logs out
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('storage', (e) => {
    try {
      const hasLastUser = Boolean(localStorage.getItem(LAST_USER_ID_KEY))
      const loggedOutInOtherTab =
        (e.key === LAST_USER_ID_KEY && e.newValue === null) ||
        (e.key === TOKEN_KEY && e.newValue === null && !hasLastUser)
      if (loggedOutInOtherTab) {
        bumpSessionGeneration()
        if (localStorage.getItem(QUEUE_KEY) && localStorage.getItem(QUEUE_KEY) !== '[]') {
          localStorage.setItem(QUEUE_KEY, '[]')
          window.dispatchEvent(new CustomEvent('cmms_queue_change', { detail: { count: 0 } }))
        }
        clearApiCache()
        localStorage.removeItem(USER_ID_KEY)
        window.dispatchEvent(new CustomEvent('cmms_cross_tab_logout'))
      } else if (e.key === USER_ID_KEY && e.oldValue && e.newValue && e.oldValue !== e.newValue) {
        bumpSessionGeneration()
      }
    } catch { /* ignore storage errors */ }
  })
}
