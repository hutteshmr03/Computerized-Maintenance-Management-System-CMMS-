import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../auth.jsx'
import { Empty, ErrorNote, Loading, Modal, Pill, fmtDateTime, primarySiteLocations, siteLabelForLocation, useLoad, useToast } from '../ui.jsx'

const TONE = { pending: 'amber', approved: 'green', rejected: 'red' }
const LABEL = { pending: 'Waiting for approval', approved: 'Approved', rejected: 'Rejected' }

export default function Transfers() {
  const { user, can } = useAuth()
  const toast = useToast()
  const canRequest = can('asset.transfer')
  const canDetails = can('asset.details')
  const { data, error, loading, reload } = useLoad(() => api.get('/api/transfers'), [])
  const assets = useLoad(() => (canRequest ? api.get('/api/assets') : Promise.resolve([])), [canRequest])
  const locs = useLoad(() => (canRequest ? api.get('/api/locations') : Promise.resolve([])), [canRequest])

  const [showRequestModal, setShowRequestModal] = useState(false)
  const [reqAssetId, setReqAssetId] = useState('')
  const [reqToLocId, setReqToLocId] = useState('')
  const [reqReason, setReqReason] = useState('')
  const [reqSaving, setReqSaving] = useState(false)

  const [rejecting, setRejecting] = useState(null)
  const [reason, setReason] = useState('')
  const [err, setErr] = useState('')

  const movableAssets = (assets.data || []).filter((a) => a.is_movable)
  const allLocs = locs.data || []
  const siteLocs = primarySiteLocations(allLocs)
  const selectedAsset = movableAssets.find((a) => String(a.id) === String(reqAssetId))
  const selectedLocObj = allLocs.find((l) => l.name === selectedAsset?.location)
  const destinationLocs = siteLocs.filter((l) => {
    if (!selectedAsset) return true
    if (selectedLocObj?.site_id != null && l.site_id != null) {
      return l.site_id !== selectedLocObj.site_id
    }
    return l.name !== selectedAsset.location
  })

  const openRequestModal = () => {
    setErr('')
    const firstAsset = movableAssets[0]
    setReqAssetId(firstAsset ? String(firstAsset.id) : '')
    setReqToLocId('')
    setReqReason('')
    setShowRequestModal(true)
  }

  const submitTransferRequest = async (e) => {
    e.preventDefault()
    if (!reqAssetId || !reqToLocId) return
    setReqSaving(true)
    setErr('')
    try {
      await api.post(`/api/assets/${reqAssetId}/transfer`, {
        to_location_id: Number(reqToLocId),
        reason: reqReason.trim(),
      })
      toast('Transfer requested. A manager will review and approve.', 'ok')
      setShowRequestModal(false)
      reload()
    } catch (e2) {
      setErr(e2.message)
    } finally {
      setReqSaving(false)
    }
  }

  const decide = async (t, decision, why = '') => {
    setErr('')
    try {
      await api.post(`/api/transfers/${t.id}/${decision}`, { reason: why })
      toast(decision === 'approve' ? `Approved. ${t.asset.name} moved to ${t.to}.` : 'Transfer rejected.')
      setRejecting(null); setReason('')
      reload()
    } catch (e) { setErr(e.message) }
  }

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>Assets Transfer</h1>
          <p className="lead">Requests to move movable assets between locations.</p>
        </div>
        {canRequest && (
          <button type="button" className="bt p right" onClick={openRequestModal}>
            + Request Asset Transfer
          </button>
        )}
      </div>
      <ErrorNote error={error || err} />
      {loading && !data && <Loading />}
      {data && data.length === 0 && (
        <Empty title="No transfers yet">
          {canRequest
            ? 'Click "+ Request Asset Transfer" above to move a movable asset between locations.'
            : 'No transfer requests recorded yet.'}
        </Empty>
      )}
      {data && data.length > 0 && (
        <div className="card table-wrap" style={{ padding: 0 }}>
          <table>
            <thead><tr><th>Asset</th><th>Move</th><th>Requested by</th><th>Status</th><th /></tr></thead>
            <tbody>
              {data.map((t) => (
                <tr key={t.id}>
                  <td>
                    {canDetails ? (
                      <Link to={`/assets/${t.asset.id}`}>{t.asset.name}</Link>
                    ) : (
                      <strong>{t.asset.name}</strong>
                    )}
                    <div className="small muted">{t.asset.code}</div>
                  </td>
                  <td>{siteLabelForLocation(t.asset.from, allLocs)} to {siteLabelForLocation(t.to, allLocs)}</td>
                  <td>{t.requested_by}<div className="small muted">{fmtDateTime(t.created_at)}</div></td>
                  <td><Pill tone={TONE[t.status]}>{LABEL[t.status]}</Pill>{t.reason && <div className="small muted">{t.reason}</div>}</td>
                  <td>
                    {t.status === 'pending' && can('transfer.decide') && (
                      <div className="row" style={{ flexWrap: 'nowrap' }}>
                        {(t.requested_by_id !== user?.id || ['admin', 'super_admin'].includes(user?.role)) ? (
                          <button className="primary" onClick={() => decide(t, 'approve')}>Approve</button>
                        ) : (
                          <span className="small muted" style={{ alignSelf: 'center' }} title="Another authorized approver must approve this transfer">
                            Peer approval req.
                          </span>
                        )}
                        <button className="danger" onClick={() => setRejecting(t)}>Reject</button>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {showRequestModal && (
        <Modal title="Request Asset Transfer" onClose={() => setShowRequestModal(false)}>
          <form onSubmit={submitTransferRequest} className="stack">
            <ErrorNote error={err} />
            <div className="field">
              <label htmlFor="tr-asset">Movable Asset *</label>
              <select
                id="tr-asset"
                required
                value={reqAssetId}
                onChange={(e) => {
                  setReqAssetId(e.target.value)
                  setReqToLocId('')
                }}
              >
                <option value="">-- Select Movable Asset --</option>
                {movableAssets.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.code} — {a.name} ({siteLabelForLocation(a.location, allLocs)})
                  </option>
                ))}
              </select>
              {movableAssets.length === 0 && (
                <div className="hint">No movable assets found. Fixed installations cannot be transferred.</div>
              )}
            </div>
            <div className="field">
              <label htmlFor="tr-loc">Destination Location *</label>
              <select
                id="tr-loc"
                required
                value={reqToLocId}
                onChange={(e) => setReqToLocId(e.target.value)}
              >
                <option value="">-- Select Target Location --</option>
                {destinationLocs.map((l) => (
                  <option key={l.id} value={l.id}>
                    {l.displayName}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="tr-reason">Reason / Transfer Note (Optional)</label>
              <input
                id="tr-reason"
                type="text"
                placeholder="e.g. Needed at Plant B loading bay"
                value={reqReason}
                onChange={(e) => setReqReason(e.target.value)}
              />
            </div>
            <div className="row" style={{ justifyContent: 'flex-end' }}>
              <button type="button" className="bt" onClick={() => setShowRequestModal(false)} disabled={reqSaving}>
                Cancel
              </button>
              <button type="submit" className="bt p" disabled={reqSaving || !reqAssetId || !reqToLocId}>
                {reqSaving ? 'Submitting…' : 'Request Transfer'}
              </button>
            </div>
          </form>
        </Modal>
      )}
      {rejecting && (
        <Modal title="Reject transfer" onClose={() => setRejecting(null)}>
          <div className="field"><label htmlFor="r">Reason for rejecting</label>
            <textarea id="r" value={reason} onChange={(e) => setReason(e.target.value)} autoFocus />
            <div className="hint">The person who asked will see this.</div></div>
          <div className="row"><button className="danger" disabled={!reason.trim()} onClick={() => decide(rejecting, 'reject', reason)}>Reject transfer</button>
            <button onClick={() => setRejecting(null)}>Cancel</button></div>
        </Modal>
      )}
    </div>
  )
}
