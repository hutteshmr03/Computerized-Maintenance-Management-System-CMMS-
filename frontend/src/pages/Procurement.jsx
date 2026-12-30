import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../auth.jsx'
import {
  ErrorNote,
  Loading,
  Modal,
  PaginationBar,
  money,
  fmtDate,
  useLoad,
  useToast,
} from '../ui.jsx'

const PAGE_SIZE = 100

export default function Procurement() {
  const { can } = useAuth()
  const toast = useToast()
  const [filterStatus, setFilterStatus] = useState('')
  const [page, setPage] = useState(0)
  const { data: pageData, loading, error, reload } = useLoad(
    () => api.getPage(`/api/procurement/requests?status=${encodeURIComponent(filterStatus)}`, { limit: PAGE_SIZE, offset: page * PAGE_SIZE }),
    [filterStatus, page],
  )
  const requests = pageData?.items
  const totalRequests = pageData?.total ?? (requests?.length || 0)
  const canViewParts = can('part.view') || can('part.manage')
  const canCreatePr = can('procurement.manage')
  const { data: parts } = useLoad(
    () => (canViewParts || canCreatePr ? api.getAll('/api/parts') : Promise.resolve([])),
    [canViewParts, canCreatePr]
  )
  const [showAddModal, setShowAddModal] = useState(false)
  const [preselectedPartId, setPreselectedPartId] = useState('')
  const [rejectingPr, setRejectingPr] = useState(null)

  const lowStockParts = (parts || []).filter((p) => p.low)

  const handleAction = async (prId, action, payload = undefined) => {
    try {
      await api.post(`/api/procurement/requests/${prId}/action/${action}`, payload)
      toast(`Purchase request updated (${action}).`, 'ok')
      reload()
    } catch (err) {
      toast(err.message, 'bad')
    }
  }

  const openNewPrForPart = (partId) => {
    setPreselectedPartId(partId)
    setShowAddModal(true)
  }

  const filteredRequests = (requests || []).filter((r) => {
    return !filterStatus || r.status === filterStatus
  })

  return (
    <div className="stack" style={{ maxWidth: '100%' }}>
      <div className="page-head">
        <div>
          <h1>Spare Parts Procurement Workflow</h1>
          <p className="lead">
            Automated stock monitoring: Reorder → Purchase Request → Approval → Order → Warehouse Receipt.
          </p>
        </div>
        <div className="row" style={{ gap: '8px' }}>
          {canCreatePr && (
            <button className="bt p" onClick={() => { setPreselectedPartId(''); setShowAddModal(true) }}>
              + Create Purchase Request
            </button>
          )}
          {canViewParts && (
            <Link to="/parts" className="bt">
              Parts Inventory
            </Link>
          )}
        </div>
      </div>

      <ErrorNote error={error} />

      {/* Low stock reorder alert banner */}
      {lowStockParts.length > 0 && (
        <div
          className="card"
          style={{
            backgroundColor: 'var(--warn-bg)',
            borderLeft: '4px solid var(--amb)',
            padding: '12px 16px',
            marginBottom: '14px',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px' }}>
            <div>
              <strong style={{ color: 'var(--amb)' }}>⚠️ {lowStockParts.length} Parts Below Reorder Level</strong>
              <div className="small muted">Stock levels have dropped below safe minimum thresholds.</div>
            </div>
            {canCreatePr && (
              <div className="row" style={{ gap: '8px' }}>
                {lowStockParts.slice(0, 3).map((p) => (
                  <button
                    key={p.id}
                    className="bt small"
                    onClick={() => openNewPrForPart(p.id)}
                    style={{ backgroundColor: 'var(--card)', borderColor: 'var(--amb)' }}
                  >
                    Order {p.name} ({p.order_qty} {p.unit})
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Filter Toolbar */}
      <div className="card tb" style={{ alignItems: 'center', gap: '12px', marginBottom: '14px' }}>
        <select value={filterStatus} onChange={(e) => { setFilterStatus(e.target.value); setPage(0) }} style={{ width: '200px' }}>
          <option value="">All PR Statuses</option>
          <option value="requested">Requested (Pending Approval)</option>
          <option value="approved">Approved</option>
          <option value="ordered">Ordered from Vendor</option>
          <option value="received">Received in Warehouse</option>
          <option value="rejected">Rejected</option>
        </select>
        <div className="small muted right" style={{ marginLeft: 'auto' }}>
          Showing {filteredRequests.length} of {totalRequests} purchase requests
        </div>
      </div>

      {loading && <Loading />}

      <div className="card table-wrap" style={{ padding: 0 }}>
        <table className="table" style={{ width: '100%', borderCollapse: 'collapse' }}>
          <thead>
            <tr style={{ textAlign: 'left', borderBottom: '2px solid var(--line)' }}>
              <th style={{ padding: '12px' }}>PR Number</th>
              <th style={{ padding: '12px' }}>Spare Part</th>
              <th style={{ padding: '12px' }}>Order Qty</th>
              <th style={{ padding: '12px' }}>Est. Cost</th>
              <th style={{ padding: '12px' }}>Vendor</th>
              <th style={{ padding: '12px' }}>Status</th>
              <th style={{ padding: '12px', textAlign: 'right' }}>Workflow Actions</th>
            </tr>
          </thead>
          <tbody>
            {filteredRequests.length === 0 ? (
              <tr>
                <td colSpan="7" style={{ padding: '2rem', textAlign: 'center', color: 'var(--ink-3)' }}>
                  No purchase requests found.
                </td>
              </tr>
            ) : (
              filteredRequests.map((r) => {
                return (
                  <tr key={r.id} style={{ borderBottom: '1px solid var(--line)' }}>
                    <td style={{ padding: '12px', fontWeight: 600, fontFamily: 'monospace' }}>
                      {r.pr_number}
                      <div className="small muted">{fmtDate(r.created_at)}</div>
                    </td>

                    <td style={{ padding: '12px' }}>
                      <div style={{ fontWeight: 600 }}>{r.part?.name}</div>
                      <div className="small muted">
                        SKU: {r.part?.sku} • Curr Stock: {r.part?.stock}
                      </div>
                    </td>

                    <td style={{ padding: '12px', fontWeight: 600 }}>
                      {r.qty} pcs
                    </td>

                    <td style={{ padding: '12px', fontWeight: 600 }}>
                      {money(r.estimated_cost)}
                    </td>

                    <td style={{ padding: '12px' }}>
                      {r.vendor || 'Standard Supplier'}
                    </td>

                    <td style={{ padding: '12px' }}>
                      <span
                        className={`badge ${
                          r.status === 'received'
                            ? 'green'
                            : r.status === 'ordered'
                            ? 'blue'
                            : r.status === 'approved'
                            ? 'amber'
                            : r.status === 'rejected'
                            ? 'red'
                            : 'grey'
                        }`}
                        style={{ textTransform: 'capitalize' }}
                      >
                        {r.status}
                      </span>
                      {r.status === 'rejected' && r.rejection_reason && (
                        <div className="small" style={{ color: 'var(--bad, #b91c1c)', marginTop: '4px' }}>
                          Reason: {r.rejection_reason}
                        </div>
                      )}
                    </td>

                    <td style={{ padding: '12px', textAlign: 'right' }}>
                      <div className="row" style={{ justifyContent: 'flex-end', gap: '6px' }}>
                        {r.status === 'requested' && can('procurement.approve') && (
                          <>
                            <button
                              type="button"
                              className="small ok"
                              style={{ backgroundColor: 'var(--ok)', color: '#fff' }}
                              onClick={() => handleAction(r.id, 'approve')}
                            >
                              ✓ Approve
                            </button>
                            <button
                              type="button"
                              className="small bad"
                              style={{ backgroundColor: 'var(--bad, #dc2626)', color: '#fff' }}
                              onClick={() => setRejectingPr(r)}
                            >
                              ✕ Reject
                            </button>
                          </>
                        )}

                        {r.status === 'approved' && can('procurement.order') && (
                          <button
                            type="button"
                            className="small primary"
                            onClick={() => handleAction(r.id, 'order')}
                          >
                            📦 Place Order
                          </button>
                        )}

                        {r.status === 'ordered' && can('procurement.receive') && (
                          <button
                            type="button"
                            className="small ok"
                            style={{ backgroundColor: 'var(--ok)', color: '#fff' }}
                            onClick={() => handleAction(r.id, 'receive')}
                            title="Receive goods into stock (increments inventory level)"
                          >
                            📥 Mark Received
                          </button>
                        )}

                        {r.status === 'received' && (
                          <span className="small muted">Stock Replenished</span>
                        )}
                        {r.status === 'rejected' && (
                          <span className="small" style={{ color: 'var(--bad, #b91c1c)', fontWeight: 600 }}>
                            Rejected{r.approved_by ? ` by ${r.approved_by}` : ''}
                          </span>
                        )}
                      </div>
                    </td>
                  </tr>
                )
              })
            )}
          </tbody>
        </table>
      </div>

      <PaginationBar page={page} pageSize={PAGE_SIZE} total={totalRequests} onPageChange={setPage} itemLabel="purchase requests" />

      {showAddModal && (
        <CreatePRModal
          initialPartId={preselectedPartId}
          parts={parts || []}
          onClose={() => setShowAddModal(false)}
          onAdded={() => {
            setShowAddModal(false)
            reload()
            toast('Purchase request submitted.', 'ok')
          }}
        />
      )}

      {rejectingPr && (
        <RejectPRModal
          pr={rejectingPr}
          onClose={() => setRejectingPr(null)}
          onConfirm={async (reason) => {
            await handleAction(rejectingPr.id, 'reject', { reason })
            setRejectingPr(null)
          }}
        />
      )}
    </div>
  )
}

function RejectPRModal({ pr, onClose, onConfirm }) {
  const [reason, setReason] = useState('')
  const [saving, setSaving] = useState(false)

  const handleSubmit = async (e) => {
    e.preventDefault()
    setSaving(true)
    try {
      await onConfirm(reason)
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title={`Reject Purchase Request — ${pr.pr_number}`} onClose={onClose}>
      <form onSubmit={handleSubmit} className="stack">
        <div className="small muted">
          Part: <strong>{pr.part?.name}</strong> ({pr.qty} pcs)
        </div>
        <div>
          <label>Rejection Reason (Optional)</label>
          <textarea
            rows="3"
            placeholder="e.g. Budget hold, alternate vendor required, excess stock..."
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
        </div>
        <div className="row" style={{ justifyContent: 'flex-end', gap: '8px' }}>
          <button type="button" className="bt" onClick={onClose}>Cancel</button>
          <button type="submit" className="bt" style={{ backgroundColor: 'var(--bad, #dc2626)', color: '#fff', borderColor: 'var(--bad, #dc2626)' }} disabled={saving}>
            {saving ? 'Rejecting…' : 'Confirm Reject'}
          </button>
        </div>
      </form>
    </Modal>
  )
}

function CreatePRModal({ initialPartId, parts, onClose, onAdded }) {
  const [partId, setPartId] = useState(initialPartId || '')
  const [qty, setQty] = useState(10)
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  const selectedPart = parts.find((p) => String(p.id) === String(partId))

  const handleSubmit = async (e) => {
    e.preventDefault()
    const qtyStr = String(qty ?? '').trim()
    if (!/^\d+$/.test(qtyStr) || Number(qtyStr) < 1) {
      setErr('Quantity must be a whole number of at least 1')
      return
    }
    const parsedQty = Number(qtyStr)
    setSaving(true)
    setErr('')
    try {
      await api.post('/api/procurement/requests', {
        part_id: parseInt(partId, 10),
        qty: parsedQty,
      })
      onAdded()
    } catch (e) {
      setErr(e.message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title="Create Purchase Request" onClose={onClose}>
      <form onSubmit={handleSubmit} className="modal-form-compact">
        <ErrorNote error={err} />

        <div>
          <label>Spare Part *</label>
          <select required value={partId} onChange={(e) => setPartId(e.target.value)}>
            <option value="">Select spare part...</option>
            {parts.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name} ({p.sku}) — Stock: {p.stock} / Min: {p.min_level}
              </option>
            ))}
          </select>
        </div>

        {selectedPart && (
          <div style={{ backgroundColor: 'var(--paper)', padding: '10px', borderRadius: '6px', fontSize: '0.85rem' }}>
            <div>Vendor: <strong>{selectedPart.vendor}</strong></div>
            <div>Unit Cost: <strong>{money(selectedPart.unit_cost)}</strong></div>
            <div>Bin Location: <strong>{selectedPart.location_bin}</strong></div>
          </div>
        )}

        <div>
          <label>Quantity to Order *</label>
          <input
            type="number"
            min="1"
            required
            value={qty}
            onChange={(e) => setQty(e.target.value)}
          />
        </div>

        {selectedPart && (
          <div>
            <label>Estimated Total Cost</label>
            <div style={{ fontSize: '1.2rem', fontWeight: 600, color: 'var(--ink)' }}>
              {money(selectedPart.unit_cost * (qty || 0))}
            </div>
          </div>
        )}

        <div className="row" style={{ justifyContent: 'flex-end', marginTop: '4px' }}>
          <button type="button" onClick={onClose}>Cancel</button>
          <button type="submit" className="primary" disabled={saving}>
            {saving ? 'Submitting…' : 'Submit Request'}
          </button>
        </div>
      </form>
    </Modal>
  )
}
