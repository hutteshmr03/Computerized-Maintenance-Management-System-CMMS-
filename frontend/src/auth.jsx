import { createContext, useContext, useEffect, useState, useCallback } from 'react'
import {
  api,
  clearOfflineDataOnLogout,
  getToken,
  reconcileUserOnLogin,
  setCurrentUserId,
  setSessionTimeoutMinutes,
  setToken,
} from './api'

const AuthCtx = createContext(null)
export const useAuth = () => useContext(AuthCtx)

export function AuthProvider({ children }) {
  const [user, setUserState] = useState(null)
  const [ready, setReady] = useState(false)

  const setUser = useCallback((u) => {
    if (u?.id != null) {
      reconcileUserOnLogin(u.id)
      setCurrentUserId(u.id)
    }
    setUserState(u)
    if (u?.session_timeout_minutes) {
      setSessionTimeoutMinutes(u.session_timeout_minutes)
    }
  }, [])

  useEffect(() => {
    const onCrossTabLogout = () => setUserState(null)
    window.addEventListener('cmms_cross_tab_logout', onCrossTabLogout)
    if (!getToken()) { setReady(true); return () => window.removeEventListener('cmms_cross_tab_logout', onCrossTabLogout) }
    api.get('/api/me')
      .then(setUser)
      .catch(() => {
        // Keep queue & cache on expired token so the same user retains offline items on re-login
        setToken(null)
        setCurrentUserId(null, { preserveLastUser: true })
      })
      .finally(() => setReady(true))
    return () => window.removeEventListener('cmms_cross_tab_logout', onCrossTabLogout)
  }, [setUser])

  const login = useCallback(async (email, password) => {
    const r = await api.post('/api/login', { email, password })
    setToken(r.token)
    setUser(r.user)
    return r.user
  }, [setUser])

  const expireSession = useCallback(() => {
    setToken(null)
    setCurrentUserId(null, { preserveLastUser: true })
    setUserState(null)
  }, [])

  const logout = useCallback(() => {
    clearOfflineDataOnLogout()
    setToken(null)
    setUserState(null)
  }, [])
  const can = useCallback(
    (p) => {
      if (!user) return false
      if (user.role === 'super_admin') return true
      if (user.permissions?.includes('*')) return true
      return !!user.permissions?.includes(p)
    },
    [user]
  )

  return (
    <AuthCtx.Provider value={{ user, ready, login, logout, expireSession, can, setUser }}>
      {children}
    </AuthCtx.Provider>
  )
}
