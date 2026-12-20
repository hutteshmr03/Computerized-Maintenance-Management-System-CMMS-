import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../auth.jsx'
import Requests, { CreateRequestModal } from './Requests.jsx'
import {
  CriticalityBadge,
  Empty,
  ErrorNote,
  Loading,
  StatusBadge,
  fmtDateTime,
  useToast,
} from '../ui.jsx'

const DOWNTIME_TYPES = {
  unplanned: { label: 'Unplanned Breakdown', bg: 'var(--tint-red-bg)', color: 'var(--tint-red-text)', border: 'var(--tint-red-border)' },
  planned: { label: 'Planned Stop', bg: 'var(--tint-blue-bg)', color: 'var(--tint-blue-text)', border: 'var(--tint-blue-border)' },
  minor_stop: { label: 'Minor Stop (<15m)', bg: 'var(--tint-amber-bg)', color: 'var(--tint-amber-text)', border: 'var(--tint-amber-border)' },
  none: { label: 'No Production Stop', bg: 'var(--surface-soft)', color: 'var(--mu)', border: 'var(--border-subtle)' },
}

function fmtMinutes(mins) {
  const m = Math.round(Number(mins || 0))
  if (m <= 0) return '0m'
  const h = Math.floor(m / 60)
  const rem = m % 60
  if (h === 0) return `${rem}m`
  if (rem === 0) return `${h}h`
  return `${h}h ${rem}m`
}

function toDatetimeLocal(isoStr) {
  if (!isoStr) return ''
  const clean = isoStr.replace('Z', '')
  return clean.slice(0, 16)
}

export default function Breakdowns({ initialTab = 'breakdowns' }) {
  const { user } = useAuth()
  const toast = useToast()
  const [params, setParams] = useSearchParams()
  const canEditRca = !['auditor', 'store_manager', 'purchase_manager'].includes(user?.role)

  const preselectedAssetId = params.get('asset_id') || ''
  const actionParam = params.get('action') || ''
  const tabParam = params.get('tab') || ''

  const [activeTab, setActiveTab] = useState(() =>
    initialTab === 'requests' || tabParam === 'requests' || actionParam === 'new' || preselectedAssetId
      ? 'requests'
      : 'breakdowns'
  )

  const [data, setData] = useState({ summary: {}, items: [] })
  const [failureCodes, setFailureCodes] = useState([])
  const [assets, setAssets] = useState([])
  const [reqCounts, setReqCounts] = useState({ pending: 0, total: 0 })
  const [requestsRefreshKey, setRequestsRefreshKey] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const [statusFilter, setStatusFilter] = useState('all')
  const [typeFilter, setTypeFilter] = useState('all')
  const [searchTerm, setSearchTerm] = useState('')

  const [showCreateModal, setShowCreateModal] = useState(false)
  const [selectedBreakdown, setSelectedBreakdown] = useState(null)

  useEffect(() => {
    if (tabParam === 'requests' || actionParam === 'new' || preselectedAssetId) {
      setActiveTab('requests')
    } else if (tabParam === 'breakdowns') {
      setActiveTab('breakdowns')
    } else {
      setActiveTab(initialTab === 'requests' ? 'requests' : 'breakdowns')
    }
  }, [initialTab, tabParam, actionParam, preselectedAssetId])

  useEffect(() => {
    if (actionParam === 'new' || preselectedAssetId) {
      setShowCreateModal(true)
    }
  }, [actionParam, preselectedAssetId])

  const loadData = async () => {
    setLoading(true)
    setError('')
    try {
      const [bdRes, fcRes, reqRes, assetRes] = await Promise.all([
        api.get(`/api/breakdowns?status=${statusFilter}&downtime_type=${typeFilter}`),
        api.get('/api/failure-codes').catch(() => []),
        api.get('/api/requests').catch(() => []),
        api.get('/api/assets').catch(() => []),
      ])
      setData(bdRes || { summary: {}, items: [] })
      setFailureCodes(fcRes || [])
      const reqList = reqRes || []
      setReqCounts({
        pending: reqList.filter((r) => r.status === 'submitted').length,
        total: reqList.length,
      })
      setAssets(
        (assetRes || []).filter(
          (a) => !a.tier || a.tier === 'asset' || a.tier === 'component' || a.tier === 'system'
        )
      )
    } catch (err) {
      setError(err.message || 'Failed to load breakdown register')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    loadData()
  }, [statusFilter, typeFilter])

  const handleTabChange = (nextTab) => {
    setActiveTab(nextTab)
    const nextParams = new URLSearchParams(params)
    nextParams.delete('action')
    nextParams.delete('asset_id')
    if (nextTab === 'requests') {
      nextParams.set('tab', 'requests')
    } else {
      nextParams.delete('tab')
    }
    setParams(nextParams, { replace: true })
  }

  const closeCreateModal = () => {
    setShowCreateModal(false)
    if (params.has('action') || params.has('asset_id')) {
      const nextParams = new URLSearchParams(params)
      nextParams.delete('action')
      nextParams.delete('asset_id')
      setParams(nextParams, { replace: true })
    }
  }

  const items = (data.items || []).filter((b) => {
    const q = searchTerm.trim().toLowerCase()
    if (!q) return true
    return (
      b.wo_number?.toLowerCase().includes(q) ||
      b.asset_code?.toLowerCase().includes(q) ||
      b.asset_name?.toLowerCase().includes(q) ||
      b.title?.toLowerCase().includes(q) ||
      b.failure_mode?.toLowerCase().includes(q) ||
      b.breakdown_reason?.toLowerCase().includes(q)
    )
  })

  const sum = data.summary || {}

  return (
    <div className="stack" style={{ maxWidth: '100%' }}>
      {/* Shared Header */}
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: '12px 16px',
        }}
      >
        <div style={{ flex: '1 1 280px', minWidth: 0 }}>
          <h1 style={{ margin: 0, fontSize: '1.5rem', fontWeight: 700, lineHeight: 1.2 }}>
            Breakdowns &amp; Requests
          </h1>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexShrink: 0, flexWrap: 'wrap' }}>
          <Link to="/scan" className="bt">
            📷 Scan QR Tag
          </Link>
          <button
            type="button"
            className="bt p"
            onClick={() => setShowCreateModal(true)}
            style={{ fontWeight: 600 }}
          >
            + Report Breakdown / Issue
          </button>
          <Link to="/reports" className="bt">
            📈 EN 13306 Analytics
          </Link>
        </div>
      </div>

      {/* Unified Tabs: Breakdown & RCA (Default) + Operator Requests */}
      <div
        className="tb"
        role="tablist"
        aria-label="Breakdowns and Operator Requests sections"
        style={{
          gap: '8px',
          borderBottom: '1px solid var(--bd)',
          paddingBottom: '10px',
          marginTop: '-2px',
          marginBottom: 0,
        }}
      >
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'breakdowns'}
          onClick={() => handleTabChange('breakdowns')}
          style={{
            padding: '7px 16px',
            borderRadius: '7px',
            fontWeight: 600,
            fontSize: '13px',
            background: activeTab === 'breakdowns' ? 'var(--navy)' : 'var(--card)',
            color: activeTab === 'breakdowns' ? '#ffffff' : 'var(--mu)',
            border: `1px solid ${activeTab === 'breakdowns' ? 'var(--navy)' : 'var(--bd)'}`,
            cursor: 'pointer',
            display: 'inline-flex',
            alignItems: 'center',
            gap: '8px',
          }}
        >
          <span>Breakdown &amp; RCA</span>
          <span
            style={{
              fontSize: '11.5px',
              padding: '1px 7px',
              borderRadius: '999px',
              background: activeTab === 'breakdowns' ? 'rgba(255,255,255,0.18)' : 'var(--surface-soft)',
              color: activeTab === 'breakdowns' ? '#ffffff' : 'var(--tx)',
            }}
          >
            {sum.total_breakdowns ?? (data.items || []).length}
          </span>
        </button>

        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'requests'}
          onClick={() => handleTabChange('requests')}
          style={{
            padding: '7px 16px',
            borderRadius: '7px',
            fontWeight: 600,
            fontSize: '13px',
            background: activeTab === 'requests' ? 'var(--navy)' : 'var(--card)',
            color: activeTab === 'requests' ? '#ffffff' : 'var(--mu)',
            border: `1px solid ${activeTab === 'requests' ? 'var(--navy)' : 'var(--bd)'}`,
            cursor: 'pointer',
            display: 'inline-flex',
            alignItems: 'center',
            gap: '8px',
          }}
        >
          <span>Operator Requests</span>
          <span
            style={{
              fontSize: '11.5px',
              padding: '1px 7px',
              borderRadius: '999px',
              background:
                reqCounts.pending > 0
                  ? activeTab === 'requests'
                    ? '#f59e0b'
                    : 'var(--tint-amber-bg)'
                  : activeTab === 'requests'
                    ? 'rgba(255,255,255,0.18)'
                    : 'var(--surface-soft)',
              color:
                reqCounts.pending > 0
                  ? activeTab === 'requests'
                    ? '#111827'
                    : 'var(--tint-amber-text)'
                  : activeTab === 'requests'
                    ? '#ffffff'
                    : 'var(--tx)',
            }}
          >
            {reqCounts.pending > 0 ? `${reqCounts.pending} Pending` : reqCounts.total}
          </span>
        </button>
      </div>

      {activeTab === 'requests' ? (
        <Requests
          embedded
          refreshTrigger={requestsRefreshKey}
          onCountsChange={setReqCounts}
          onRequestUpdated={() => {
            loadData()
          }}
        />
      ) : (
        <>
      {/* KPI Strip */}
      <div className="kpi-grid">
        <div className="kp" style={{ borderTopColor: '#dc2626', display: 'flex', flexDirection: 'column', justifyContent: 'flex-start', gap: '6px' }}>
          <span>Active Breakdowns</span>
          <b>{sum.active_breakdowns ?? 0}</b>
          <div className="small muted">Currently open repair events</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#d97706', display: 'flex', flexDirection: 'column', justifyContent: 'flex-start', gap: '6px' }}>
          <span>Total Downtime Logged</span>
          <b>{sum.total_downtime_hours ?? 0} h</b>
          <div className="small muted">Cumulative production impact</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#2563eb', display: 'flex', flexDirection: 'column', justifyContent: 'flex-start', gap: '6px' }}>
          <span>Average MTTR</span>
          <b>{sum.avg_mttr_hours ?? 0} h</b>
          <div className="small muted">Mean Time To Repair (closed)</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#059669', display: 'flex', flexDirection: 'column', justifyContent: 'flex-start', gap: '6px' }}>
          <span>RCA Completion Rate</span>
          <b>{sum.rca_completed_pct ?? 100}%</b>
          <div className="small muted">Root cause &amp; corrective actions</div>
        </div>
      </div>

      {/* Filter Toolbar */}
      <div className="tb" style={{ justifyContent: 'space-between', alignItems: 'center', gap: '10px', marginBottom: 0 }}>
        <div className="chips" role="group" aria-label="Filter breakdowns" style={{ marginBottom: 0 }}>
          {[
            ['all', 'All Breakdowns'],
            ['active', 'Active / Open'],
            ['needs_rca', 'Needs RCA'],
            ['closed', 'Closed'],
          ].map(([k, label]) => (
            <button
              key={k}
              type="button"
              className="chip"
              aria-pressed={statusFilter === k}
              onClick={() => setStatusFilter(k)}
            >
              {label}
            </button>
          ))}
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
          <select
            value={typeFilter}
            onChange={(e) => setTypeFilter(e.target.value)}
            style={{ width: 'auto', minWidth: '155px' }}
          >
            <option value="all">All Downtime Types</option>
            <option value="unplanned">Unplanned Breakdown</option>
            <option value="minor_stop">Minor Stop (&lt;15m)</option>
            <option value="planned">Planned Stop</option>
            <option value="none">No Production Stop</option>
          </select>
          <input
            type="search"
            placeholder="Search WO #, machine, or fault..."
            value={searchTerm}
            onChange={(e) => setSearchTerm(e.target.value)}
            style={{ width: '215px', maxWidth: '100%' }}
          />
        </div>
      </div>

      <ErrorNote error={error} />
      {loading && <Loading />}

      {/* Breakdown Register Table */}
      {!loading && (
        items.length === 0 ? (
          <Empty title="No breakdown events match your filters">
            Adjust status/type filters or submit a new breakdown request.
          </Empty>
        ) : (
          <div className="card table-wrap" style={{ padding: 0 }}>
            <table style={{ width: '100%', borderCollapse: 'collapse' }}>
              <thead>
                <tr>
                  <th style={{ padding: '12px 8px 12px 14px' }}>WO #</th>
                  <th style={{ padding: '12px 8px' }}>Equipment &amp; Plant</th>
                  <th style={{ padding: '12px 8px' }}>Fault &amp; Failure Mode</th>
                  <th style={{ padding: '12px 8px' }}>Downtime &amp; Type</th>
                  <th style={{ padding: '12px 8px' }}>MTTA / MTTR</th>
                  <th style={{ padding: '12px 8px' }}>Status &amp; RCA</th>
                  <th style={{ padding: '12px 14px 12px 8px', textAlign: 'right' }}>Actions</th>
                </tr>
              </thead>
              <tbody>
                {items.map((b) => {
                  const dtStyle = DOWNTIME_TYPES[b.downtime_type] || DOWNTIME_TYPES.unplanned
                  return (
                    <tr key={b.id}>
                      <td style={{ padding: '13px 8px 13px 14px', whiteSpace: 'nowrap', verticalAlign: 'middle' }}>
                        <Link to={`/jobs/${b.id}`} style={{ fontFamily: 'monospace', fontWeight: 700, fontSize: '13px' }}>
                          {b.wo_number || `WO-${b.id}`}
                        </Link>
                        <div className="small muted" style={{ fontSize: '11px', marginTop: '2px' }}>
                          {fmtDateTime(b.breakdown_start_at)}
                        </div>
                      </td>

                      <td style={{ padding: '13px 8px', whiteSpace: 'normal', verticalAlign: 'middle', minWidth: '135px', maxWidth: '185px' }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                          <span style={{ fontFamily: 'monospace', fontWeight: 600, fontSize: '12px' }}>{b.asset_code}</span>
                          <CriticalityBadge grade={b.asset_criticality} />
                        </div>
                        <div style={{ fontWeight: 600, fontSize: '13px', lineHeight: 1.35, marginTop: '3px' }}>{b.asset_name}</div>
                        <div className="small muted" style={{ fontSize: '11px', marginTop: '2px' }}>📍 {b.asset_location}</div>
                      </td>

                      <td style={{ padding: '13px 8px', whiteSpace: 'normal', verticalAlign: 'middle', minWidth: '145px', maxWidth: '215px' }}>
                        <div style={{ fontWeight: 600, fontSize: '13px', lineHeight: 1.35 }}>{b.title}</div>
                        {(b.failure_mode || b.breakdown_reason) && (
                          <div className="small muted" style={{ fontSize: '11.5px', marginTop: '3px', lineHeight: 1.35 }}>
                            {b.failure_mode || b.breakdown_reason}
                          </div>
                        )}
                      </td>

                      <td style={{ padding: '13px 8px', whiteSpace: 'nowrap', verticalAlign: 'middle' }}>
                        <div style={{ fontWeight: 700, fontSize: '13.5px', color: 'var(--tx)' }}>
                          {fmtMinutes(b.downtime_minutes)}
                          <span className="muted" style={{ fontWeight: 400, fontSize: '11px', marginLeft: '5px' }}>
                            ({b.downtime_hours}h)
                          </span>
                        </div>
                        <span
                          className="b"
                          style={{
                            marginTop: '3px',
                            background: dtStyle.bg,
                            color: dtStyle.color,
                            border: `1px solid ${dtStyle.border}`,
                            fontSize: '10.5px',
                          }}
                        >
                          {dtStyle.label}
                        </span>
                      </td>

                      <td style={{ padding: '13px 8px', whiteSpace: 'nowrap', fontSize: '12px', verticalAlign: 'middle' }}>
                        <div>
                          <span className="muted">MTTA:</span> <strong>{fmtMinutes(b.mtta_minutes)}</strong>
                        </div>
                        <div style={{ marginTop: '2px' }}>
                          <span className="muted">MTTR:</span> <strong>{fmtMinutes(b.mttr_minutes)}</strong>
                        </div>
                      </td>

                      <td style={{ padding: '13px 8px', whiteSpace: 'nowrap', verticalAlign: 'middle' }}>
                        <StatusBadge status={b.status} />
                        <div style={{ marginTop: '4px', display: 'flex', gap: '4px', flexWrap: 'wrap' }}>
                          {b.rca_completed ? (
                            <span className="b" style={{ background: 'var(--tint-green-bg)', color: 'var(--tint-green-text)', border: '1px solid var(--tint-green-border)', fontSize: '10.5px' }}>
                              ✓ RCA Complete
                            </span>
                          ) : (
                            <span className="b" style={{ background: 'var(--tint-amber-bg)', color: 'var(--tint-amber-text)', border: '1px solid var(--tint-amber-border)', fontSize: '10.5px' }}>
                              ⚠ RCA Pending
                            </span>
                          )}
                          {b.production_confirmed_by && (
                            <span className="b" style={{ background: 'var(--tint-blue-bg)', color: 'var(--tint-blue-text)', border: '1px solid var(--tint-blue-border)', fontSize: '10.5px' }}>
                              ✓ Restart Verified
                            </span>
                          )}
                        </div>
                      </td>

                      <td style={{ padding: '13px 14px 13px 8px', textAlign: 'right', whiteSpace: 'nowrap', verticalAlign: 'middle' }}>
                        <button
                          type="button"
                          className={`bt ${!b.rca_completed && canEditRca ? 'p' : ''}`}
                          style={{ fontSize: '11.5px', padding: '6px 10px' }}
                          onClick={() => setSelectedBreakdown(b)}
                        >
                          Details &amp; RCA
                        </button>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )
      )}

      {/* SCR-027 & SCR-028: BREAKDOWN DETAILS & ROOT CAUSE ANALYSIS MODAL */}
      {selectedBreakdown && (
        <BreakdownRCAModal
          breakdown={selectedBreakdown}
          failureCodes={failureCodes}
          canEdit={canEditRca}
          onClose={() => setSelectedBreakdown(null)}
          onSaved={() => {
            setSelectedBreakdown(null)
            loadData()
            toast('Downtime timing & Root Cause Analysis saved.', 'ok')
          }}
        />
      )}
        </>
      )}

      {/* SCR-014: CREATE MAINTENANCE REQUEST MODAL */}
      {showCreateModal && (
        <CreateRequestModal
          assets={assets}
          initialAssetId={preselectedAssetId}
          onClose={closeCreateModal}
          onCreated={() => {
            closeCreateModal()
            setRequestsRefreshKey((k) => k + 1)
            loadData()
            handleTabChange('requests')
            toast('Maintenance request submitted! Maintenance Managers have been notified.', 'ok')
          }}
        />
      )}
    </div>
  )
}

/* ----------------------------------------------------
   SCR-027 & SCR-028: BREAKDOWN DETAIL & RCA MODAL
---------------------------------------------------- */
function BreakdownRCAModal({ breakdown, failureCodes, canEdit, onClose, onSaved }) {
  const [downStart, setDownStart] = useState(toDatetimeLocal(breakdown.breakdown_start_at))
  const [downEnd, setDownEnd] = useState(toDatetimeLocal(breakdown.breakdown_end_at))
  const [downtimeType, setDowntimeType] = useState(breakdown.downtime_type || 'unplanned')

  const [failureMode, setFailureMode] = useState(breakdown.failure_mode || '')
  const [failureCause, setFailureCause] = useState(breakdown.failure_cause || '')
  const [failureEffect, setFailureEffect] = useState(breakdown.failure_effect || '')
  const [breakdownReason, setBreakdownReason] = useState(breakdown.breakdown_reason || '')

  const [rootCauseAnalysis, setRootCauseAnalysis] = useState(breakdown.root_cause_analysis || '')
  const [correctiveAction, setCorrectiveAction] = useState(breakdown.corrective_action || breakdown.action_taken || '')
  const [preventiveAction, setPreventiveAction] = useState(breakdown.preventive_action || '')
  const [confirmRestart, setConfirmRestart] = useState(Boolean(breakdown.production_confirmed_by))

  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  useEffect(() => {
    const handleKey = (e) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', handleKey)
    return () => window.removeEventListener('keydown', handleKey)
  }, [onClose])

  const relevantCodes = failureCodes.filter(
    (fc) => !breakdown.asset_category || fc.asset_category?.toLowerCase() === breakdown.asset_category?.toLowerCase()
  )

  const handleSelectIsoCode = (codeStr) => {
    const match = failureCodes.find((fc) => fc.code === codeStr)
    if (match) {
      setFailureMode(match.failure_mode)
      setFailureCause(match.failure_cause)
      setFailureEffect(match.failure_effect)
      setBreakdownReason(`${match.failure_mode}: ${match.failure_cause}`)
    }
  }

  let liveDurationMins = breakdown.downtime_minutes || 0
  if (downStart && downEnd) {
    const diff = (new Date(downEnd) - new Date(downStart)) / 60000
    if (!Number.isNaN(diff) && diff >= 0) {
      liveDurationMins = Math.round(diff)
    }
  }

  const handleSubmit = async (e) => {
    e.preventDefault()
    setSaving(true)
    setErr('')
    try {
      await api.put(`/api/breakdowns/${breakdown.id}/rca`, {
        breakdown_start_at: downStart ? new Date(downStart).toISOString() : null,
        breakdown_end_at: downEnd ? new Date(downEnd).toISOString() : null,
        downtime_type: downtimeType,
        breakdown_reason: breakdownReason,
        failure_mode: failureMode,
        failure_cause: failureCause,
        failure_effect: failureEffect,
        root_cause_analysis: rootCauseAnalysis,
        corrective_action: correctiveAction,
        preventive_action: preventiveAction,
        confirm_production_restart: confirmRestart && !breakdown.production_confirmed_by,
      })
      onSaved()
    } catch (e) {
      setErr(e.message || 'Failed to save RCA')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="scrim" onClick={onClose}>
      <div
        className="modal mb"
        role="dialog"
        aria-modal="true"
        onClick={(e) => e.stopPropagation()}
        style={{ maxWidth: '700px' }}
      >
        <div className="modal-header" style={{ alignItems: 'flex-start' }}>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
              <Link to={`/jobs/${breakdown.id}`} style={{ fontFamily: 'monospace', fontWeight: 700, fontSize: '14px' }}>
                {breakdown.wo_number || `WO-${breakdown.id}`}
              </Link>
              <StatusBadge status={breakdown.status} />
              <span className="b" style={{ fontSize: '11px' }}>
                {breakdown.asset_code} — {breakdown.asset_name}
              </span>
            </div>
            <h3 style={{ margin: '6px 0 2px 0', fontSize: '16px' }}>{breakdown.title}</h3>
            <p className="muted" style={{ margin: 0, fontSize: '12px' }}>
              Assigned to <strong>{breakdown.assigned_to_name}</strong> &bull; Parts Cost: ₹{breakdown.parts_cost} &bull; Labour Cost: ₹{breakdown.labour_cost}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            title="Close"
            style={{ background: 'none', border: 'none', fontSize: '16px', cursor: 'pointer', color: 'var(--mu)', padding: '4px', lineHeight: 1 }}
          >
            ✕
          </button>
        </div>

        <div className="modal-body">
        {/* SCR-027: 3-Stage Breakdown & Downtime Precision Timeline */}
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))',
            gap: '8px',
            background: 'var(--subtle)',
            border: '1px solid var(--bd)',
            borderRadius: '8px',
            padding: '10px 12px',
            marginBottom: '14px',
            fontSize: '12px',
          }}
        >
          <div>
            <div className="muted" style={{ fontSize: '10.5px', textTransform: 'uppercase', fontWeight: 600 }}>1. Machine Stopped</div>
            <div style={{ fontWeight: 600, marginTop: '2px' }}>{fmtDateTime(breakdown.breakdown_start_at) || '—'}</div>
            <div className="muted" style={{ fontSize: '11px', marginTop: '2px' }}>Response (MTTA): <strong>{fmtMinutes(breakdown.mtta_minutes)}</strong></div>
          </div>
          <div>
            <div className="muted" style={{ fontSize: '10.5px', textTransform: 'uppercase', fontWeight: 600 }}>2. Repair Started</div>
            <div style={{ fontWeight: 600, marginTop: '2px' }}>{fmtDateTime(breakdown.start_time) || 'Not started'}</div>
            <div className="muted" style={{ fontSize: '11px', marginTop: '2px' }}>Wrench (MTTR): <strong>{fmtMinutes(breakdown.mttr_minutes)}</strong></div>
          </div>
          <div>
            <div className="muted" style={{ fontSize: '10.5px', textTransform: 'uppercase', fontWeight: 600 }}>3. Total Downtime</div>
            <div style={{ fontWeight: 700, fontSize: '14px', color: 'var(--tint-red-text)', marginTop: '2px' }}>{fmtMinutes(liveDurationMins)}</div>
            <div className="muted" style={{ fontSize: '11px', marginTop: '2px' }}>
              {breakdown.production_confirmed_by ? `Restarted (${breakdown.production_confirmed_by})` : 'Awaiting restart check'}
            </div>
          </div>
        </div>

        <form onSubmit={handleSubmit} className="stack" style={{ gap: '12px' }}>
          <ErrorNote error={err} />

          {/* Downtime Timestamp Precision */}
          <div className="row" style={{ gap: '10px', display: 'flex', flexWrap: 'wrap' }}>
            <div style={{ flex: 1, minWidth: '170px', display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <label htmlFor="rca-start" style={{ fontSize: '11.5px', fontWeight: 600, color: 'var(--mu)' }}>
                Breakdown Start Time
              </label>
              <input
                id="rca-start"
                type="datetime-local"
                disabled={!canEdit}
                value={downStart}
                onChange={(e) => setDownStart(e.target.value)}
              />
            </div>

            <div style={{ flex: 1, minWidth: '170px', display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <label htmlFor="rca-end" style={{ fontSize: '11.5px', fontWeight: 600, color: 'var(--mu)' }}>
                Equipment Restored Time
              </label>
              <input
                id="rca-end"
                type="datetime-local"
                disabled={!canEdit}
                value={downEnd}
                onChange={(e) => setDownEnd(e.target.value)}
              />
            </div>

            <div style={{ flex: 1, minWidth: '160px', display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <label htmlFor="rca-dtype" style={{ fontSize: '11.5px', fontWeight: 600, color: 'var(--mu)' }}>
                Downtime Classification
              </label>
              <select
                id="rca-dtype"
                disabled={!canEdit}
                value={downtimeType}
                onChange={(e) => setDowntimeType(e.target.value)}
              >
                <option value="unplanned">Unplanned Breakdown</option>
                <option value="minor_stop">Minor Stop (&lt;15m)</option>
                <option value="planned">Planned Stop</option>
                <option value="none">No Production Stop</option>
              </select>
            </div>
          </div>

          {/* ISO 14224 Quick Selector */}
          {canEdit && failureCodes.length > 0 && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <label htmlFor="rca-iso" style={{ fontSize: '11.5px', fontWeight: 600, color: 'var(--mu)' }}>
                ISO 14224 Standard Failure Code (Quick-Fill)
              </label>
              <select id="rca-iso" defaultValue="" onChange={(e) => handleSelectIsoCode(e.target.value)}>
                <option value="">-- Select ISO 14224 Failure Classification --</option>
                {(relevantCodes.length > 0 ? relevantCodes : failureCodes).map((fc) => (
                  <option key={fc.id} value={fc.code}>
                    {fc.code}: {fc.failure_mode} — {fc.failure_cause}
                  </option>
                ))}
              </select>
            </div>
          )}

          {/* Failure Mode & Summary */}
          <div className="row" style={{ gap: '10px', display: 'flex' }}>
            <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <label htmlFor="rca-mode" style={{ fontSize: '11.5px', fontWeight: 600, color: 'var(--mu)' }}>
                Failure Mode
              </label>
              <input
                id="rca-mode"
                type="text"
                disabled={!canEdit}
                placeholder="e.g. Spindle stall / overheat"
                value={failureMode}
                onChange={(e) => setFailureMode(e.target.value)}
              />
            </div>

            <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <label htmlFor="rca-cause" style={{ fontSize: '11.5px', fontWeight: 600, color: 'var(--mu)' }}>
                Failure Cause
              </label>
              <input
                id="rca-cause"
                type="text"
                disabled={!canEdit}
                placeholder="e.g. Bearing lubrication starvation"
                value={failureCause}
                onChange={(e) => setFailureCause(e.target.value)}
              />
            </div>
          </div>

          {/* SCR-028: Root Cause Analysis (5-Why) */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <label htmlFor="rca-5why" style={{ fontSize: '11.5px', fontWeight: 600, color: 'var(--mu)' }}>
              Root Cause Analysis / 5-Why Investigation (SCR-028)
            </label>
            <textarea
              id="rca-5why"
              rows={2}
              disabled={!canEdit}
              placeholder="Why did the failure occur? Identify underlying mechanical, electrical, or operational root cause..."
              value={rootCauseAnalysis}
              onChange={(e) => setRootCauseAnalysis(e.target.value)}
            />
          </div>

          {/* Corrective & Preventive Actions (URS-029) */}
          <div className="row" style={{ gap: '10px', display: 'flex' }}>
            <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <label htmlFor="rca-corrective" style={{ fontSize: '11.5px', fontWeight: 600, color: 'var(--mu)' }}>
                Immediate Corrective Action
              </label>
              <textarea
                id="rca-corrective"
                rows={2}
                disabled={!canEdit}
                placeholder="Replaced faulty relay / cleared blockage..."
                value={correctiveAction}
                onChange={(e) => setCorrectiveAction(e.target.value)}
              />
            </div>

            <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <label htmlFor="rca-preventive" style={{ fontSize: '11.5px', fontWeight: 600, color: 'var(--mu)' }}>
                Preventive Action (Stop Recurrence)
              </label>
              <textarea
                id="rca-preventive"
                rows={2}
                disabled={!canEdit}
                placeholder="Add weekly lubrication check to PM plan..."
                value={preventiveAction}
                onChange={(e) => setPreventiveAction(e.target.value)}
              />
            </div>
          </div>

          {/* Trial Run Production Confirmation */}
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', background: 'var(--tint-green-soft)', border: '1px solid var(--tint-green-border-soft)', padding: '8px 12px', borderRadius: '6px' }}>
            <input
              id="rca-confirm"
              type="checkbox"
              disabled={!canEdit || Boolean(breakdown.production_confirmed_by)}
              checked={confirmRestart}
              onChange={(e) => setConfirmRestart(e.target.checked)}
              style={{ width: 'auto' }}
            />
            <label htmlFor="rca-confirm" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--tint-green-deep)', margin: 0, cursor: 'pointer' }}>
              {breakdown.production_confirmed_by
                ? `Trial Run & Production Restart Confirmed by ${breakdown.production_confirmed_by} (${fmtDateTime(breakdown.production_confirmed_at)})`
                : 'Confirm Trial Run & Machine Restarted for Production'}
            </label>
          </div>

          <div className="r" style={{ justifyContent: 'space-between', marginTop: '4px' }}>
            <Link to={`/jobs/${breakdown.id}`} className="bt" style={{ textDecoration: 'none' }}>
              Open Work Order #{breakdown.id} →
            </Link>
            <div className="row" style={{ gap: '8px' }}>
              <button type="button" className="bt" onClick={onClose}>
                Close
              </button>
              {canEdit && (
                <button type="submit" className="bt p" disabled={saving}>
                  {saving ? 'Saving…' : 'Save Downtime & RCA'}
                </button>
              )}
            </div>
          </div>
        </form>
        </div>
      </div>
    </div>
  )
}
