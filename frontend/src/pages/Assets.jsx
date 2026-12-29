import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../auth.jsx'
import { Empty, ErrorNote, Loading, Modal, PaginationBar, Pill, fmtDate, money, primarySiteLocations, siteLabelForLocation, useLoad, useToast } from '../ui.jsx'

const PAGE_SIZE = 100

function computeNextAstCode(assets) {
  let maxNum = 0
  for (const a of assets || []) {
    const m = String(a?.code || '').trim().toUpperCase().match(/^AST-(\d+)$/)
    if (m) maxNum = Math.max(maxNum, parseInt(m[1], 10))
  }
  return `AST-${String(maxNum + 1).padStart(4, '0')}`
}

function AddAsset({ locations, assets, onClose, onSaved }) {
  const siteLocations = primarySiteLocations(locations)
  const toast = useToast()
  const [nextCode, setNextCode] = useState(() => computeNextAstCode(assets))
  const [f, setF] = useState({
    name: '',
    utility_type: '',
    custom_utility_type: '',
    calibration_required: 'yes',
    purchase_date: '',
    purchased_from: '',
    purchase_cost: '',
    is_movable: false,
    under_warranty: false,
    location_id: siteLocations[0]?.id || '',
    oee_performance_pct: '',
    oee_quality_pct: '',
  })
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const set = (k, v) => setF((x) => ({ ...x, [k]: v }))

  useEffect(() => {
    let active = true
    api.get('/api/assets/next-code')
      .then((res) => {
        if (active && res?.code) {
          setNextCode(res.code)
        }
      })
      .catch(() => {})
    return () => { active = false }
  }, [])

  const save = async (e) => {
    e.preventDefault()
    setError('')
    const resolvedUtility =
      f.utility_type === 'other' ? f.custom_utility_type.trim() : f.utility_type
    if (f.utility_type === 'other' && !resolvedUtility) {
      setError('Please enter the custom utility type.')
      return
    }
    setSaving(true)
    try {
      const a = await api.post('/api/assets', {
        name: f.name.trim(),
        location_id: Number(f.location_id),
        utility_type: resolvedUtility || null,
        requires_calibration: f.calibration_required === 'yes',
        purchase_date: f.purchase_date || null,
        purchased_from: f.purchased_from.trim(),
        purchase_cost: Number(f.purchase_cost) || 0,
        is_movable: f.is_movable,
        under_warranty: f.under_warranty,
        oee_performance_pct: f.oee_performance_pct !== '' ? Number(f.oee_performance_pct) : null,
        oee_quality_pct: f.oee_quality_pct !== '' ? Number(f.oee_quality_pct) : null,
      })
      toast(`Saved ${a.name} as ${a.code}`)
      onSaved(a)
    } catch (err) {
      setError(err.message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title="Register Industrial Asset" onClose={onClose} maxWidth="640px">
      <form onSubmit={save} className="stack">
        <ErrorNote error={error} />

        <div className="row" style={{ alignItems: 'flex-end' }}>
          <div style={{ flex: '0 0 180px', minWidth: 0 }}>
            <label htmlFor="acode">Asset Code (Auto)</label>
            <input
              id="acode"
              type="text"
              readOnly
              value={nextCode}
              style={{
                fontFamily: 'monospace',
                fontWeight: 700,
                background: 'var(--bg)',
                color: 'var(--navy)',
                cursor: 'default',
              }}
            />
          </div>
          <div style={{ flex: '1 1 280px', minWidth: 0 }}>
            <label htmlFor="an">Asset Name *</label>
            <input
              id="an"
              value={f.name}
              onChange={(e) => set('name', e.target.value)}
              placeholder="e.g. Rotary Screw Air Compressor 75kW"
              required
              autoFocus
            />
          </div>
        </div>

        <div className="row" style={{ alignItems: 'flex-end' }}>
          <div style={{ flex: '1 1 180px', minWidth: 0 }}>
            <label htmlFor="al">Location *</label>
            <select id="al" value={f.location_id} onChange={(e) => set('location_id', e.target.value)}>
              {siteLocations.map((l) => (
                <option key={l.id} value={l.id}>
                  {l.displayName}
                </option>
              ))}
            </select>
          </div>
          <div style={{ flex: '1 1 210px', minWidth: 0 }}>
            <label htmlFor="aut">Utility Classification (Optional)</label>
            <select
              id="aut"
              value={f.utility_type}
              onChange={(e) => set('utility_type', e.target.value)}
            >
              <option value="">None (Production Equipment)</option>
              <option value="compressor">Compressor</option>
              <option value="boiler">Boiler</option>
              <option value="chiller">Chiller</option>
              <option value="generator">Generator</option>
              <option value="other">Other (Specify)</option>
            </select>
          </div>
          <div style={{ flex: '0 0 165px', minWidth: 0 }}>
            <label htmlFor="acal">Calibration *</label>
            <select
              id="acal"
              required
              value={f.calibration_required}
              onChange={(e) => set('calibration_required', e.target.value)}
            >
              <option value="yes">Yes</option>
              <option value="no">No</option>
            </select>
          </div>
        </div>

        {f.utility_type === 'other' && (
          <div>
            <label htmlFor="acut">Specify Utility / Equipment Type *</label>
            <input
              id="acut"
              type="text"
              maxLength={60}
              required
              value={f.custom_utility_type}
              onChange={(e) => set('custom_utility_type', e.target.value)}
              placeholder="e.g. Cooling Tower, Nitrogen Plant, Vacuum Pump"
            />
          </div>
        )}

        <div className="row" style={{ alignItems: 'flex-end' }}>
          <div style={{ flex: '1 1 170px', minWidth: 0 }}>
            <label htmlFor="apd">Purchase Date</label>
            <input
              id="apd"
              type="date"
              value={f.purchase_date}
              onChange={(e) => set('purchase_date', e.target.value)}
            />
          </div>
          <div style={{ flex: '1.3 1 200px', minWidth: 0 }}>
            <label htmlFor="apf">Vendor Name</label>
            <input
              id="apf"
              type="text"
              value={f.purchased_from}
              onChange={(e) => set('purchased_from', e.target.value)}
              placeholder="e.g. Atlas Copco India / Siemens"
            />
          </div>
          <div style={{ flex: '1 1 150px', minWidth: 0 }}>
            <label htmlFor="apc">Total Cost (₹)</label>
            <input
              id="apc"
              type="number"
              min="0"
              step="any"
              value={f.purchase_cost}
              onChange={(e) => set('purchase_cost', e.target.value)}
              placeholder="e.g. 1250000"
            />
          </div>
          <div style={{ flex: '0 1 130px', minWidth: 0 }}>
            <label htmlFor="aoperf">OEE Perf %</label>
            <input
              id="aoperf"
              type="number"
              min="0"
              max="100"
              step="0.1"
              value={f.oee_performance_pct}
              onChange={(e) => set('oee_performance_pct', e.target.value)}
              placeholder="94.0"
            />
          </div>
          <div style={{ flex: '0 1 130px', minWidth: 0 }}>
            <label htmlFor="aoqual">OEE Qual %</label>
            <input
              id="aoqual"
              type="number"
              min="0"
              max="100"
              step="0.1"
              value={f.oee_quality_pct}
              onChange={(e) => set('oee_quality_pct', e.target.value)}
              placeholder="98.5"
            />
          </div>
        </div>

        <div
          className="row"
          style={{
            gap: '12px 24px',
            flexWrap: 'wrap',
            padding: '10px 12px',
            background: 'var(--bg)',
            border: '1px solid var(--bd)',
            borderRadius: '8px',
            marginTop: '4px',
          }}
        >
          <label style={{ display: 'flex', alignItems: 'center', gap: '8px', cursor: 'pointer', margin: 0, color: 'var(--tx)' }}>
            <input
              type="checkbox"
              style={{ width: 'auto', minHeight: 0, margin: 0 }}
              checked={f.is_movable}
              onChange={(e) => set('is_movable', e.target.checked)}
            />
            <strong>Movable Equipment (Inter-Plant Transfer)</strong>
          </label>
          <label style={{ display: 'flex', alignItems: 'center', gap: '8px', cursor: 'pointer', margin: 0, color: 'var(--tx)' }}>
            <input
              type="checkbox"
              style={{ width: 'auto', minHeight: 0, margin: 0 }}
              checked={f.under_warranty}
              onChange={(e) => set('under_warranty', e.target.checked)}
            />
            <strong>Under OEM Warranty</strong>
          </label>
        </div>

        <div className="row" style={{ justifyContent: 'flex-end', marginTop: '6px' }}>
          <button type="button" onClick={onClose} disabled={saving}>Cancel</button>
          <button type="submit" className="primary" disabled={saving}>
            {saving ? 'Saving…' : 'Save'}
          </button>
        </div>
      </form>
    </Modal>
  )
}

export default function Assets() {
  const { can } = useAuth()
  const canViewDetails = can('asset.details')
  const canViewAssets = can('asset.view') || canViewDetails
  const [q, setQ] = useState('')
  const [utilityType, setUtilityType] = useState('')
  const [page, setPage] = useState(0)
  const [adding, setAdding] = useState(false)
  const navigate = useNavigate()
  const { data: pageData, error, loading, reload } = useLoad(
    () =>
      canViewAssets
        ? api.getPage(`/api/assets?q=${encodeURIComponent(q)}&utility_type=${encodeURIComponent(canViewDetails ? utilityType : '')}`, { limit: PAGE_SIZE, offset: page * PAGE_SIZE })
        : Promise.resolve({ items: [], total: 0 }),
    [q, utilityType, page, canViewAssets, canViewDetails]
  )
  const data = pageData?.items
  const totalAssets = pageData?.total ?? (data?.length || 0)
  const locs = useLoad(() => api.get('/api/locations?assigned_only=true'), [])
  const allLocs = useLoad(() => api.get('/api/locations'), [], 'static:locs')
  if (!canViewAssets) {
    return (
      <div className="stack">
        <div className="page-head">
          <div><h1>Assets</h1><p className="lead">Every machine and vehicle you maintain.</p></div>
        </div>
        <div className="note warn">You do not have permission to view assets.</div>
      </div>
    )
  }
  return (
    <div>
      <div className="page-head">
        <div><h1>Assets</h1><p className="lead">Every machine and vehicle you maintain.</p></div>
        {can('asset.create') && <button className="bt p right" onClick={() => setAdding(true)} disabled={!locs.data}>+ Add asset</button>}
      </div>

      <div
        className="card"
        style={{
          display: 'flex',
          flexDirection: 'row',
          alignItems: 'flex-end',
          gap: '16px',
          padding: '14px 18px',
          marginBottom: '16px',
          flexWrap: 'wrap',
        }}
      >
        <div style={{ flex: '1 1 320px', minWidth: '240px' }}>
          <label
            htmlFor="q"
            style={{
              fontSize: '12px',
              fontWeight: 600,
              color: 'var(--mu)',
              display: 'block',
              marginBottom: '6px',
            }}
          >
            Search by name or code
          </label>
          <input
            id="q"
            type="search"
            value={q}
            onChange={(e) => { setQ(e.target.value); setPage(0) }}
            placeholder={canViewDetails ? 'e.g. press, AST-0003, or supplier name' : 'e.g. press or AST-0003'}
            style={{ width: '100%', height: '38px', boxSizing: 'border-box' }}
          />
        </div>
        {canViewDetails && (
          <div style={{ flex: '0 1 260px', minWidth: '200px' }}>
            <label
              htmlFor="util-filter"
              style={{
                fontSize: '12px',
                fontWeight: 600,
                color: 'var(--mu)',
                display: 'block',
                marginBottom: '6px',
              }}
            >
              Filter by Utility Type
            </label>
            <select
              id="util-filter"
              value={utilityType}
              onChange={(e) => setUtilityType(e.target.value)}
              style={{ width: '100%', height: '38px', boxSizing: 'border-box', cursor: 'pointer' }}
            >
              <option value="">All Utility Types</option>
              <option value="compressor">Compressor</option>
              <option value="boiler">Boiler</option>
              <option value="chiller">Chiller</option>
              <option value="generator">Generator</option>
              <option value="other">Other</option>
            </select>
          </div>
        )}
        {(q || (canViewDetails && utilityType)) && (
          <button
            type="button"
            className="bt"
            onClick={() => { setQ(''); setUtilityType(''); }}
            style={{
              height: '38px',
              marginBottom: 0,
              whiteSpace: 'nowrap',
              padding: '0 14px',
              alignSelf: 'flex-end',
            }}
          >
            Clear filters
          </button>
        )}
      </div>

      <ErrorNote error={error} />
      {loading && !pageData && <Loading />}
      {data && data.length === 0 && <Empty title="No assets match your search">Try a different filter or search term.</Empty>}
      {data && data.length > 0 && (
        <div className="card table-wrap" style={{ padding: 0 }}>
          <table style={{ width: '100%', borderCollapse: 'collapse' }}>
            <thead>
              {canViewDetails ? (
                <tr>
                  <th style={{ padding: '12px 10px 12px 16px' }}>Code</th>
                  <th style={{ padding: '12px 10px' }}>Asset Name</th>
                  <th style={{ padding: '12px 10px', textAlign: 'center' }}>Utility Type</th>
                  <th style={{ padding: '12px 10px' }}>Vendor Name</th>
                  <th style={{ padding: '12px 10px' }}>Purchase Date / Cost</th>
                  <th style={{ padding: '12px 10px', textAlign: 'center' }}>Calibration</th>
                  <th style={{ padding: '12px 10px' }}>Location</th>
                  <th style={{ padding: '12px 16px 12px 10px', textAlign: 'right' }}>Status</th>
                </tr>
              ) : (
                <tr>
                  <th style={{ padding: '12px 10px 12px 16px' }}>Code</th>
                  <th style={{ padding: '12px 10px' }}>Asset Name</th>
                  <th style={{ padding: '12px 16px 12px 10px' }}>Location</th>
                </tr>
              )}
            </thead>
            <tbody>
              {data.map((a) =>
                canViewDetails ? (
                  <tr
                    key={a.id}
                    className="click"
                    tabIndex={0}
                    onClick={() => navigate(`/assets/${a.id}`)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        navigate(`/assets/${a.id}`)
                      }
                    }}
                  >
                    <td className="num" style={{ padding: '13px 10px 13px 16px', whiteSpace: 'nowrap', verticalAlign: 'middle', fontWeight: 600 }}>
                      <Link to={`/assets/${a.id}`}>{a.code}</Link>
                    </td>
                    <td style={{ padding: '13px 10px', whiteSpace: 'normal', verticalAlign: 'middle', minWidth: '160px', maxWidth: '240px', fontWeight: 500, lineHeight: 1.4 }}>
                      {a.name}
                    </td>
                    <td style={{ padding: '13px 10px', whiteSpace: 'nowrap', textAlign: 'center', verticalAlign: 'middle' }}>
                      {a.utility_type ? (
                        <span className="badge grey small" style={{ textTransform: 'capitalize' }}>
                          {a.utility_type}
                        </span>
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </td>
                    <td style={{ padding: '13px 10px', whiteSpace: 'normal', verticalAlign: 'middle', minWidth: '85px', lineHeight: 1.35 }}>
                      {a.purchased_from || a.manufacturer || <span className="muted">—</span>}
                    </td>
                    <td style={{ padding: '13px 10px', whiteSpace: 'nowrap', verticalAlign: 'middle', lineHeight: 1.35 }}>
                      {(() => {
                        const cost = a.purchase_cost > 0 ? a.purchase_cost : a.replacement_value
                        const pDate = a.purchase_date || a.install_date
                        if (!(cost > 0 || pDate)) return <span className="muted">—</span>
                        return (
                          <>
                            <div style={{ fontWeight: 600 }}>{cost > 0 ? money(cost) : <span className="muted">—</span>}</div>
                            {pDate && <div className="small muted" style={{ marginTop: '2px' }}>{fmtDate(pDate)}</div>}
                          </>
                        )
                      })()}
                    </td>
                    <td style={{ padding: '13px 10px', whiteSpace: 'nowrap', textAlign: 'center', verticalAlign: 'middle' }}>
                      <span className={`badge ${a.requires_calibration !== false ? 'green' : 'grey'} small`}>
                        {a.requires_calibration !== false ? 'Yes' : 'No'}
                      </span>
                    </td>
                    <td style={{ padding: '13px 10px', whiteSpace: 'normal', verticalAlign: 'middle', minWidth: '120px', lineHeight: 1.35 }}>
                      <div>{siteLabelForLocation(a.location, allLocs.data || [])}</div>
                      {!a.is_movable && <div className="small muted" style={{ fontSize: '11px' }}>Fixed</div>}
                    </td>
                    <td style={{ padding: '13px 16px 13px 10px', whiteSpace: 'nowrap', textAlign: 'right', verticalAlign: 'middle' }}>
                      <div style={{ display: 'inline-flex', flexDirection: 'column', alignItems: 'flex-end', gap: '4px' }}>
                        {a.open_job_id ? <Pill tone="amber">Open job #{a.open_job_id}</Pill> : <Pill tone="green">No open job</Pill>}
                        {a.under_warranty && <Pill tone="blue">Warranty</Pill>}
                      </div>
                    </td>
                  </tr>
                ) : (
                  <tr key={a.id}>
                    <td className="num" style={{ padding: '13px 10px 13px 16px', whiteSpace: 'nowrap', verticalAlign: 'middle', fontWeight: 600 }}>{a.code}</td>
                    <td style={{ padding: '13px 10px', whiteSpace: 'normal', verticalAlign: 'middle', lineHeight: 1.4 }}>{a.name}</td>
                    <td style={{ padding: '13px 16px 13px 10px', whiteSpace: 'normal', verticalAlign: 'middle', lineHeight: 1.35 }}>
                      {siteLabelForLocation(a.location, allLocs.data || [])}{a.is_movable ? '' : ' (fixed)'}
                    </td>
                  </tr>
                )
              )}
            </tbody>
          </table>
        </div>
      )}
      <PaginationBar page={page} pageSize={PAGE_SIZE} total={totalAssets} onPageChange={setPage} itemLabel="assets" />
      {adding && locs.data && <AddAsset locations={locs.data} assets={data || []} onClose={() => setAdding(false)} onSaved={(a) => { setAdding(false); reload(); if (canViewDetails) navigate(`/assets/${a.id}`) }} />}
    </div>
  )
}
