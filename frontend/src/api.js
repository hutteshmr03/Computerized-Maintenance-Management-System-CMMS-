const TOKEN_KEY = 'cmms_token'
const QUEUE_KEY = 'cmms_offline_queue'
const CACHE_PREFIX = 'cmms_cache_'
const TIMEOUT_MINUTES_KEY = 'cmms_session_timeout_minutes'
const SESSION_EXPIRED_MSG_KEY = 'cmms_session_expired_msg'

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

export const getOfflineQueue = () => {
  try {
    const raw = localStorage.getItem(QUEUE_KEY)
    return raw ? JSON.parse(raw) : []
  } catch {
    return []
  }
}

export const saveOfflineQueue = (queue) => {
  try {
    localStorage.setItem(QUEUE_KEY, JSON.stringify(queue))
    window.dispatchEvent(new CustomEvent('cmms_queue_change', { detail: { count: queue.length } }))
  } catch { /* storage failed */ }
}

export const enqueueOfflineAction = (action) => {
  const queue = getOfflineQueue()
  const item = {
    id: 'act_' + Date.now() + '_' + Math.random().toString(36).slice(2, 7),
    timestamp: new Date().toISOString(),
    ...action,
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

// Replays queued actions when connection is restored
export async function flushOfflineQueue(onProgress) {
  const queue = getOfflineQueue()
  if (!queue.length) return { processed: 0, failed: 0 }

  let processed = 0
  let failed = 0
  const remaining = []

  for (let i = 0; i < queue.length; i++) {
    const item = queue[i]
    try {
      if (onProgress) onProgress(item)
      await request(item.method, item.url, item.body, false, true, { 'X-Idempotency-Key': item.id }, true)
      processed++
    } catch (err) {
      console.warn('Failed to replay offline item', item, err)
      failed++
      // Preserve queued items on session expiry so they replay after re-login
      if (err?.status === 401) {
        const preserved = [...remaining, ...queue.slice(i)]
        saveOfflineQueue(preserved)
        setToken(null)
        window.location.href = '/login'
        return { processed, failed, remaining: preserved.length, authExpired: true }
      }
      // Discard permanent 4xx errors (e.g. 400 Bad Request, 404 Not Found, 422 Unprocessable)
      // Retain network failures and 5xx server errors for background retry
      const isPermanentError = err?.status >= 400 && err?.status < 500 && err?.status !== 408 && err?.status !== 429
      if (!isPermanentError) {
        remaining.push(item)
      }
    }
  }

  saveOfflineQueue(remaining)
  return { processed, failed, remaining: remaining.length }
}

async function request(method, url, body, isForm = false, skipQueue = false, extraHeaders = {}, skipAuthRedirect = false) {
  const headers = { ...extraHeaders }
  const token = getToken()
  if (token) headers.Authorization = `Bearer ${token}`
  if (body && !isForm) headers['Content-Type'] = 'application/json'

  // If client is known to be offline and it's a mutation, queue it
  if (!navigator.onLine && !skipQueue && method !== 'GET') {
    enqueueOfflineAction({ method, url, body })
    return { _offlineQueued: true, message: 'Saved to offline sync queue.' }
  }

  let res
  try {
    const targetUrl = resolveUrl(url)
    res = await fetch(targetUrl, {
      method,
      headers,
      body: body ? (isForm ? body : JSON.stringify(body)) : undefined,
    })
  } catch (err) {
    // Network failure while trying to request
    if (!skipQueue && method !== 'GET' && !isForm) {
      enqueueOfflineAction({ method, url, body })
      return { _offlineQueued: true, message: 'Connection lost. Saved to offline sync queue.' }
    }
    // If GET failed, try returning cached copy
    if (method === 'GET') {
      try {
        const cached = localStorage.getItem(CACHE_PREFIX + url)
        if (cached) return JSON.parse(cached)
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

  return data
}

export const api = {
  get: (u) => request('GET', u),
  post: (u, b = {}) => request('POST', u, b),
  put: (u, b) => request('PUT', u, b),
  patch: (u, b) => request('PATCH', u, b),
  del: (u) => request('DELETE', u),
  delete: (u) => request('DELETE', u),
  upload: (u, form) => request('POST', u, form, true),
}
