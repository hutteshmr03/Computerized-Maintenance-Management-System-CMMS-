import { useState, useRef } from 'react'
import { Link, useParams } from 'react-router-dom'
import { QRCodeSVG } from 'qrcode.react'
import { api, resolveUrl } from '../api'
import { useAuth } from '../auth.jsx'
import {
  CriticalityBadge,
  Empty,
  ErrorNote,
  JobRow,
  Loading,
  Modal,
  Pill,
  fmtDate,
  fmtDateTime,
  money,
  num,
  primarySiteLocations,
  siteLabelForLocation,
  useLoad,
  useToast,
} from '../ui.jsx'

export default function AssetDetail() {
  const { id } = useParams()
  const { can } = useAuth()
  const canViewDetails = can('asset.details')
  const toast = useToast()
  const { data: a, error, loading, reload } = useLoad(
    () => (canViewDetails ? api.get(`/api/assets/${id}`) : Promise.resolve(null)),
    [id, canViewDetails],
    `asset:${id}`
  )
  const locs = useLoad(() => (canViewDetails ? api.get('/api/locations') : Promise.resolve([])), [canViewDetails], 'static:locs')
  const parts = useLoad(() => (canViewDetails ? api.getAll('/api/parts') : Promise.resolve([])), [canViewDetails], 'static:parts')
  const [tab, setTab] = useState('jobs')
  const [target, setTarget] = useState('')
  const [err, setErr] = useState('')

  // Modals
  const [showUploadDoc, setShowUploadDoc] = useState(false)
  const [showAddBom, setShowAddBom] = useState(false)
  const [editingAsset, setEditingAsset] = useState(false)

  if (!canViewDetails) {
    return (
      <div className="stack page-asset-detail">
        <p className="small"><Link to="/assets">← Assets list</Link></p>
        <div className="note warn">
          Access restricted: your role does not include the <strong>View Asset Details</strong> privilege.
        </div>
      </div>
    )
  }
  if (loading && !a) return <Loading />
  if (error) return <ErrorNote error={error} />

  const scanUrl = `${window.location.origin}/scan/${a.code}`
  const transfer = async () => {
    setErr('')
    try {
      await api.post(`/api/assets/${a.id}/transfer`, { to_location_id: Number(target) })
      toast('Transfer requested. A manager will review and approve.', 'ok')
      setTarget('')
      reload()
    } catch (e) {
      setErr(e.message)
    }
  }

  return (
    <div className="stack page-asset-detail">
      <p className="small ad-breadcrumb">
        <Link to="/assets">← Assets list</Link> | <Link to="/hierarchy">Asset tree hierarchy</Link>
      </p>

      <div className="page-head ad-header">
        <div className="ad-identity">
          <div className="row ad-badges-row">
            <span style={{ fontFamily: 'monospace', fontWeight: 600 }}>{a.code}</span>
            <span className="badge grey" style={{ textTransform: 'capitalize' }}>Tier: {a.tier || 'Asset'}</span>
            {a.criticality && <CriticalityBadge grade={a.criticality} />}
            {a.under_warranty && <span className="badge green">Warranty Active</span>}
          </div>
          <h1>{a.name}</h1>
          <p className="lead">
            {a.utility_type || 'Industrial Equipment'} {(a.purchased_from || a.manufacturer) ? `• Vendor: ${a.purchased_from || a.manufacturer}` : ''} {a.serial_number ? `(S/N: ${a.serial_number})` : ''}
          </p>
        </div>

        <div className="ad-header-actions">
          <div
            className="qr-frame"
            title={`Equipment QR Tag (${a.code})`}
          >
            <QRCodeSVG value={scanUrl} size={74} level="M" />
          </div>

          <div className="right row">
            {can('job.create') && (
              <Link className="btn primary" to={`/jobs/new?asset_id=${a.id}`}>
                + Raise Work Order
              </Link>
            )}
          </div>
        </div>
      </div>

      {a.open_job_id && (
        <div className="note warn">
          ⚠️ Open Work Order Active: <Link to={`/jobs/${a.open_job_id}`}>WO #{a.open_job_id}</Link> must be completed before raising another job on this equipment.
        </div>
      )}

      {/* Main Details */}
      <section className="card ad-spec-card">
        <div>
            <div className="ad-card-head">
              <h2>Equipment Specification (ISO 55001)</h2>
              <div className="row" style={{ gap: '8px', alignItems: 'center' }}>
                {can('asset.edit') && (
                  <button type="button" className="bt" style={{ fontSize: '11.5px', padding: '4px 10px' }} onClick={() => setEditingAsset(true)}>
                    Edit Specs
                  </button>
                )}
                <span className="badge grey small">Technical Specs</span>
              </div>
            </div>
            <dl className="facts">
              <div>
                <dt>Physical Location</dt>
                <dd>{siteLabelForLocation(a.location, locs.data || [])}</dd>
              </div>
              <div>
                <dt>Cost Centre</dt>
                <dd>{a.cost_centre || 'Standard Plant'}</dd>
              </div>
              <div>
                <dt>Mobility</dt>
                <dd>{a.is_movable ? 'Movable Equipment' : 'Fixed Installation'}</dd>
              </div>
              <div>
                <dt>Running Hours</dt>
                <dd>{a.running_hours != null ? `${a.running_hours} h` : '—'}</dd>
              </div>
              <div>
                <dt>Vendor Name</dt>
                <dd>{a.purchased_from || a.manufacturer || '—'}</dd>
              </div>
              <div>
                <dt>Total Cost</dt>
                <dd>{money(a.purchase_cost || a.replacement_value)}</dd>
              </div>
              <div>
                <dt>Purchase Date</dt>
                <dd>{a.purchase_date ? fmtDate(a.purchase_date) : a.install_date ? fmtDate(a.install_date) : '—'}</dd>
              </div>
              <div>
                <dt>Calibration</dt>
                <dd>{a.requires_calibration !== false ? 'Yes (Required)' : 'No (Not Required)'}</dd>
              </div>
              <div>
                <dt>Expected Life</dt>
                <dd>{a.expected_life_years ? `${a.expected_life_years} years` : '—'}</dd>
              </div>
              <div>
                <dt>Hierarchy Parent</dt>
                <dd>{a.parent ? `${a.parent.name} (${a.parent.code})` : 'Top Node'}</dd>
              </div>
            </dl>
          </div>

          {a.is_movable && can('asset.transfer') && (
            <div style={{ marginTop: '16px', borderTop: '1px solid var(--bd)', paddingTop: '12px' }}>
              <h3 style={{ fontSize: '13px', marginBottom: '8px' }}>Relocate Asset (Location Transfer)</h3>
              {a.pending_transfer ? (
                <p className="muted small">A transfer request for this equipment is currently pending manager approval.</p>
              ) : (
                <>
                  <ErrorNote error={err} />
                  <div className="row" style={{ flexWrap: 'nowrap', gap: '8px' }}>
                    <select
                      aria-label="New location"
                      value={target}
                      onChange={(e) => setTarget(e.target.value)}
                      style={{ flex: 1 }}
                    >
                      <option value="">Select target destination...</option>
                      {(() => {
                        const allLocs = locs.data || []
                        const curLoc = allLocs.find((l) => l.name === a.location)
                        return primarySiteLocations(allLocs)
                          .filter((l) => (curLoc?.site_id != null && l.site_id != null ? l.site_id !== curLoc.site_id : l.name !== a.location))
                          .map((l) => (
                            <option key={l.id} value={l.id}>
                              {l.displayName}
                            </option>
                          ))
                      })()}
                    </select>
                    <button onClick={transfer} disabled={!target} className="primary small">
                      Request Transfer
                    </button>
                  </div>
                </>
              )}
            </div>
          )}
        </section>

      {/* Hidden print label: strictly for window.print() output */}
      <div className="label-print" style={{ display: 'none' }} aria-hidden="true">
        <QRCodeSVG value={scanUrl} size={180} level="H" />
        <div style={{ fontWeight: 800, fontSize: 20, marginTop: '12px', letterSpacing: '0.05em' }}>
          {a.code}
        </div>
        <div style={{ fontSize: 15, fontWeight: 600, marginTop: '4px' }}>{a.name}</div>
        <div style={{ fontSize: 12, color: '#555', marginTop: '4px' }}>
          {a.category || 'Equipment'} • {a.location}
        </div>
      </div>

      {/* Tabs Section */}
      <div className="ad-tabs-section">
        <div className="tabs" role="tablist">
          <button role="tab" aria-selected={tab === 'jobs'} onClick={() => setTab('jobs')}>
            Work Orders ({a.jobs?.length || 0})
          </button>
          <button role="tab" aria-selected={tab === 'documents'} onClick={() => setTab('documents')}>
            Documents & Manuals ({a.documents?.length || 0})
          </button>
          <button role="tab" aria-selected={tab === 'bom'} onClick={() => setTab('bom')}>
            Bill of Materials ({a.bom?.length || 0})
          </button>
          <button role="tab" aria-selected={tab === 'history'} onClick={() => setTab('history')}>
            Location Log ({a.history?.length || 0})
          </button>
        </div>

        {/* Tab 1: Work orders */}
        {tab === 'jobs' && (
          <div>
            {!a.jobs || a.jobs.length === 0 ? (
              <Empty title="No work orders on record">
                Report a problem or trigger scheduled servicing to begin maintenance logging.
              </Empty>
            ) : (
              <div className="tickets">
                {a.jobs.map((j) => (
                  <JobRow key={j.id} job={j} showAsset={false} />
                ))}
              </div>
            )}
          </div>
        )}

        {/* Tab 2: Documents */}
        {tab === 'documents' && (
          <div className="card stack ad-tab-card">
            <div className="ad-card-head">
              <h3>Attached Manuals, CE Certificates & Schematics</h3>
              {can('doc.manage') && (
                <button className="small primary" onClick={() => setShowUploadDoc(true)}>
                  + Upload Document
                </button>
              )}
            </div>

            {!a.documents || a.documents.length === 0 ? (
              <p className="muted">No technical manuals or calibration certificates attached yet.</p>
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Title & File</th>
                      <th>Document Type</th>
                      <th>Version</th>
                      <th>Uploaded By</th>
                      <th style={{ textAlign: 'right' }}>Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {a.documents.map((d) => (
                      <tr key={d.id}>
                        <td>
                          <strong>📄 {d.title}</strong>
                          <div className="small muted">{d.filename}</div>
                        </td>
                        <td>
                          <span className="badge blue small" style={{ textTransform: 'uppercase' }}>
                            {d.doc_type}
                          </span>
                        </td>
                        <td style={{ fontWeight: 600 }}>v{d.version}</td>
                        <td style={{ fontSize: '0.85rem' }}>
                          {d.uploaded_by}
                          <div className="small muted">{fmtDate(d.uploaded_at)}</div>
                        </td>
                        <td style={{ textAlign: 'right' }}>
                          <a href={resolveUrl(d.url)} target="_blank" rel="noreferrer" className="btn small">
                            Download 📥
                          </a>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}

        {/* Tab 3: Bill of Materials (BOM) */}
        {tab === 'bom' && (
          <div className="card stack ad-tab-card">
            <div className="ad-card-head">
              <h3>Asset Bill of Materials (BOM)</h3>
              {can('bom.manage') && (
                <button className="small primary" onClick={() => setShowAddBom(true)}>
                  + Add Spare Part to BOM
                </button>
              )}
            </div>
            <p className="small muted" style={{ margin: 0 }}>
              These components automatically pre-fill work orders raised against this equipment.
            </p>

            {!a.bom || a.bom.length === 0 ? (
              <p className="muted">No spare parts linked to this asset's BOM.</p>
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Component Name</th>
                      <th>SKU</th>
                      <th>Recommended Qty</th>
                      <th>Warehouse Stock</th>
                      <th>Unit Cost</th>
                    </tr>
                  </thead>
                  <tbody>
                    {a.bom.map((b) => (
                      <tr key={b.id}>
                        <td style={{ fontWeight: 600 }}>{b.name}</td>
                        <td style={{ fontFamily: 'monospace' }}>{b.sku}</td>
                        <td style={{ fontWeight: 600 }}>
                          {b.qty_recommended} {b.unit}
                        </td>
                        <td>
                          <span className={`badge ${b.stock <= 4 ? 'amber' : 'green'} small`}>
                            {b.stock} {b.unit} available
                          </span>
                        </td>
                        <td>{money(b.unit_cost)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}

        {/* Tab 4: Location History */}
        {tab === 'history' && (
          <div className="card table-wrap ad-tab-card ad-history-card">
            <table>
              <thead>
                <tr>
                  <th>Timestamp</th>
                  <th>Origin</th>
                  <th>Destination</th>
                </tr>
              </thead>
              <tbody>
                {a.history.map((h, i) => (
                  <tr key={i}>
                    <td>{fmtDateTime(h.at)}</td>
                    <td>{h.from || 'Installation'}</td>
                    <td><strong>{h.to}</strong></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {showUploadDoc && (
        <UploadDocModal
          assetId={a.id}
          onClose={() => setShowUploadDoc(false)}
          onSuccess={() => {
            setShowUploadDoc(false)
            reload()
            toast('Technical document attached.', 'ok')
          }}
        />
      )}

      {showAddBom && (
        <AddBomModal
          assetId={a.id}
          parts={parts.data || []}
          onClose={() => setShowAddBom(false)}
          onSuccess={() => {
            setShowAddBom(false)
            reload()
            toast('Part added to Bill of Materials.', 'ok')
          }}
        />
      )}
      {editingAsset && (
        <EditAssetModal
          asset={a}
          locations={locs.data || []}
          canTransfer={can('asset.transfer')}
          onClose={() => setEditingAsset(false)}
          onSaved={() => {
            setEditingAsset(false)
            reload()
            toast('Asset specification updated.', 'ok')
          }}
        />
      )}
    </div>
  )
}

function EditAssetModal({ asset, locations, canTransfer, onClose, onSaved }) {
  const siteLocations = primarySiteLocations(locations)
  const [f, setF] = useState({
    name: asset.name || '',
    criticality: asset.criticality || 'B',
    requires_calibration: asset.requires_calibration !== false,
    under_warranty: Boolean(asset.under_warranty),
    oee_performance_pct: asset.oee_performance_pct ?? '',
    oee_quality_pct: asset.oee_quality_pct ?? '',
  })
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  const submit = async (e) => {
    e.preventDefault()
    setSaving(true)
    setErr('')
    try {
      await api.put(`/api/assets/${asset.id}`, {
        name: f.name.trim(),
        criticality: f.criticality,
        requires_calibration: f.requires_calibration,
        under_warranty: f.under_warranty,
        oee_performance_pct: f.oee_performance_pct !== '' ? Number(f.oee_performance_pct) : null,
        oee_quality_pct: f.oee_quality_pct !== '' ? Number(f.oee_quality_pct) : null,
      })
      onSaved()
    } catch (ex) {
      setErr(ex.message || 'Failed to update asset')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title={`Edit Asset — ${asset.code}`} onClose={onClose}>
      <form onSubmit={submit} className="stack">
        <ErrorNote error={err} />
        <div>
          <label>Asset Name *</label>
          <input required value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
        </div>
        <div className="grid2" style={{ gap: '12px' }}>
          <div>
            <label>Location *</label>
            <select
              value={asset.location_id ? String(asset.location_id) : ''}
              disabled
              title="Location changes require an approved Asset Transfer"
            >
              {siteLocations.map((l) => (
                <option key={l.id} value={l.id}>{l.displayName}</option>
              ))}
              {!siteLocations.some((l) => String(l.id) === String(asset.location_id)) && (
                <option value={asset.location_id ? String(asset.location_id) : ''}>
                  {siteLabelForLocation(asset.location, locations) || 'Current Location'}
                </option>
              )}
            </select>
            <div className="small muted" style={{ marginTop: '4px' }}>
              {canTransfer ? (
                <>Location changes require an approved <Link to="/transfers" onClick={onClose}>Asset Transfer</Link>.</>
              ) : (
                'Location changes require an approved Asset Transfer.'
              )}
            </div>
          </div>
          <div>
            <label>Criticality</label>
            <select value={f.criticality} onChange={(e) => setF({ ...f, criticality: e.target.value })}>
              <option value="A">A — Critical</option>
              <option value="B">B — Important</option>
              <option value="C">C — Standard</option>
            </select>
          </div>
        </div>
        <div className="grid2" style={{ gap: '12px' }}>
          <div>
            <label>OEE Performance % (Optional)</label>
            <input
              type="number"
              min="0"
              max="100"
              step="0.1"
              placeholder="94.0 (assumed)"
              value={f.oee_performance_pct}
              onChange={(e) => setF({ ...f, oee_performance_pct: e.target.value })}
            />
          </div>
          <div>
            <label>OEE Quality % (Optional)</label>
            <input
              type="number"
              min="0"
              max="100"
              step="0.1"
              placeholder="98.5 (assumed)"
              value={f.oee_quality_pct}
              onChange={(e) => setF({ ...f, oee_quality_pct: e.target.value })}
            />
          </div>
        </div>
        <div className="row" style={{ gap: '16px', flexWrap: 'wrap' }}>
          <label style={{ display: 'flex', alignItems: 'center', gap: '8px', cursor: 'pointer', margin: 0 }}>
            <input
              type="checkbox"
              style={{ width: 'auto', minHeight: 0, margin: 0 }}
              checked={f.requires_calibration}
              onChange={(e) => setF({ ...f, requires_calibration: e.target.checked })}
            />
            Requires Calibration
          </label>
          <label style={{ display: 'flex', alignItems: 'center', gap: '8px', cursor: 'pointer', margin: 0 }}>
            <input
              type="checkbox"
              style={{ width: 'auto', minHeight: 0, margin: 0 }}
              checked={f.under_warranty}
              onChange={(e) => setF({ ...f, under_warranty: e.target.checked })}
            />
            Under Warranty
          </label>
        </div>
        <div className="row" style={{ justifyContent: 'flex-end', marginTop: '0.5rem' }}>
          <button type="button" onClick={onClose}>Cancel</button>
          <button type="submit" className="primary" disabled={saving}>
            {saving ? 'Saving…' : 'Save Changes'}
          </button>
        </div>
      </form>
    </Modal>
  )
}

function UploadDocModal({ assetId, onClose, onSuccess }) {
  const [title, setTitle] = useState('')
  const [docType, setDocType] = useState('manual')
  const [version, setVersion] = useState('1.0')
  const [notes, setNotes] = useState('')
  const [file, setFile] = useState(null)
  const [uploading, setUploading] = useState(false)
  const [err, setErr] = useState('')

  const handleSubmit = async (e) => {
    e.preventDefault()
    if (!file) return
    setUploading(true)
    setErr('')
    try {
      const form = new FormData()
      form.append('file', file)
      form.append('title', title)
      form.append('doc_type', docType)
      form.append('version', version)
      form.append('notes', notes)
      await api.upload(`/api/assets/${assetId}/documents`, form)
      onSuccess()
    } catch (e) {
      setErr(e.message)
    } finally {
      setUploading(false)
    }
  }

  return (
    <Modal title="Attach Equipment Document" onClose={onClose}>
      <form onSubmit={handleSubmit} className="stack">
        <ErrorNote error={err} />

        <div>
          <label>Document Title *</label>
          <input
            type="text"
            required
            placeholder="e.g. Electrical Manifold Schematic DIN EN 61082"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
        </div>

        <div className="row">
          <div style={{ flex: 1 }}>
            <label>Document Type *</label>
            <select value={docType} onChange={(e) => setDocType(e.target.value)}>
              <option value="manual">Operation & Maintenance Manual</option>
              <option value="ce_certificate">CE Declaration of Conformity</option>
              <option value="calibration">Calibration Protocol (ISO 17025)</option>
              <option value="schematic">Hydraulic / Electrical Schematic</option>
            </select>
          </div>

          <div style={{ flex: 1 }}>
            <label>Revision / Version *</label>
            <input
              type="text"
              required
              value={version}
              onChange={(e) => setVersion(e.target.value)}
            />
          </div>
        </div>

        <div>
          <label>File Upload (PDF, DWG, Image) *</label>
          <input
            type="file"
            required
            onChange={(e) => setFile(e.target.files[0])}
          />
        </div>

        <div>
          <label>Notes / Context</label>
          <input
            type="text"
            placeholder="e.g. TÜV Rheinland certified overhaul document"
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
          />
        </div>

        <div className="row" style={{ justifyContent: 'flex-end', marginTop: '1rem' }}>
          <button type="button" onClick={onClose}>Cancel</button>
          <button type="submit" className="primary" disabled={uploading}>
            {uploading ? 'Uploading…' : 'Attach Document'}
          </button>
        </div>
      </form>
    </Modal>
  )
}

function AddBomModal({ assetId, parts, onClose, onSuccess }) {
  const [partId, setPartId] = useState('')
  const [qty, setQty] = useState(1)
  const [notes, setNotes] = useState('')
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  const handleSubmit = async (e) => {
    e.preventDefault()
    setSaving(true)
    setErr('')
    try {
      await api.post(`/api/assets/${assetId}/bom`, {
        part_id: parseInt(partId, 10),
        qty_recommended: parseInt(qty, 10),
        notes,
      })
      onSuccess()
    } catch (e) {
      setErr(e.message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title="Add Item to Bill of Materials (BOM)" onClose={onClose}>
      <form onSubmit={handleSubmit} className="stack">
        <ErrorNote error={err} />

        <div>
          <label>Select Spare Part *</label>
          <select required value={partId} onChange={(e) => setPartId(e.target.value)}>
            <option value="">Choose spare part from catalog...</option>
            {parts.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name} ({p.sku}) — {money(p.unit_cost)}
              </option>
            ))}
          </select>
        </div>

        <div>
          <label>Recommended Quantity per Job *</label>
          <input
            type="number"
            min="1"
            required
            value={qty}
            onChange={(e) => setQty(e.target.value)}
          />
        </div>

        <div>
          <label>Application Notes</label>
          <input
            type="text"
            placeholder="e.g. Recommended replacement on every 500h service interval"
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
          />
        </div>

        <div className="row" style={{ justifyContent: 'flex-end', marginTop: '1rem' }}>
          <button type="button" onClick={onClose}>Cancel</button>
          <button type="submit" className="primary" disabled={saving}>
            {saving ? 'Adding…' : 'Add to BOM'}
          </button>
        </div>
      </form>
    </Modal>
  )
}
