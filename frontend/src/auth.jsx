import { createContext, useContext, useEffect, useState, useCallback } from 'react'
import { api, getToken, setToken, setSessionTimeoutMinutes } from './api'

const AuthCtx = createContext(null)
export const useAuth = () => useContext(AuthCtx)

export function AuthProvider({ children }) {
  const [user, setUserState] = useState(null)
  const [ready, setReady] = useState(false)

  const setUser = useCallback((u) => {
    setUserState(u)
    if (u?.session_timeout_minutes) {
      setSessionTimeoutMinutes(u.session_timeout_minutes)
    }
  }, [])

  useEffect(() => {
    if (!getToken()) { setReady(true); return }
    api.get('/api/me').then(setUser).catch(() => setToken(null)).finally(() => setReady(true))
  }, [setUser])

  const login = useCallback(async (email, password) => {
    const r = await api.post('/api/login', { email, password })
    setToken(r.token)
    setUser(r.user)
    return r.user
  }, [setUser])

  const logout = useCallback(() => { setToken(null); setUserState(null) }, [])
  const can = useCallback(
    (p) => {
      if (!user) return false
      if (user.role === 'admin' || user.role === 'super_admin') return true
      if (user.permissions?.includes('*')) return true
      return !!user.permissions?.includes(p)
    },
    [user]
  )

  return <AuthCtx.Provider value={{ user, ready, login, logout, can, setUser }}>{children}</AuthCtx.Provider>
}
