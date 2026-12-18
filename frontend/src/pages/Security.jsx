import { useState, useEffect } from 'react'
import { api } from '../api'
import { ErrorNote, Loading, useToast } from '../ui.jsx'

function IconPassword() {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <rect x="3" y="11" width="18" height="11" rx="2" ry="2" />
      <path d="M7 11V7a5 5 0 0 1 10 0v4" />
      <circle cx="12" cy="16" r="1" fill="currentColor" stroke="none" />
    </svg>
  )
}

function IconSession() {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="10" />
      <polyline points="12 6 12 12 16 14" />
    </svg>
  )
}

function IconShield() {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
      <line x1="12" y1="8" x2="12" y2="12" />
      <line x1="12" y1="16" x2="12.01" y2="16" />
    </svg>
  )
}

function IconSave() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" style={{ display: 'inline-block', verticalAlign: 'middle', marginRight: '6px' }}>
      <path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z" />
      <polyline points="17 21 17 13 7 13 7 21" />
      <polyline points="7 3 7 8 15 8" />
    </svg>
  )
}

function IconCheck() {
  return (
    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" style={{ display: 'inline-block', verticalAlign: 'middle', marginRight: '5px' }}>
      <polyline points="20 6 9 17 4 12" />
    </svg>
  )
}

const ICON_STYLE = {
  width: '42px',
  height: '42px',
  borderRadius: '10px',
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'center',
  flexShrink: 0,
}

export default function Security() {
  const toast = useToast()
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const [successMsg, setSuccessMsg] = useState('')

  const [passwordExpiryDays, setPasswordExpiryDays] = useState(90)
  const [sessionTimeoutMinutes, setSessionTimeoutMinutes] = useState(30)
  const [maxLoginAttempts, setMaxLoginAttempts] = useState(5)
  const [lockoutMinutes, setLockoutMinutes] = useState(30)
  const [requirePart11Esig, setRequirePart11Esig] = useState(true)
  const [origSettings, setOrigSettings] = useState(null)
  const [confirmState, setConfirmState] = useState(null)

  useEffect(() => {
    let mounted = true
    api.get('/api/security-settings')
      .then((data) => {
        if (!mounted) return
        if (data) {
          const loaded = {
            password_expiry_days: data.password_expiry_days ?? 90,
            session_timeout_minutes: data.session_timeout_minutes ?? 30,
            max_login_attempts: data.max_login_attempts ?? 5,
            lockout_minutes: data.lockout_minutes ?? 30,
            require_part11_esig: data.require_part11_esig ?? true,
          }
          setPasswordExpiryDays(loaded.password_expiry_days)
          setSessionTimeoutMinutes(loaded.session_timeout_minutes)
          setMaxLoginAttempts(loaded.max_login_attempts)
          setLockoutMinutes(loaded.lockout_minutes)
          setRequirePart11Esig(loaded.require_part11_esig)
          setOrigSettings(loaded)
        }
      })
      .catch((err) => {
        if (mounted) setError(err.message || 'Failed to load security settings')
      })
      .finally(() => {
        if (mounted) setLoading(false)
      })
    return () => { mounted = false }
  }, [])

  const parseIntOrDefault = (val, fallback) => {
    const n = parseInt(val, 10)
    return Number.isNaN(n) ? fallback : n
  }

  const executeSave = async (payload) => {
    setSaving(true)
    setError('')
    setSuccessMsg('')
    try {
      const res = await api.put('/api/security-settings', payload)
      const saved = {
        password_expiry_days: res.password_expiry_days,
        session_timeout_minutes: res.session_timeout_minutes,
        max_login_attempts: res.max_login_attempts,
        lockout_minutes: res.lockout_minutes ?? 30,
        require_part11_esig: res.require_part11_esig ?? true,
      }
      setPasswordExpiryDays(saved.password_expiry_days)
      setSessionTimeoutMinutes(saved.session_timeout_minutes)
      setMaxLoginAttempts(saved.max_login_attempts)
      setLockoutMinutes(saved.lockout_minutes)
      setRequirePart11Esig(saved.require_part11_esig)
      setOrigSettings(saved)
      setSuccessMsg('Security settings updated successfully.')
      toast('Security settings saved successfully.', 'ok')
    } catch (err) {
      setError(err.message || 'Failed to save security settings')
      toast(err.message || 'Failed to save security settings', 'bad')
    } finally {
      setSaving(false)
      setConfirmState(null)
    }
  }

  const handleSave = async (e) => {
    e.preventDefault()
    setError('')
    setSuccessMsg('')
    const parsedDays = Math.min(3650, Math.max(0, parseIntOrDefault(passwordExpiryDays, 90)))
    const parsedTimeout = parseIntOrDefault(sessionTimeoutMinutes, 30)
    const parsedAttempts = parseIntOrDefault(maxLoginAttempts, 5)
    const parsedLockout = Math.max(0, parseIntOrDefault(lockoutMinutes, 30))
    const payload = {
      password_expiry_days: parsedDays,
      session_timeout_minutes: parsedTimeout,
      max_login_attempts: parsedAttempts,
      lockout_minutes: parsedLockout,
      require_part11_esig: Boolean(requirePart11Esig),
    }

    const prompts = []
    if (origSettings && parsedDays !== origSettings.password_expiry_days) {
      try {
        const impact = await api.get(`/api/security-settings/impact?password_expiry_days=${parsedDays}`)
        const count = impact?.affected_users ?? 0
        prompts.push(`${count} users will be required to reset their password at next login. Continue?`)
      } catch { /* proceed if impact call fails */ }
    }
    if (origSettings && parsedTimeout < origSettings.session_timeout_minutes) {
      prompts.push(`Active users inactive longer than ${parsedTimeout} minutes will be logged out.`)
    }

    if (prompts.length > 0) {
      setConfirmState({ prompts, payload })
      return
    }
    await executeSave(payload)
  }

  if (loading) return <Loading />

  return (
    <div className="stack" style={{ maxWidth: '100%', width: '100%', gap: '16px' }}>
      <form id="security-settings-form" onSubmit={handleSave} className="stack" style={{ gap: '16px', width: '100%' }}>
        {/* Header row */}
        <div className="row" style={{ justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '12px' }}>
          <h1 style={{ margin: 0, fontSize: '1.5rem', fontWeight: 700 }}>Security Settings</h1>
          <button
            type="submit"
            className="bt p"
            disabled={saving}
            style={{ padding: '8px 20px', fontSize: '13px', fontWeight: 600, display: 'inline-flex', alignItems: 'center' }}
          >
            {saving ? (
              <>
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" style={{ display: 'inline-block', verticalAlign: 'middle', marginRight: '6px', animation: 'spin 1s linear infinite' }}>
                  <line x1="12" y1="2" x2="12" y2="6" />
                  <line x1="12" y1="18" x2="12" y2="22" />
                  <line x1="4.93" y1="4.93" x2="7.76" y2="7.76" />
                  <line x1="16.24" y1="16.24" x2="19.07" y2="19.07" />
                  <line x1="2" y1="12" x2="6" y2="12" />
                  <line x1="18" y1="12" x2="22" y2="12" />
                  <line x1="4.93" y1="19.07" x2="7.76" y2="16.24" />
                  <line x1="16.24" y1="7.76" x2="19.07" y2="4.93" />
                </svg>
                Saving…
              </>
            ) : (
              <>
                <IconSave />
                Save Settings
              </>
            )}
          </button>
        </div>

        <ErrorNote error={error} />

        {successMsg && (
          <div className="al" style={{ borderLeftColor: 'var(--grn)', color: 'var(--grn)', display: 'flex', alignItems: 'center' }}>
            <IconCheck />{successMsg}
          </div>
        )}

        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))',
            gap: '16px',
            width: '100%',
          }}
        >
          {/* Section 1 — Password Policy */}
          <div className="card">
            <div className="row" style={{ alignItems: 'center', gap: '12px', marginBottom: '16px' }}>
              <div style={{ ...ICON_STYLE, background: 'var(--tint-blue-bg)', color: 'var(--tint-blue-text)', border: '1px solid var(--tint-blue-border)' }}>
                <IconPassword />
              </div>
              <h2 style={{ margin: 0, fontSize: '15px', fontWeight: 600 }}>Password Policy</h2>
            </div>

            <div className="stack" style={{ gap: '6px' }}>
              <label htmlFor="sec-password-expiry" style={{ fontWeight: 600, fontSize: '12px', color: 'var(--mu)' }}>
                Password Expiry (Days)
              </label>
              <input
                id="sec-password-expiry"
                type="number"
                min="0"
                max="3650"
                value={passwordExpiryDays}
                onChange={(e) => setPasswordExpiryDays(e.target.value)}
                style={{ width: '100%' }}
                required
              />
              <span className="small muted" style={{ fontSize: '12px' }}>
                Users whose password is older than this will be required to set a new password at their next login. 0 = never.
              </span>
            </div>
          </div>

          {/* Section 2 — Session Policy */}
          <div className="card">
            <div className="row" style={{ alignItems: 'center', gap: '12px', marginBottom: '16px' }}>
              <div style={{ ...ICON_STYLE, background: 'var(--tint-green-soft)', color: 'var(--tint-green-alt)', border: '1px solid var(--tint-green-border-soft)' }}>
                <IconSession />
              </div>
              <h2 style={{ margin: 0, fontSize: '15px', fontWeight: 600 }}>Session Policy</h2>
            </div>

            <div className="stack" style={{ gap: '6px' }}>
              <label htmlFor="sec-session-timeout" style={{ fontWeight: 600, fontSize: '12px', color: 'var(--mu)' }}>
                Session Timeout
              </label>
              <select
                id="sec-session-timeout"
                value={sessionTimeoutMinutes}
                onChange={(e) => setSessionTimeoutMinutes(Number(e.target.value))}
                style={{ width: '100%' }}
              >
                <option value={5}>5 minutes</option>
                <option value={10}>10 minutes</option>
                <option value={15}>15 minutes</option>
                <option value={30}>30 minutes</option>
                <option value={60}>1 hour</option>
                <option value={240}>4 hours</option>
                <option value={480}>8 hours</option>
                {![5, 10, 15, 30, 60, 240, 480].includes(Number(sessionTimeoutMinutes)) && (
                  <option value={sessionTimeoutMinutes}>{sessionTimeoutMinutes} minutes</option>
                )}
              </select>
            </div>
          </div>

          {/* Section 3 — Account Policy */}
          <div className="card">
            <div className="row" style={{ alignItems: 'center', gap: '12px', marginBottom: '16px' }}>
              <div style={{ ...ICON_STYLE, background: '#fef3c7', color: '#b45309', border: '1px solid #fde68a' }}>
                <IconShield />
              </div>
              <h2 style={{ margin: 0, fontSize: '15px', fontWeight: 600 }}>Account Policy</h2>
            </div>

            <div className="stack" style={{ gap: '12px' }}>
              <div className="stack" style={{ gap: '6px' }}>
                <label htmlFor="sec-login-attempts" style={{ fontWeight: 600, fontSize: '12px', color: 'var(--mu)' }}>
                  Max Login Attempts Before Lockout
                </label>
                <select
                  id="sec-login-attempts"
                  value={maxLoginAttempts}
                  onChange={(e) => setMaxLoginAttempts(Number(e.target.value))}
                  style={{ width: '100%' }}
                >
                  <option value={3}>3 attempts</option>
                  <option value={5}>5 attempts</option>
                  <option value={10}>10 attempts</option>
                  <option value={0}>Unlimited</option>
                </select>
              </div>

              <div className="stack" style={{ gap: '6px' }}>
                <label htmlFor="sec-lockout-minutes" style={{ fontWeight: 600, fontSize: '12px', color: 'var(--mu)' }}>
                  Lockout Duration (Minutes)
                </label>
                <input
                  id="sec-lockout-minutes"
                  type="number"
                  min="0"
                  max="10080"
                  value={lockoutMinutes}
                  onChange={(e) => setLockoutMinutes(e.target.value)}
                  style={{ width: '100%' }}
                  required
                />
                <span className="small muted" style={{ fontSize: '12px' }}>
                  0 = locked until an admin unlocks.
                </span>
              </div>

              <label style={{ display: 'flex', alignItems: 'center', gap: '8px', cursor: 'pointer', margin: '4px 0 0', fontSize: '13px', fontWeight: 600 }}>
                <input
                  type="checkbox"
                  checked={Boolean(requirePart11Esig)}
                  onChange={(e) => setRequirePart11Esig(e.target.checked)}
                  style={{ width: 'auto' }}
                />
                Require 21 CFR Part 11 E-Signature (password verification on LOTO, WO Closure &amp; SOP Approval)
              </label>
            </div>
          </div>
        </div>
      </form>

      {confirmState && (
        <div className="modal-overlay" role="dialog" aria-modal="true" aria-labelledby="sec-confirm-title" onClick={() => !saving && setConfirmState(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '12px', marginBottom: '12px' }}>
              <h3 id="sec-confirm-title" style={{ margin: 0 }}>Confirm Security Policy Change</h3>
              <button
                type="button"
                onClick={() => !saving && setConfirmState(null)}
                aria-label="Close"
                title="Close"
                style={{ background: 'none', border: 'none', fontSize: '16px', cursor: 'pointer', color: 'var(--mu)', padding: '4px', lineHeight: 1 }}
              >
                ✕
              </button>
            </div>
            <div className="stack" style={{ gap: '8px', margin: '0 0 12px' }}>
              {confirmState.prompts.map((p, idx) => (
                <p key={idx} style={{ margin: 0, fontSize: '14px', color: 'var(--tx)' }}>{p}</p>
              ))}
            </div>
            <div className="modal-footer">
              <button type="button" className="bt" onClick={() => setConfirmState(null)} disabled={saving}>
                Cancel
              </button>
              <button type="button" className="bt p" onClick={() => executeSave(confirmState.payload)} disabled={saving}>
                {saving ? 'Saving…' : 'Continue'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
