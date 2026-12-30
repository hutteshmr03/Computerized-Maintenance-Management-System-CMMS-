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
  PaginationBar,
  StatusBadge,
  fmtDateTime,
  useToast,
} from '../ui.jsx'

const PAGE_SIZE = 100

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

export default function Breakdowns({ initialTab = 'requests' }) {
  const { can } = useAuth()
  const toast = useToast()
  const [params, setParams] = useSearchParams()
  const canEditRca = can('job.work') || can('job.create') || can('job.decide') || can('job.approve')

  const preselectedAssetId = params.get('asset_id') || ''
  const actionParam = params.get('action') || ''
  const tabParam = params.get('tab') || ''

  const [activeTab, setActiveTab] = useState(() => {
    if (tabParam === 'requests' || actionParam === 'new' || preselectedAssetId) return 'requests'
    if (tabParam === 'breakdowns') return 'breakdowns'
    return initialTab === 'breakdowns' ? 'breakdowns' : 'requests'
  })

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
  const [page, setPage] = useState(0)
  const [totalBreakdowns, setTotalBreakdowns] = useState(0)

  const [showCreateModal, setShowCreateModal] = useState(false)
  const [selectedBreakdown, setSelectedBreakdown] = useState(null)

  useEffect(() => {
    if (tabParam === 'requests' || actionParam === 'new' || preselectedAssetId) {
      setActiveTab('requests')
    } else if (tabParam === 'breakdowns') {
      setActiveTab('breakdowns')
    } else {
      setActiveTab(initialTab === 'breakdowns' ? 'breakdowns' : 'requests')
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
      const bdParams = new URLSearchParams()
      if (statusFilter) bdParams.set('status', statusFilter)
      if (typeFilter) bdParams.set('downtime_type', typeFilter)
      if (searchTerm.trim()) bdParams.set('q', searchTerm.trim())
      const [bdPage, fcRes, reqPage, assetRes] = await Promise.all([
        api.getPage(`/api/breakdowns?${bdParams.toString()}`, { limit: PAGE_SIZE, offset: page * PAGE_SIZE }),
        api.get('/api/failure-codes').catch(() => []),
        api.getPage('/api/requests?status=submitted', { limit: 1, offset: 0 }).catch(() => ({ total: 0, items: [] })),
        api.getAll('/api/assets').catch(() => []),
      ])
      const bdRes = bdPage?.data
      setData(bdRes || { summary: {}, items: [] })
      setTotalBreakdowns(bdPage?.total ?? (bdRes?.items?.length || 0))
      setFailureCodes(fcRes || [])
      const totalReqs = bdRes?.summary?.requests_total
      const reqAllPage = totalReqs == null
        ? await api.getPage('/api/requests', { limit: 1, offset: 0 }).catch(() => ({ total: 0 }))
        : { total: totalReqs }
      setReqCounts({
        pending: reqPage?.total ?? 0,
        total: reqAllPage?.total ?? 0,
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
  }, [statusFilter, typeFilter, searchTerm, page])

  const handleTabChange = (nextTab) => {
    setActiveTab(nextTab)
    const nextParams = new URLSearchParams(params)
    nextParams.delete('action')
    nextParams.delete('asset_id')
    if (nextTab === 'breakdowns') {
      nextParams.set('tab', 'breakdowns')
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
    <div className="stack page-breakdowns">
      {/* Shared Header */}
      <div className="bd-page-header">
        <div className="bd-title-wrap">
          <h1>
            Breakdowns &amp; Requests
          </h1>
        </div>
        <div className="bd-header-actions">
          <Link to="/scan" className="bt">
            📷 Scan QR Tag
          </Link>
          <button
            type="button"
            className="bt p"
            onClick={() => setShowCreateModal(true)}
          >
            {activeTab === 'requests' ? '+ New Operator Request' : '+ Report Breakdown / Issue'}
          </button>
        </div>
      </div>

      {/* Unified Tabs: Operator Requests (Default) + Breakdown & RCA */}
      <div
        className="tb bd-tabs"
        role="tablist"
        aria-label="Breakdowns and Operator Requests sections"
      >
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'requests'}
          onClick={() => handleTabChange('requests')}
          className={`bd-tab-btn ${activeTab === 'requests' ? 'active' : ''}`}
        >
          <span>Operator Requests</span>
          <span className={`bd-tab-count ${reqCounts.pending > 0 ? 'pending' : ''}`}>
            {reqCounts.pending > 0 ? `${reqCounts.pending} Pending` : reqCounts.total}
          </span>
        </button>

        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'breakdowns'}
          onClick={() => handleTabChange('breakdowns')}
          className={`bd-tab-btn ${activeTab === 'breakdowns' ? 'active' : ''}`}
        >
          <span>Breakdown &amp; RCA</span>
          <span className="bd-tab-count">
            {sum.total_breakdowns ?? (data.items || []).length}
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
      <div className="kpi-grid bd-kpi-grid">
        <div className="kp" style={{ borderTopColor: '#dc2626' }}>
          <span>Active Breakdowns</span>
          <b>{sum.active_breakdowns ?? 0}</b>
          <div className="small muted">Currently open repair events</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#d97706' }}>
          <span>Total Downtime Logged</span>
          <b>{sum.total_downtime_hours ?? 0} h</b>
          <div className="small muted">Cumulative production impact</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#2563eb' }}>
          <span>Average MTTR</span>
          <b>{sum.avg_mttr_hours ?? 0} h</b>
          <div className="small muted">Mean Time To Repair (closed)</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#059669' }}>
          <span>RCA Completion Rate</span>
          <b>{sum.rca_completed_pct ?? 100}%</b>
          <div className="small muted">Root cause &amp; corrective actions</div>
        </div>
      </div>

      {/* Filter Toolbar */}
      <div className="tb bd-toolbar">
        <div className="chips" role="group" aria-label="Filter breakdowns">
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
              onClick={() => { setStatusFilter(k); setPage(0) }}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="bd-toolbar-right">
          <select
            value={typeFilter}
            onChange={(e) => { setTypeFilter(e.target.value); setPage(0) }}
            className="bd-type-select"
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
            className="bd-search-input"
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
          <div className="card table-wrap bd-table-card">
            <table className="bd-table">
              <colgroup>
                <col style={{ width: '12.5%' }} />
                <col style={{ width: '18.5%' }} />
                <col style={{ width: '19.5%' }} />
                <col style={{ width: '15%' }} />
                <col style={{ width: '10%' }} />
                <col style={{ width: '13%' }} />
                <col style={{ width: '11.5%' }} />
              </colgroup>
              <thead>
                <tr>
                  <th>WO #</th>
                  <th>Equipment &amp; Plant</th>
                  <th>Fault &amp; Failure Mode</th>
                  <th>Downtime &amp; Type</th>
                  <th>MTTA / MTTR</th>
                  <th>Status &amp; RCA</th>
                  <th className="bd-actions-col">Actions</th>
                </tr>
              </thead>
              <tbody>
                {items.map((b) => {
                  const dtStyle = DOWNTIME_TYPES[b.downtime_type] || DOWNTIME_TYPES.unplanned
                  return (
                    <tr key={b.id}>
                      <td className="bd-wo-cell">
                        <Link to={`/jobs/${b.id}`} className="bd-wo-link">
                          {b.wo_number || `WO-${b.id}`}
                        </Link>
                        <div className="small muted bd-wo-time">
                          {fmtDateTime(b.breakdown_start_at)}
                        </div>
                      </td>

                      <td className="bd-equip-cell">
                        <div className="bd-equip-top">
                          <span className="bd-equip-code">{b.asset_code}</span>
                          <CriticalityBadge grade={b.asset_criticality} />
                        </div>
                        <div className="bd-equip-name">{b.asset_name}</div>
                        <div className="small muted bd-equip-loc">📍 {b.asset_location}</div>
                      </td>

                      <td className="bd-fault-cell">
                        <div className="bd-fault-title">{b.title}</div>
                        {(b.failure_mode || b.breakdown_reason) && (
                          <div className="small muted bd-fault-sub">
                            {b.failure_mode || b.breakdown_reason}
                          </div>
                        )}
                      </td>

                      <td className="bd-downtime-cell">
                        <div className="bd-downtime-val">
                          {fmtMinutes(b.downtime_minutes)}
                          <span className="muted bd-downtime-hrs">
                            ({b.downtime_hours}h)
                          </span>
                        </div>
                        <span
                          className="b bd-downtime-pill"
                          style={{
                            background: dtStyle.bg,
                            color: dtStyle.color,
                            border: `1px solid ${dtStyle.border}`,
                          }}
                        >
                          {dtStyle.label}
                        </span>
                      </td>

                      <td className="bd-metrics-cell">
                        <div className="bd-metric-row">
                          <span className="muted bd-metric-label">MTTA:</span> <strong>{fmtMinutes(b.mtta_minutes)}</strong>
                        </div>
                        <div className="bd-metric-row">
                          <span className="muted bd-metric-label">MTTR:</span> <strong>{fmtMinutes(b.mttr_minutes)}</strong>
                        </div>
                      </td>

                      <td className="bd-status-cell">
                        <StatusBadge status={b.status} />
                        <div className="bd-status-pills">
                          {b.rca_completed ? (
                            <span className="b bd-status-pill" style={{ background: 'var(--tint-green-bg)', color: 'var(--tint-green-text)', border: '1px solid var(--tint-green-border)' }}>
                              ✓ RCA Complete
                            </span>
                          ) : (
                            <span className="b bd-status-pill" style={{ background: 'var(--tint-amber-bg)', color: 'var(--tint-amber-text)', border: '1px solid var(--tint-amber-border)' }}>
                              ⚠ RCA Pending
                            </span>
                          )}
                          {b.production_confirmed_by && (
                            <span className="b bd-status-pill" style={{ background: 'var(--tint-blue-bg)', color: 'var(--tint-blue-text)', border: '1px solid var(--tint-blue-border)' }}>
                              ✓ Restart Verified
                            </span>
                          )}
                        </div>
                      </td>

                      <td className="bd-actions-cell">
                        <button
                          type="button"
                          className={`bt bd-row-action-btn ${!b.rca_completed && canEditRca ? 'p' : ''}`}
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

      <PaginationBar page={page} pageSize={PAGE_SIZE} total={totalBreakdowns} onPageChange={setPage} itemLabel="breakdowns" />

      {/* SCR-027 & SCR-028: BREAKDOWN DETAILS & ROOT CAUSE ANALYSIS MODAL */}
      {selectedBreakdown && (
        <BreakdownRCAModal
          breakdown={selectedBreakdown}
          failureCodes={failureCodes}
          canEdit={canEditRca}
          onClose={() => setSelectedBreakdown(null)}
          onSaved={(res) => {
            setSelectedBreakdown(null)
            if (!res?._offlineQueued) {
              loadData()
              toast('Downtime timing & Root Cause Analysis saved.', 'ok')
            }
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
          onCreated={(created) => {
            closeCreateModal()
            if (!created?._offlineQueued) {
              setRequestsRefreshKey((k) => k + 1)
              loadData()
              handleTabChange('requests')
              toast('Maintenance request submitted! Maintenance Managers have been notified.', 'ok')
            }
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
      const res = await api.put(`/api/breakdowns/${breakdown.id}/rca`, {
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
      onSaved(res)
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
