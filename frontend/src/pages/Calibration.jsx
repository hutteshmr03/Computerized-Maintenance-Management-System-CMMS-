import { useState, useMemo } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../auth.jsx'
import { Empty, ErrorNote, Loading, Modal, PaginationBar, useLoad, useToast, fmtDate } from '../ui.jsx'

const PAGE_SIZE = 100

function LogCalibrationModal({ assets, onClose, onSaved }) {
  const toast = useToast()
  const todayStr = new Date().toISOString().slice(0, 10)
  const [f, setF] = useState({
    asset_id: assets[0]?.id || '',
    last_calibrated_date: todayStr,
    next_due_date: '',
    calibrated_by: '',
    certificate_number: '',
    standard_used: 'ISO 9001 / DIN EN ISO 7500-1',
    result: 'pass',
    notes: '',
  })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const set = (k, v) => setF((x) => ({ ...x, [k]: v }))

  const submit = async (e) => {
    e.preventDefault()
    setError('')
    const showErr = (msg) => {
      setError(msg)
      toast(msg, 'bad')
      return undefined
    }
    if (!f.asset_id) return showErr('Please select an asset.')
    if (!f.last_calibrated_date) return showErr('Please enter the last calibration date.')
    if (!f.next_due_date) return showErr('Please enter the next calibration due date.')
    if (f.next_due_date <= f.last_calibrated_date) {
      return showErr('Next due date must be later than the last calibrated date.')
    }
    if (!f.calibrated_by.trim()) return showErr('Please specify who performed the calibration.')
    if (!f.certificate_number.trim()) return showErr('Please enter a certificate number.')
    if (!['pass', 'fail', 'conditional'].includes(f.result)) {
      return showErr('Please choose a valid calibration result (Pass, Conditional, or Fail).')
    }

    setBusy(true)
    try {
      const res = await api.post('/api/calibrations', {
        asset_id: Number(f.asset_id),
        last_calibrated_date: f.last_calibrated_date,
        next_due_date: f.next_due_date,
        calibrated_by: f.calibrated_by.trim(),
        certificate_number: f.certificate_number.trim(),
        standard_used: f.standard_used.trim() || null,
        result: f.result,
        notes: f.notes.trim(),
      })
      toast(`Logged calibration ${res.certificate_number} for ${res.asset_code}`)
      onSaved(res)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal title="Log Calibration Record" onClose={onClose}>
      <form onSubmit={submit}>
        <ErrorNote error={error} />
        <div className="field">
          <label htmlFor="cal-asset">Asset</label>
          <select
            id="cal-asset"
            value={f.asset_id}
            onChange={(e) => set('asset_id', e.target.value)}
            required
            autoFocus
          >
            {assets.map((a) => (
              <option key={a.id} value={a.id}>
                {a.code} — {a.name} ({a.location})
              </option>
            ))}
          </select>
        </div>

        <div className="grid2">
          <div className="field">
            <label htmlFor="cal-last">Last Calibrated Date</label>
            <input
              id="cal-last"
              type="date"
              value={f.last_calibrated_date}
              onChange={(e) => set('last_calibrated_date', e.target.value)}
              required
            />
          </div>
          <div className="field">
            <label htmlFor="cal-next">Next Due Date</label>
            <input
              id="cal-next"
              type="date"
              value={f.next_due_date}
              onChange={(e) => set('next_due_date', e.target.value)}
              required
            />
          </div>
        </div>

        <div className="grid2">
          <div className="field">
            <label htmlFor="cal-by">Calibrated By</label>
            <input
              id="cal-by"
              value={f.calibrated_by}
              onChange={(e) => set('calibrated_by', e.target.value)}
              placeholder="e.g. TÜV SÜD or Internal Metrology"
              required
            />
          </div>
          <div className="field">
            <label htmlFor="cal-cert">Certificate Number</label>
            <input
              id="cal-cert"
              value={f.certificate_number}
              onChange={(e) => set('certificate_number', e.target.value)}
              placeholder="e.g. CAL-2026-0142"
              required
            />
          </div>
        </div>

        <div className="grid2">
          <div className="field">
            <label htmlFor="cal-std">Standard Used</label>
            <input
              id="cal-std"
              value={f.standard_used}
              onChange={(e) => set('standard_used', e.target.value)}
              placeholder="e.g. ISO 230-1 / DIN 1945"
            />
          </div>
          <div className="field">
            <label htmlFor="cal-res">Result</label>
            <select
              id="cal-res"
              value={f.result}
              onChange={(e) => set('result', e.target.value)}
              required
            >
              <option value="pass">Pass (Certified within tolerance)</option>
              <option value="conditional">Conditional (Minor drift / advisory)</option>
              <option value="fail">Fail (Out of tolerance / action required)</option>
            </select>
          </div>
        </div>

        <div className="field">
          <label htmlFor="cal-notes">Notes / Observations</label>
          <textarea
            id="cal-notes"
            rows="3"
            value={f.notes}
            onChange={(e) => set('notes', e.target.value)}
            placeholder="Environmental conditions, sensor drift notes, or recalibration recommendations..."
          />
        </div>

        <div className="row" style={{ marginTop: '1rem', justifyContent: 'flex-end', gap: '0.75rem' }}>
          <button type="button" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button type="submit" className="primary" disabled={busy}>
            {busy ? 'Saving…' : 'Save Calibration'}
          </button>
        </div>
      </form>
    </Modal>
  )
}

export default function Calibration() {
  const { can, user } = useAuth()
  const [modalOpen, setModalOpen] = useState(false)
  const [selectedAsset, setSelectedAsset] = useState('')
  const [filterDueSoon, setFilterDueSoon] = useState(false)
  const [page, setPage] = useState(0)

  const calQuery = (() => {
    const p = new URLSearchParams()
    if (selectedAsset) p.set('asset_id', String(selectedAsset))
    if (filterDueSoon) p.set('due_soon', 'true')
    const qs = p.toString()
    return qs ? `/api/calibrations?${qs}` : '/api/calibrations'
  })()

  const { data: calPage, error, loading, reload } = useLoad(
    () => api.getPage(calQuery, { limit: PAGE_SIZE, offset: page * PAGE_SIZE }),
    [calQuery, page],
  )
  const calibrations = calPage?.items
  const totalCalibrations = calPage?.total ?? (calibrations?.length || 0)
  const { data: assets } = useLoad(() => api.getAll('/api/assets?requires_calibration=true'), [])

  const canManage = can('asset.create') || can('asset.edit') || can('calibration.manage') || ['super_admin', 'maintenance_manager', 'plant_head'].includes(user?.role)

  const filtered = useMemo(() => {
    if (!calibrations) return []
    return calibrations.filter((c) => {
      if (selectedAsset && String(c.asset_id) !== String(selectedAsset)) return false
      if (filterDueSoon && !c.due_soon && !c.overdue) return false
      return true
    })
  }, [calibrations, selectedAsset, filterDueSoon])

  const dueSoonCount = (calibrations || []).filter((c) => c.due_soon || c.overdue).length

  return (
    <div className="page-calibration">
      <div className="page-head">
        <div>
          <h1>Calibration Management</h1>
          <p className="lead">
            Ensure metrological traceability and standard compliance (ISO 9001, DIN EN ISO 7500-1).
          </p>
        </div>
        {canManage && (
          <button
            className="bt p right"
            onClick={() => setModalOpen(true)}
            disabled={!assets || assets.length === 0}
          >
            + Log Calibration
          </button>
        )}
      </div>

      {/* Filter Toolbar */}
      <div className="card tb cal-toolbar">
        <div className="cal-filter-group">
          <label htmlFor="filter-asset" className="cal-filter-label">
            Filter by Asset:
          </label>
          <select
            id="filter-asset"
            value={selectedAsset}
            onChange={(e) => { setSelectedAsset(e.target.value); setPage(0) }}
            className="cal-asset-select"
          >
            <option value="">All Assets ({assets?.length || 0})</option>
            {(assets || []).map((a) => (
              <option key={a.id} value={a.id}>
                {a.code} — {a.name}
              </option>
            ))}
          </select>
        </div>

        <label className="cal-due-toggle">
          <input
            type="checkbox"
            checked={filterDueSoon}
            onChange={(e) => { setFilterDueSoon(e.target.checked); setPage(0) }}
          />
          <span>
            Show only due within 30 days
            {dueSoonCount > 0 && (
              <span className="badge amber small" style={{ marginLeft: 6 }}>
                {dueSoonCount}
              </span>
            )}
          </span>
        </label>
      </div>

      <ErrorNote error={error} />
      {loading && !calibrations && <Loading />}

      {calibrations && filtered.length === 0 && (
        <Empty title="No calibration records match">
          {filterDueSoon
            ? 'No equipment calibrations are currently due or overdue in the next 30 days.'
            : 'Click "Log Calibration" to record the first certificate.'}
        </Empty>
      )}

      {filtered.length > 0 && (
        <div className="card table-wrap cal-table-card">
          <table className="cal-table">
            <colgroup>
              <col />
              <col />
              <col />
              <col />
              <col />
              <col />
              <col />
              <col />
            </colgroup>
            <thead>
              <tr>
                <th>Asset</th>
                <th>Last Calibrated</th>
                <th>Next Due</th>
                <th>Certificate No.</th>
                <th>Standard Used</th>
                <th className="cal-result-col">Result</th>
                <th>Calibrated By</th>
                <th>Notes</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((c) => {
                const isDueSoon = c.due_soon || c.overdue
                return (
                  <tr
                    key={c.id}
                    className={isDueSoon ? 'row-due-soon' : ''}
                  >
                    <td className="cal-asset-cell">
                      <Link to={`/assets/${c.asset_id}`} className="cal-asset-link">
                        {c.asset_name}
                      </Link>
                      <div className="muted small cal-asset-code">
                        {c.asset_code}
                      </div>
                    </td>
                    <td className="cal-date-cell">{fmtDate(c.last_calibrated_date)}</td>
                    <td className="cal-due-cell">
                      <div style={{ fontWeight: isDueSoon ? 600 : 'normal' }}>
                        {fmtDate(c.next_due_date)}
                      </div>
                      {c.overdue ? (
                        <span className="badge red small cal-due-badge">
                          Overdue
                        </span>
                      ) : c.due_soon ? (
                        <span className="badge amber small cal-due-badge">
                          Due soon
                        </span>
                      ) : null}
                    </td>
                    <td className="cal-cert-cell">
                      {c.certificate_number}
                    </td>
                    <td className="muted small cal-text-cell">
                      {c.standard_used || '—'}
                    </td>
                    <td className="cal-result-col">
                      {c.result === 'pass' && (
                        <span className="badge green small">Pass</span>
                      )}
                      {c.result === 'fail' && (
                        <span className="badge red small">Fail</span>
                      )}
                      {c.result === 'conditional' && (
                        <span className="badge amber small">Conditional</span>
                      )}
                      {!['pass', 'fail', 'conditional'].includes(c.result) && (
                        <span className="badge grey small">{c.result}</span>
                      )}
                    </td>
                    <td className="muted small cal-text-cell">
                      {c.calibrated_by}
                    </td>
                    <td className="muted small cal-notes-cell">
                      {c.notes || '—'}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}

      <PaginationBar page={page} pageSize={PAGE_SIZE} total={totalCalibrations} onPageChange={setPage} itemLabel="calibrations" />

      {modalOpen && (
        <LogCalibrationModal
          assets={assets || []}
          onClose={() => setModalOpen(false)}
          onSaved={() => {
            setModalOpen(false)
            reload()
          }}
        />
      )}
    </div>
  )
}
