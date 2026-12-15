import { useState } from 'react'
import { Modal } from './ui.jsx'

export default function Part11SignModal({
  title = '21 CFR Part 11 Electronic Signature',
  subtitle = '',
  defaultMeaning = 'Verified & Approved',
  submitLabel = 'Confirm Signature',
  busy = false,
  onConfirm,
  onClose,
}) {
  const [meaning, setMeaning] = useState(defaultMeaning)
  const [password, setPassword] = useState('')
  const [notes, setNotes] = useState('')
  const [err, setErr] = useState('')

  const handleSubmit = async (e) => {
    e.preventDefault()
    if (!password) {
      setErr('Please enter your account password to sign.')
      return
    }
    setErr('')
    try {
      await onConfirm({
        signature_password: password,
        signature_meaning: meaning.trim() || defaultMeaning,
        signature_notes: notes.trim(),
      })
    } catch (ex) {
      setErr(ex.message || 'Electronic signature verification failed.')
    }
  }

  return (
    <Modal title={title} onClose={onClose}>
      <form onSubmit={handleSubmit} className="stack" style={{ gap: '12px' }}>
        {subtitle && (
          <p className="small muted" style={{ margin: 0, fontSize: '13px' }}>
            {subtitle}
          </p>
        )}

        <div style={{ background: 'var(--tint-blue-bg)', border: '1px solid var(--tint-blue-border)', borderRadius: '6px', padding: '8px 12px', fontSize: '12px', color: 'var(--tint-blue-deep)' }}>
          <strong>21 CFR Part 11 Compliance:</strong> Re-entering your password binds this electronic record to your verified identity, role, timestamp, and signature meaning.
        </div>

        {err && <div className="note bad">{err}</div>}

        <div>
          <label>Signature Meaning *</label>
          <input
            type="text"
            required
            value={meaning}
            onChange={(e) => setMeaning(e.target.value)}
            placeholder="e.g. LOTO Isolation Verified / Work Order Approved"
          />
        </div>

        <div>
          <label>Account Password *</label>
          <input
            type="password"
            required
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            placeholder="Re-enter your login password"
          />
        </div>

        <div>
          <label>Signer Notes (optional)</label>
          <input
            type="text"
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            placeholder="Optional compliance or verification remarks"
          />
        </div>

        <div className="row" style={{ justifyContent: 'flex-end', gap: '8px', marginTop: '4px' }}>
          <button type="button" onClick={onClose} disabled={busy}>Cancel</button>
          <button type="submit" className="primary" disabled={busy}>
            {busy ? 'Signing…' : submitLabel}
          </button>
        </div>
      </form>
    </Modal>
  )
}
