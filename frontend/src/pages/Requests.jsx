import { useEffect, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { api, resolveUrl } from '../api'
import { useAuth } from '../auth.jsx'
import {
  CriticalityBadge,
  Empty,
  ErrorNote,
  Loading,
  PaginationBar,
  fmtDateTime,
  useToast,
} from '../ui.jsx'

const PAGE_SIZE = 100

const CATEGORIES = [
  { id: 'breakdown', label: 'Breakdown', icon: '🛑' },
  { id: 'abnormal_noise', label: 'Noise', icon: '🔊' },
  { id: 'overheating', label: 'Overheating', icon: '🌡️' },
  { id: 'leakage', label: 'Leakage', icon: '💧' },
  { id: 'electrical', label: 'Electrical', icon: '⚡' },
  { id: 'safety', label: 'Safety', icon: '⚠️' },
  { id: 'other', label: 'Other', icon: '🔧' },
]

const SEVERITIES = [
  { id: 'low', label: 'Low', color: 'var(--mu)', bg: 'var(--surface-soft)', border: 'var(--border-subtle)' },
  { id: 'medium', label: 'Medium', color: 'var(--tint-blue-text)', bg: 'var(--tint-blue-bg)', border: 'var(--tint-blue-border)' },
  { id: 'high', label: 'High', color: 'var(--tint-amber-text)', bg: 'var(--tint-amber-bg)', border: 'var(--tint-amber-border)' },
  { id: 'critical', label: 'Critical', color: 'var(--tint-red-text)', bg: 'var(--tint-red-bg)', border: 'var(--tint-red-border)' },
]

const STATUS_BADGES = {
  submitted: { label: 'Pending Review', bg: 'var(--tint-amber-bg)', color: 'var(--tint-amber-text)', border: 'var(--tint-amber-border)' },
  converted: { label: 'Converted to WO', bg: 'var(--tint-green-bg)', color: 'var(--tint-green-text)', border: 'var(--tint-green-border)' },
  rejected: { label: 'Rejected / Closed', bg: 'var(--surface-soft)', color: 'var(--mu)', border: 'var(--border-subtle)' },
}

function SeverityPill({ severity }) {
  const s = SEVERITIES.find((x) => x.id === severity) || SEVERITIES[1]
  return (
    <span
      className="b"
      style={{
        background: s.bg,
        color: s.color,
        border: `1px solid ${s.border}`,
        fontSize: '11.5px',
        fontWeight: 600,
      }}
    >
      {s.label}
    </span>
  )
}

export default function Requests({
  embedded = false,
  refreshTrigger = 0,
  onCountsChange,
  onRequestUpdated,
}) {
  const { user, can } = useAuth()
  const toast = useToast()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()

  const canTriage =
    can('job.approve') ||
    ['admin', 'super_admin', 'maintenance_manager', 'maintenance_engineer'].includes(user?.role)

  const canReviewRequest = (r) => {
    if (!canTriage || r?.status !== 'submitted') return false
    if (user?.id != null && r?.requested_by != null && Number(r.requested_by) === Number(user.id)) {
      return false
    }
    return true
  }

  const [requests, setRequests] = useState([])
  const [assets, setAssets] = useState([])
  const [users, setUsers] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const [statusFilter, setStatusFilter] = useState('submitted')
  const [searchTerm, setSearchTerm] = useState('')
  const [page, setPage] = useState(0)
  const [totalRequests, setTotalRequests] = useState(0)
  const [statusCounts, setStatusCounts] = useState({ pending: 0, stopped: 0, converted: 0, total: 0 })

  const [showCreateModal, setShowCreateModal] = useState(false)
  const [selectedRequest, setSelectedRequest] = useState(null)

  const preselectedAssetId = params.get('asset_id') || ''
  const actionParam = params.get('action') || ''

  const loadData = async () => {
    setLoading(true)
    setError('')
    try {
      const reqParams = new URLSearchParams()
      if (statusFilter && statusFilter !== 'all') reqParams.set('status', statusFilter)
      if (searchTerm.trim()) reqParams.set('q', searchTerm.trim())
      const [reqPage, allReqPage, submPage, convPage, assetRes, userRes] = await Promise.all([
        api.getPage(`/api/requests?${reqParams.toString()}`, { limit: PAGE_SIZE, offset: page * PAGE_SIZE }),
        api.getPage('/api/requests', { limit: 1, offset: 0 }).catch(() => ({ total: 0 })),
        api.getPage('/api/requests?status=submitted', { limit: 1000, offset: 0 }).catch(() => ({ total: 0, items: [] })),
        api.getPage('/api/requests?status=converted', { limit: 1, offset: 0 }).catch(() => ({ total: 0 })),
        api.getAll('/api/assets').catch(() => []),
        api.getAll('/api/users').catch(() => []),
      ])
      const reqList = reqPage?.items || []
      const pendingTot = submPage?.total ?? reqList.filter((r) => r.status === 'submitted').length
      const totalTot = allReqPage?.total ?? reqPage?.total ?? reqList.length
      setRequests(reqList)
      setTotalRequests(reqPage?.total ?? reqList.length)
      setStatusCounts({
        pending: pendingTot,
        stopped: (submPage?.items || []).filter((r) => r.machine_stopped).length,
        converted: convPage?.total ?? 0,
        total: totalTot,
      })
      setAssets((assetRes || []).filter((a) => !a.tier || a.tier === 'asset' || a.tier === 'component' || a.tier === 'system'))
      setUsers(userRes || [])
      onCountsChange?.({
        pending: pendingTot,
        total: totalTot,
      })
    } catch (err) {
      setError(err.message || 'Failed to load maintenance requests')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    loadData()
  }, [refreshTrigger, statusFilter, searchTerm, page])

  useEffect(() => {
    if (!embedded && (actionParam === 'new' || preselectedAssetId)) {
      setShowCreateModal(true)
    }
  }, [embedded, actionParam, preselectedAssetId])

  const pendingCount = statusCounts.pending
  const stoppedCount = statusCounts.stopped
  const convertedCount = statusCounts.converted
  const totalAllCount = statusCounts.total

  const filteredRequests = requests.filter((r) => {
    const matchesStatus = statusFilter === 'all' || r.status === statusFilter
    const q = searchTerm.trim().toLowerCase()
    const matchesSearch =
      !q ||
      r.req_number?.toLowerCase().includes(q) ||
      r.asset_code?.toLowerCase().includes(q) ||
      r.asset_name?.toLowerCase().includes(q) ||
      r.title?.toLowerCase().includes(q) ||
      r.requester_name?.toLowerCase().includes(q)
    return matchesStatus && matchesSearch
  })

  const closeCreateModal = () => {
    setShowCreateModal(false)
    if (params.has('action') || params.has('asset_id')) {
      setParams({})
    }
  }

  return (
    <div className="stack" style={{ maxWidth: '100%' }}>
      {/* Header */}
      {!embedded && (
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            flexWrap: 'wrap',
            gap: '12px 16px',
          }}
        >
          <div style={{ flex: '1 1 300px', minWidth: 0 }}>
            <h1 style={{ margin: 0, fontSize: '1.5rem', fontWeight: 700, lineHeight: 1.2 }}>
              Operator Maintenance Requests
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
              + Raise Breakdown Request
            </button>
          </div>
        </div>
      )}

      {/* KPI Strip */}
      <div className="kpi-grid">
        <div className="kp" style={{ borderTopColor: '#d97706', display: 'flex', flexDirection: 'column', justifyContent: 'flex-start', gap: '6px' }}>
          <span>Pending</span>
          <b>{pendingCount}</b>
          <div className="small muted">Waiting for review</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#dc2626', display: 'flex', flexDirection: 'column', justifyContent: 'flex-start', gap: '6px' }}>
          <span>Stopped</span>
          <b>{stoppedCount}</b>
          <div className="small muted">Machines not running</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#059669', display: 'flex', flexDirection: 'column', justifyContent: 'flex-start', gap: '6px' }}>
          <span>Work Orders</span>
          <b>{convertedCount}</b>
          <div className="small muted">Sent to maintenance</div>
        </div>
        <div className="kp" style={{ display: 'flex', flexDirection: 'column', justifyContent: 'flex-start', gap: '6px' }}>
          <span>Total</span>
          <b>{totalAllCount}</b>
          <div className="small muted">All requests</div>
        </div>
      </div>

      {/* Filter Toolbar */}
      <div className="tb" style={{ justifyContent: 'space-between', alignItems: 'center', gap: '10px', marginBottom: 0 }}>
        <div className="chips" role="group" aria-label="Filter maintenance requests" style={{ marginBottom: 0 }}>
          {[
            ['submitted', `Pending Review (${pendingCount})`],
            ['converted', `Converted to WO (${convertedCount})`],
            ['rejected', 'Rejected'],
            ['all', `All (${totalAllCount})`],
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

        <input
          type="search"
          placeholder="Search REQ #, machine, or reporter..."
          value={searchTerm}
          onChange={(e) => { setSearchTerm(e.target.value); setPage(0) }}
          style={{ width: '280px', maxWidth: '100%' }}
        />
      </div>

      <ErrorNote error={error} />
      {loading && <Loading />}

      {/* Requests Table */}
      {!loading && (
        filteredRequests.length === 0 ? (
          <Empty title="No maintenance requests in this view">
            {statusFilter === 'submitted'
              ? 'All shop-floor breakdown reports have been reviewed. Click "+ Raise Breakdown Request" to submit a new request.'
              : 'Try changing the status filter or search query.'}
          </Empty>
        ) : (
          <div className="card table-wrap" style={{ padding: 0 }}>
            <table style={{ width: '100%', borderCollapse: 'collapse' }}>
              <thead>
                <tr>
                  <th style={{ padding: '12px 10px 12px 16px' }}>Request #</th>
                  <th style={{ padding: '12px 10px' }}>Equipment &amp; Plant</th>
                  <th style={{ padding: '12px 10px' }}>Issue &amp; Category</th>
                  <th style={{ padding: '12px 10px', textAlign: 'center' }}>Severity</th>
                  <th style={{ padding: '12px 10px' }}>Reporter &amp; Time</th>
                  <th style={{ padding: '12px 10px', textAlign: 'center' }}>Status</th>
                  <th style={{ padding: '12px 16px 12px 10px', textAlign: 'right' }}>Actions</th>
                </tr>
              </thead>
              <tbody>
                {filteredRequests.map((r) => {
                  const cat = CATEGORIES.find((c) => c.id === r.category) || { icon: '🔧', label: r.category }
                  const st = STATUS_BADGES[r.status] || STATUS_BADGES.submitted
                  return (
                    <tr key={r.id}>
                      <td style={{ padding: '13px 10px 13px 16px', whiteSpace: 'nowrap', verticalAlign: 'middle' }}>
                        <button
                          type="button"
                          onClick={() => setSelectedRequest(r)}
                          style={{
                            background: 'none',
                            border: 'none',
                            padding: 0,
                            fontFamily: 'monospace',
                            fontWeight: 700,
                            fontSize: '13px',
                            color: 'var(--accent, #1d4ed8)',
                            cursor: 'pointer',
                            textDecoration: 'underline',
                          }}
                        >
                          {r.req_number}
                        </button>
                        {r.photo_url && (
                          <div className="small muted" style={{ fontSize: '11px', marginTop: '3px' }}>
                            📷 Photo attached
                          </div>
                        )}
                      </td>

                      <td style={{ padding: '13px 10px', whiteSpace: 'normal', verticalAlign: 'middle', minWidth: '150px' }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                          <span style={{ fontFamily: 'monospace', fontWeight: 600, fontSize: '12px' }}>{r.asset_code}</span>
                          <CriticalityBadge grade={r.asset_criticality} />
                        </div>
                        <div style={{ fontWeight: 600, fontSize: '13px', lineHeight: 1.35, marginTop: '3px' }}>{r.asset_name}</div>
                        <div className="small muted" style={{ fontSize: '11.5px', marginTop: '2px' }}>📍 {r.asset_location}</div>
                      </td>

                      <td style={{ padding: '13px 10px', whiteSpace: 'normal', verticalAlign: 'middle', minWidth: '180px' }}>
                        <div style={{ fontWeight: 600, fontSize: '13px', lineHeight: 1.35 }}>{r.title}</div>
                        <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', marginTop: '5px', alignItems: 'center' }}>
                          <span className="b" style={{ fontSize: '11px' }}>
                            {cat.icon} {cat.label}
                          </span>
                          {r.machine_stopped && (
                            <span
                              className="b"
                              style={{
                                fontSize: '11px',
                                background: 'var(--tint-red-bg)',
                                color: 'var(--tint-red-text)',
                                border: '1px solid var(--tint-red-border)',
                              }}
                            >
                              ⚠️ Machine Stopped
                            </span>
                          )}
                        </div>
                      </td>

                      <td style={{ padding: '13px 10px', whiteSpace: 'nowrap', textAlign: 'center', verticalAlign: 'middle' }}>
                        <SeverityPill severity={r.severity} />
                      </td>

                      <td style={{ padding: '13px 10px', whiteSpace: 'normal', verticalAlign: 'middle' }}>
                        <div style={{ fontWeight: 600, fontSize: '12.5px', lineHeight: 1.3 }}>{r.requester_name}</div>
                        <div className="small muted" style={{ fontSize: '11px', marginTop: '2px', whiteSpace: 'nowrap' }}>{fmtDateTime(r.reported_down_at || r.created_at)}</div>
                      </td>

                      <td style={{ padding: '13px 10px', whiteSpace: 'nowrap', textAlign: 'center', verticalAlign: 'middle' }}>
                        <span
                          className="b"
                          style={{
                            background: st.bg,
                            color: st.color,
                            border: `1px solid ${st.border}`,
                            fontSize: '11.5px',
                            fontWeight: 600,
                          }}
                        >
                          {st.label}
                        </span>
                        {r.converted_job_id && (
                          <div style={{ marginTop: '4px' }}>
                            <Link
                              to={`/jobs/${r.converted_job_id}`}
                              style={{ fontSize: '11.5px', fontWeight: 600, fontFamily: 'monospace' }}
                            >
                              {r.converted_wo_number || `WO #${r.converted_job_id}`} →
                            </Link>
                          </div>
                        )}
                      </td>

                      <td style={{ padding: '13px 16px 13px 10px', textAlign: 'right', whiteSpace: 'nowrap', verticalAlign: 'middle' }}>
                        <button
                          type="button"
                          className={`bt ${canReviewRequest(r) ? 'p' : ''}`}
                          style={{ fontSize: '12px', padding: '6px 11px' }}
                          onClick={() => setSelectedRequest(r)}
                        >
                          {canReviewRequest(r) ? 'Review & Convert' : 'View Details'}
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

      <PaginationBar page={page} pageSize={PAGE_SIZE} total={totalRequests} onPageChange={setPage} itemLabel="requests" />

      {/* SCR-014: CREATE MAINTENANCE REQUEST MODAL */}
      {showCreateModal && (
        <CreateRequestModal
          assets={assets}
          initialAssetId={preselectedAssetId}
          onClose={closeCreateModal}
          onCreated={(created) => {
            closeCreateModal()
            if (!created?._offlineQueued) {
              loadData()
              toast('Maintenance request submitted! Maintenance Managers have been notified.', 'ok')
            }
          }}
        />
      )}

      {/* SCR-015: MAINTENANCE REQUEST DETAILS & TRIAGE MODAL */}
      {selectedRequest && (
        <RequestDetailModal
          request={selectedRequest}
          users={users}
          canTriage={canTriage}
          currentUserId={user?.id}
          onClose={() => setSelectedRequest(null)}
          onConverted={(job) => {
            setSelectedRequest(null)
            loadData()
            onRequestUpdated?.()
            toast(`Approved & converted to Work Order ${job.wo_number}`, 'ok')
            if (job?.id) {
              navigate(`/jobs/${job.id}`)
            }
          }}
          onRejected={() => {
            setSelectedRequest(null)
            loadData()
            onRequestUpdated?.()
            toast('Maintenance request closed / rejected.', 'ok')
          }}
        />
      )}
    </div>
  )
}

/* ----------------------------------------------------
   SCR-014: CREATE MAINTENANCE REQUEST MODAL (2-Click Report)
---------------------------------------------------- */
export function CreateRequestModal({ assets, initialAssetId, onClose, onCreated }) {
  const [assetId, setAssetId] = useState(initialAssetId || (assets[0]?.id ? String(assets[0].id) : ''))
  const [category, setCategory] = useState('breakdown')
  const [customCategory, setCustomCategory] = useState('')
  const [severity, setSeverity] = useState('high')
  const [machineStopped, setMachineStopped] = useState(true)
  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [photoFile, setPhotoFile] = useState(null)

  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  useEffect(() => {
    const handleKey = (e) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', handleKey)
    return () => window.removeEventListener('keydown', handleKey)
  }, [onClose])

  const handleSubmit = async (e) => {
    e.preventDefault()
    if (!assetId) {
      setErr('Please select an asset.')
      return
    }
    const resolvedCategory = category === 'other' ? customCategory.trim() : category
    if (category === 'other' && !resolvedCategory) {
      setErr('Please specify the other issue category.')
      return
    }
    setSaving(true)
    setErr('')
    try {
      const created = await api.post('/api/requests', {
        asset_id: Number(assetId),
        title: title.trim(),
        description: description.trim(),
        category: resolvedCategory,
        severity,
        machine_stopped: machineStopped,
      })

      if (photoFile && created?.id && !created?._offlineQueued) {
        const fd = new FormData()
        fd.append('file', photoFile)
        await api.upload(`/api/requests/${created.id}/photo`, fd)
      }
      onCreated(created)
    } catch (e) {
      setErr(e.message || 'Failed to submit request')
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
        style={{ maxWidth: '600px' }}
      >
        <div className="modal-header">
          <h3 style={{ margin: 0, fontSize: '16px' }}>Report Breakdown</h3>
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
        <form onSubmit={handleSubmit} className="stack" style={{ gap: '12px' }}>
          <ErrorNote error={err} />

          {/* 1. Target Machine */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <label htmlFor="req-asset" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--mu)' }}>
              1. Asset Name *
            </label>
            <select
              id="req-asset"
              value={assetId}
              onChange={(e) => setAssetId(e.target.value)}
              required
            >
              <option value="">-- Select Asset Name --</option>
              {assets.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.code} — {a.name} ({a.location || 'Plant'})
                </option>
              ))}
            </select>
          </div>

          {/* 2. Quick Symptom Category */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
            <span style={{ fontSize: '12px', fontWeight: 600, color: 'var(--mu)' }}>
              2. Problem *
            </span>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
              {CATEGORIES.map((c) => {
                const active = category === c.id
                return (
                  <button
                    key={c.id}
                    type="button"
                    onClick={() => setCategory(c.id)}
                    style={{
                      padding: '6px 10px',
                      borderRadius: '7px',
                      fontSize: '12px',
                      fontWeight: active ? 600 : 500,
                      border: `1px solid ${active ? 'var(--navy)' : 'var(--bd)'}`,
                      background: active ? 'var(--navy)' : 'var(--card)',
                      color: active ? '#fff' : 'var(--tx)',
                      cursor: 'pointer',
                    }}
                  >
                    {c.label}
                  </button>
                )
              })}
            </div>
            {category === 'other' && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', marginTop: '4px' }}>
                <label htmlFor="req-other-cat" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--mu)' }}>
                  Specify Other Issue Category *
                </label>
                <input
                  id="req-other-cat"
                  type="text"
                  required
                  maxLength={40}
                  placeholder="e.g. Sensor Fault, Belt Misalignment, Calibration Drift"
                  value={customCategory}
                  onChange={(e) => setCustomCategory(e.target.value)}
                />
              </div>
            )}
          </div>

          {/* 3. Severity & Machine Stopped */}
          <div className="row" style={{ gap: '12px', display: 'flex', alignItems: 'flex-end', flexWrap: 'wrap' }}>
            <div style={{ flex: 1.5, display: 'flex', flexDirection: 'column', gap: '6px' }}>
              <span style={{ fontSize: '12px', fontWeight: 600, color: 'var(--mu)' }}>Severity</span>
              <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
                {SEVERITIES.map((s) => {
                  const active = severity === s.id
                  return (
                    <button
                      key={s.id}
                      type="button"
                      onClick={() => setSeverity(s.id)}
                      style={{
                        padding: '5px 11px',
                        borderRadius: '6px',
                        fontSize: '12px',
                        fontWeight: 600,
                        border: `1px solid ${active ? s.color : s.border}`,
                        background: active ? s.bg : 'var(--card)',
                        color: active ? s.color : 'var(--mu)',
                        cursor: 'pointer',
                      }}
                    >
                      {s.label}
                    </button>
                  )
                })}
              </div>
            </div>

            <div style={{ flex: 1, display: 'flex', alignItems: 'center', gap: '8px', paddingBottom: '4px' }}>
              <input
                id="req-stopped"
                type="checkbox"
                checked={machineStopped}
                onChange={(e) => setMachineStopped(e.target.checked)}
                style={{ width: 'auto', cursor: 'pointer' }}
              />
              <label htmlFor="req-stopped" style={{ fontSize: '12.5px', fontWeight: 600, cursor: 'pointer', margin: 0 }}>
                ⚠️ Machine Stopped
              </label>
            </div>
          </div>

          {/* 4. Issue Summary */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <label htmlFor="req-title" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--mu)' }}>
              Summary *
            </label>
            <input
              id="req-title"
              type="text"
              required
              placeholder="e.g. Hydraulic oil leak near main cylinder seal"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            />
          </div>

          {/* 5. Detailed Description */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <label htmlFor="req-desc" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--mu)' }}>
              Notes (Optional)
            </label>
            <textarea
              id="req-desc"
              rows={3}
              placeholder="Describe abnormal sounds, alarms, or operating conditions..."
              value={description}
              onChange={(e) => setDescription(e.target.value)}
            />
          </div>

          {/* 6. Photo Upload */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <label htmlFor="req-photo" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--mu)' }}>
              Attach Photo
            </label>
            <input
              id="req-photo"
              type="file"
              accept="image/*"
              onChange={(e) => setPhotoFile(e.target.files?.[0] || null)}
            />
          </div>

          <div className="r" style={{ marginTop: '6px' }}>
            <button type="button" className="bt" onClick={onClose}>
              Cancel
            </button>
            <button type="submit" className="bt p" disabled={saving}>
              {saving ? 'Submitting…' : 'Submit Maintenance Request'}
            </button>
          </div>
        </form>
        </div>
      </div>
    </div>
  )
}

/* ----------------------------------------------------
   SCR-015: MAINTENANCE REQUEST DETAILS & TRIAGE MODAL
---------------------------------------------------- */
function RequestDetailModal({ request, users, canTriage, currentUserId, onClose, onConverted, onRejected }) {
  const { user: authUser } = useAuth()
  const activeUserId = currentUserId ?? authUser?.id
  const isSelfRequest =
    activeUserId != null &&
    request?.requested_by != null &&
    Number(request.requested_by) === Number(activeUserId)
  const canTriageRequest = Boolean(canTriage && request?.status === 'submitted' && !isSelfRequest)

  const technicians = users.filter((u) => ['technician', 'maintenance_engineer', 'maintenance_manager'].includes(u.role))
  const [priority, setPriority] = useState(request.severity || 'high')
  const [assignedTo, setAssignedTo] = useState(technicians[0]?.id ? String(technicians[0].id) : '')
  const [lotoRequired, setLotoRequired] = useState(
    request.asset_criticality === 'A' || ['electrical', 'safety'].includes(request.category)
  )
  const [dueDate, setDueDate] = useState('')
  const [estimatedHours, setEstimatedHours] = useState(2.0)
  const [notes, setNotes] = useState('')

  const [showRejectBox, setShowRejectBox] = useState(false)
  const [rejectReason, setRejectReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')

  useEffect(() => {
    const handleKey = (e) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', handleKey)
    return () => window.removeEventListener('keydown', handleKey)
  }, [onClose])

  const cat = CATEGORIES.find((c) => c.id === request.category) || { icon: '🔧', label: request.category }
  const st = STATUS_BADGES[request.status] || STATUS_BADGES.submitted

  const handleConvert = async (e) => {
    e.preventDefault()
    setBusy(true)
    setErr('')
    try {
      const res = await api.post(`/api/requests/${request.id}/convert`, {
        priority,
        assigned_to: assignedTo ? Number(assignedTo) : null,
        loto_required: lotoRequired,
        due_date: dueDate || null,
        estimated_hours: Number(estimatedHours) || 2.0,
        notes,
      })
      onConverted(res.job)
    } catch (e) {
      setErr(e.message || 'Failed to convert request')
    } finally {
      setBusy(false)
    }
  }

  const handleReject = async () => {
    if (!rejectReason.trim()) {
      setErr('Please provide a reason for rejecting this request.')
      return
    }
    setBusy(true)
    setErr('')
    try {
      await api.post(`/api/requests/${request.id}/reject`, { reason: rejectReason.trim() })
      onRejected()
    } catch (e) {
      setErr(e.message || 'Failed to reject request')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="scrim" onClick={onClose}>
      <div
        className="modal mb"
        role="dialog"
        aria-modal="true"
        onClick={(e) => e.stopPropagation()}
        style={{ maxWidth: '640px' }}
      >
        <div className="modal-header" style={{ alignItems: 'flex-start' }}>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
              <span style={{ fontFamily: 'monospace', fontWeight: 700, fontSize: '14px', color: 'var(--accent, #1d4ed8)' }}>
                {request.req_number}
              </span>
              <span
                className="b"
                style={{ background: st.bg, color: st.color, border: `1px solid ${st.border}`, fontSize: '11px', fontWeight: 600 }}
              >
                {st.label}
              </span>
              <SeverityPill severity={request.severity} />
              {request.machine_stopped && (
                <span className="b" style={{ background: 'var(--tint-red-bg)', color: 'var(--tint-red-text)', border: '1px solid var(--tint-red-border)', fontSize: '11px' }}>
                  ⚠️ Machine Stopped
                </span>
              )}
            </div>
            <h3 style={{ margin: '6px 0 2px 0', fontSize: '16px' }}>{request.title}</h3>
            <p className="muted" style={{ margin: 0, fontSize: '12px' }}>
              Reported by <strong>{request.requester_name}</strong> on {fmtDateTime(request.reported_down_at || request.created_at)}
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
        <ErrorNote error={err} />

        {/* Asset & Symptom Summary Box */}
        <div style={{ background: 'var(--subtle)', border: '1px solid var(--bd)', borderRadius: '8px', padding: '12px', marginBottom: '14px' }}>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '10px', fontSize: '12.5px' }}>
            <div>
              <div className="muted" style={{ fontSize: '11px' }}>Equipment</div>
              <div style={{ fontWeight: 600 }}>
                <span style={{ fontFamily: 'monospace' }}>{request.asset_code}</span> — {request.asset_name}
              </div>
              <div className="muted" style={{ fontSize: '11px' }}>📍 {request.asset_location}</div>
            </div>
            <div>
              <div className="muted" style={{ fontSize: '11px' }}>Symptom Category</div>
              <div style={{ fontWeight: 600 }}>{cat.icon} {cat.label}</div>
            </div>
          </div>

          {request.description && (
            <div style={{ marginTop: '10px', paddingTop: '10px', borderTop: '1px solid var(--bd)', fontSize: '12.5px', lineHeight: 1.45 }}>
              {request.description}
            </div>
          )}

          {request.photo_url && (
            <div style={{ marginTop: '10px' }}>
              <div className="muted" style={{ fontSize: '11px', marginBottom: '4px' }}>Operator Photo Evidence:</div>
              <img
                src={resolveUrl(request.photo_url)}
                alt="Breakdown evidence"
                style={{ maxWidth: '100%', maxHeight: '220px', borderRadius: '6px', border: '1px solid var(--bd)', objectFit: 'contain' }}
              />
            </div>
          )}
        </div>

        {/* Already Converted or Rejected Info */}
        {request.status === 'converted' && (
          <div style={{ background: 'var(--tint-green-bg)', border: '1px solid var(--tint-green-border)', borderRadius: '8px', padding: '12px', fontSize: '13px', color: 'var(--tint-green-deep)', marginBottom: '12px' }}>
            <strong>Approved &amp; Converted:</strong> Reviewed by {request.reviewer_name || 'Manager'}.
            {request.converted_job_id && (
              <div style={{ marginTop: '6px' }}>
                <Link to={`/jobs/${request.converted_job_id}`} className="bt p" style={{ display: 'inline-block', textDecoration: 'none' }}>
                  Open Work Order {request.converted_wo_number || `#${request.converted_job_id}`} →
                </Link>
              </div>
            )}
          </div>
        )}

        {request.status === 'rejected' && (
          <div style={{ background: 'var(--surface-soft)', border: '1px solid var(--border-subtle)', borderRadius: '8px', padding: '12px', fontSize: '13px', color: 'var(--tx)', marginBottom: '12px' }}>
            <strong>Closed / Rejected</strong> by {request.reviewer_name || 'Manager'}: {request.rejection_reason}
          </div>
        )}

        {/* Manager Triage & Conversion Form */}
        {canTriageRequest && (
          <form onSubmit={handleConvert} className="stack" style={{ gap: '10px', borderTop: '1px solid var(--bd)', paddingTop: '12px' }}>
            <h4 style={{ margin: 0, fontSize: '14px' }}>Manager Review — Convert to Work Order</h4>

            <div className="row" style={{ gap: '12px', display: 'flex' }}>
              <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: '4px' }}>
                <label htmlFor="triage-tech" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--mu)' }}>
                  Assign Technician *
                </label>
                <select id="triage-tech" value={assignedTo} onChange={(e) => setAssignedTo(e.target.value)} required>
                  <option value="">-- Select Technician / Engineer --</option>
                  {technicians.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name} ({t.role.replace(/_/g, ' ')})
                    </option>
                  ))}
                </select>
              </div>

              <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: '4px' }}>
                <label htmlFor="triage-priority" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--mu)' }}>
                  Work Order Priority
                </label>
                <select id="triage-priority" value={priority} onChange={(e) => setPriority(e.target.value)}>
                  <option value="low">Low</option>
                  <option value="medium">Medium</option>
                  <option value="high">High</option>
                  <option value="critical">Critical</option>
                </select>
              </div>
            </div>

            <div className="row" style={{ gap: '12px', display: 'flex', alignItems: 'center' }}>
              <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: '4px' }}>
                <label htmlFor="triage-due" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--mu)' }}>
                  Target Due Date (Optional)
                </label>
                <input id="triage-due" type="date" value={dueDate} onChange={(e) => setDueDate(e.target.value)} />
              </div>

              <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: '4px' }}>
                <label htmlFor="triage-hrs" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--mu)' }}>
                  Estimated Hours
                </label>
                <input
                  id="triage-hrs"
                  type="number"
                  step="0.5"
                  min="0.5"
                  value={estimatedHours}
                  onChange={(e) => setEstimatedHours(e.target.value)}
                />
              </div>
            </div>

            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <input
                id="triage-loto"
                type="checkbox"
                checked={lotoRequired}
                onChange={(e) => setLotoRequired(e.target.checked)}
                style={{ width: 'auto' }}
              />
              <label htmlFor="triage-loto" style={{ fontSize: '12.5px', fontWeight: 600, margin: 0, cursor: 'pointer' }}>
                🔒 Require LOTO Safety Lockout Permit before repair starts
              </label>
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <label htmlFor="triage-notes" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--mu)' }}>
                Supervisor Instructions (Optional)
              </label>
              <input
                id="triage-notes"
                type="text"
                placeholder="Instructions for technician, spare part prep, etc."
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
              />
            </div>

            {showRejectBox && (
              <div style={{ background: 'var(--tint-red-bg)', border: '1px solid var(--tint-red-border)', padding: '10px', borderRadius: '6px', display: 'flex', flexDirection: 'column', gap: '8px' }}>
                <label htmlFor="reject-reason" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--tint-red-text)' }}>
                  Rejection / Duplicate Reason *
                </label>
                <div className="row" style={{ gap: '8px' }}>
                  <input
                    id="reject-reason"
                    type="text"
                    placeholder="e.g. Duplicate of existing WO, or false alarm"
                    value={rejectReason}
                    onChange={(e) => setRejectReason(e.target.value)}
                    style={{ flex: 1 }}
                  />
                  <button type="button" className="bt" onClick={handleReject} disabled={busy} style={{ color: '#b91c1c', borderColor: '#fca5a5' }}>
                    Confirm Reject
                  </button>
                </div>
              </div>
            )}

            <div className="r" style={{ justifyContent: 'space-between', marginTop: '6px' }}>
              <button
                type="button"
                className="bt"
                onClick={() => setShowRejectBox(!showRejectBox)}
                style={{ color: 'var(--mu)' }}
              >
                {showRejectBox ? 'Hide Reject' : 'Reject / Duplicate'}
              </button>
              <div className="row" style={{ gap: '8px' }}>
                <button type="button" className="bt" onClick={onClose}>
                  Close
                </button>
                <button type="submit" className="bt p" disabled={busy}>
                  {busy ? 'Converting…' : 'Approve & Create Work Order →'}
                </button>
              </div>
            </div>
          </form>
        )}

        {!canTriageRequest && (
          <div className="r" style={{ marginTop: '8px' }}>
            <button type="button" className="bt" onClick={onClose}>
              Close
            </button>
          </div>
        )}
        </div>
      </div>
    </div>
  )
}
