import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../auth.jsx'
import {
  Empty,
  ErrorNote,
  Loading,
  Modal,
  fmtDate,
  money,
  useLoad,
  useToast,
} from '../ui.jsx'

const STATUS_STYLE = {
  active: { label: 'Active', bg: '#ecfdf5', color: '#047857', border: '#a7f3d0' },
  warning: { label: 'Expiring Soon', bg: '#fffbeb', color: '#b45309', border: '#fde68a' },
  expired: { label: 'Expired', bg: '#fef2f2', color: '#b91c1c', border: '#fecaca' },
}

export default function Contracts() {
  const { user, can } = useAuth()
  const toast = useToast()
  const canContractView = can('contract.view') || ['admin', 'super_admin'].includes(user?.role)
  const canCostingView = can('report.view') || can('kpi.view') || ['admin', 'super_admin'].includes(user?.role)
  const canManageContract = can('contract.manage') || ['admin', 'super_admin', 'maintenance_manager'].includes(user?.role)
  const canManageVendor = ['admin', 'super_admin', 'maintenance_manager', 'purchase_manager', 'store_manager'].includes(user?.role)
  const canManageBudget = ['admin', 'super_admin', 'plant_head', 'maintenance_manager'].includes(user?.role)

  const { data: contracts, loading, error, reload } = useLoad(
    () => (canContractView ? api.getAll('/api/contracts') : Promise.resolve([])),
    []
  )
  const { data: vendors, reload: reloadVendors } = useLoad(() => api.getAll('/api/vendors'), [])
  const { data: costing, reload: reloadCosting } = useLoad(
    () => (canCostingView ? api.get('/api/costing/summary') : Promise.resolve(null)),
    []
  )
  const { data: assets } = useLoad(() => api.getAll('/api/assets'), [])

  const [tab, setTab] = useState('amc') // amc | warranty | vendors | costing
  const [filterType, setFilterType] = useState('')
  const [searchTerm, setSearchTerm] = useState('')

  const [showContractModal, setShowContractModal] = useState(false)
  const [showVendorModal, setShowVendorModal] = useState(false)
  const [showBudgetModal, setShowBudgetModal] = useState(false)
  const [checkingExpiry, setCheckingExpiry] = useState(false)

  const reloadAll = () => {
    reload()
    reloadVendors()
    reloadCosting()
  }

  const handleCheckExpiry = async () => {
    setCheckingExpiry(true)
    try {
      const res = await api.post('/api/contracts/check-expiry', {})
      toast(
        `Checked ${res.checked} contracts: ${res.expiring_or_expired} expiring/expired alerts sent.`,
        res.expiring_or_expired > 0 ? 'ok' : undefined
      )
      reloadAll()
    } catch (e) {
      toast(e.message || 'Failed to check contract expiries', 'bad')
    } finally {
      setCheckingExpiry(false)
    }
  }

  const allContracts = contracts || []
  const allVendors = vendors || []
  const costSum = costing?.summary || {}
  const warrantyContracts = allContracts.filter((c) => c.contract_type === 'warranty')
  const amcList = allContracts.filter((c) => {
    const q = searchTerm.trim().toLowerCase()
    const matchType = !filterType || c.contract_type === filterType
    const matchQ =
      !q ||
      c.vendor_name?.toLowerCase().includes(q) ||
      c.contract_number?.toLowerCase().includes(q) ||
      c.asset?.name?.toLowerCase().includes(q)
    return matchType && matchQ
  })
  const expiringCount = allContracts.filter((c) => c.days_left <= 30).length

  return (
    <div className="stack" style={{ maxWidth: '100%' }}>
      {/* Header */}
      <div className="row" style={{ justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '12px' }}>
        <div>
          <h1 style={{ margin: 0, fontSize: '1.5rem', fontWeight: 700 }}>
            Vendors, AMC, Warranty &amp; Maintenance Costing
          </h1>
          <p className="muted" style={{ margin: '4px 0 0 0', fontSize: '12.5px' }}>
            Vendor directory, Annual Maintenance Contracts, OEM warranties, equipment expenditure &amp; cost-centre budgets (SCR-048 to SCR-052).
          </p>
        </div>

        <div className="row" style={{ gap: '8px', flexWrap: 'wrap' }}>
          {canManageBudget && (
            <button type="button" className="bt" disabled={checkingExpiry} onClick={handleCheckExpiry}>
              {checkingExpiry ? 'Checking…' : '🔔 Check Expiring'}
            </button>
          )}
          {canManageVendor && (
            <button type="button" className="bt" onClick={() => setShowVendorModal(true)}>
              + Add Vendor
            </button>
          )}
          {canManageBudget && (
            <button type="button" className="bt" onClick={() => setShowBudgetModal(true)}>
              + Set Budget
            </button>
          )}
          {canManageContract && (
            <button type="button" className="bt p" style={{ fontWeight: 600 }} onClick={() => setShowContractModal(true)}>
              + Register AMC / Warranty
            </button>
          )}
        </div>
      </div>

      {/* KPI Strip */}
      <div className="kpi-grid">
        <div className="kp" style={{ borderTopColor: '#2563eb' }}>
          <span>Active Vendors</span>
          <b>{allVendors.filter((v) => v.active).length}</b>
          <div className="small muted">{allVendors.length} registered partners</div>
        </div>
        <div className="kp" style={{ borderTopColor: expiringCount > 0 ? '#d97706' : '#059669' }}>
          <span>Contracts / Expiring ≤30d</span>
          <b>
            {allContracts.length}{' '}
            <span style={{ fontSize: '13px', color: expiringCount > 0 ? '#b91c1c' : '#047857' }}>
              ({expiringCount} expiring)
            </span>
          </b>
          <div className="small muted">AMC, SLA &amp; OEM warranties</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#7c3aed' }}>
          <span>Total Maintenance Cost</span>
          <b>{money(costSum.total_maintenance_cost || 0)}</b>
          <div className="small muted">Parts + Labour + Vendor + AMC</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#0e7490' }}>
          <span>Budget Utilization</span>
          <b>{costSum.budget_utilization_pct ?? 0}%</b>
          <div className="small muted">
            {money(costSum.total_budget_spent || 0)} of {money(costSum.total_budget_annual || 0)}
          </div>
        </div>
      </div>

      {/* Mode Tabs */}
      <div className="chips" role="tablist" aria-label="Vendor and Costing views" style={{ marginBottom: '2px' }}>
        <button type="button" className="chip" aria-pressed={tab === 'amc'} onClick={() => setTab('amc')}>
          📄 AMC &amp; Contracts (SCR-049)
        </button>
        <button type="button" className="chip" aria-pressed={tab === 'warranty'} onClick={() => setTab('warranty')}>
          🛡️ Warranty Tracker (SCR-050)
        </button>
        <button type="button" className="chip" aria-pressed={tab === 'vendors'} onClick={() => setTab('vendors')}>
          🏢 Vendor Register (SCR-048)
        </button>
        <button type="button" className="chip" aria-pressed={tab === 'costing'} onClick={() => setTab('costing')}>
          💰 Costing &amp; Budgets (SCR-051/052)
        </button>
      </div>

      <ErrorNote error={error} />

      {/* TAB 1: AMC & CONTRACTS (SCR-049) */}
      {tab === 'amc' && (
        <>
          <div className="tb" style={{ justifyContent: 'space-between', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
            <select value={filterType} onChange={(e) => setFilterType(e.target.value)} style={{ width: 'auto', minWidth: '190px' }}>
              <option value="">All Contract Types</option>
              <option value="annual_amc">Annual AMC</option>
              <option value="warranty">OEM Warranty</option>
              <option value="service_sla">Service SLA</option>
              <option value="preventive_sla">Preventive SLA</option>
            </select>
            <input
              type="search"
              placeholder="Search contract #, vendor, machine..."
              value={searchTerm}
              onChange={(e) => setSearchTerm(e.target.value)}
              style={{ minWidth: '240px', maxWidth: '320px' }}
            />
          </div>

          {loading && !contracts && <Loading />}
          {contracts && amcList.length === 0 && (
            <Empty title="No contracts match filters">Click + Register AMC / Warranty to add an agreement.</Empty>
          )}
          {contracts && amcList.length > 0 && (
            <div className="card table-wrap" style={{ padding: 0 }}>
              <table>
                <thead>
                  <tr>
                    <th>Contract #</th>
                    <th>Equipment</th>
                    <th>Vendor &amp; Type</th>
                    <th>Validity &amp; Expiry</th>
                    <th>SLA / Frequency</th>
                    <th className="n">Value</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {amcList.map((c) => {
                    const st = STATUS_STYLE[c.status] || STATUS_STYLE.active
                    return (
                      <tr key={c.id}>
                        <td style={{ fontFamily: 'monospace', fontWeight: 700 }}>{c.contract_number}</td>
                        <td>
                          <Link to={`/assets/${c.asset?.id}`} style={{ fontWeight: 700 }}>
                            {c.asset?.name}
                          </Link>
                          <div className="small muted">{c.asset?.code}</div>
                        </td>
                        <td>
                          <strong>{c.vendor_name}</strong>
                          <div className="small muted" style={{ textTransform: 'uppercase', fontSize: '10.5px' }}>
                            {c.contract_type.replace('_', ' ')}
                          </div>
                        </td>
                        <td style={{ fontSize: '12px' }}>
                          {fmtDate(c.start_date)} → {fmtDate(c.end_date)}
                          <div className="small" style={{ color: c.days_left <= 30 ? '#b91c1c' : 'var(--mu)', fontWeight: c.days_left <= 30 ? 700 : 400 }}>
                            {c.days_left < 0 ? `${Math.abs(c.days_left)}d expired` : `${c.days_left}d remaining`}
                          </div>
                        </td>
                        <td style={{ fontSize: '12px', textTransform: 'capitalize' }}>
                          {c.sla_response_hours}h SLA &bull; {c.visit_frequency}
                        </td>
                        <td className="n" style={{ fontWeight: 700 }}>{money(c.cost)}</td>
                        <td>
                          <span className="b" style={{ background: st.bg, color: st.color, border: `1px solid ${st.border}`, fontSize: '11px' }}>
                            {st.label}
                          </span>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}

      {/* TAB 2: WARRANTY TRACKER (SCR-050 / URS-014) */}
      {tab === 'warranty' && (
        <div className="stack" style={{ gap: '14px' }}>
          <div className="card table-wrap" style={{ padding: 0 }}>
            <div style={{ padding: '12px 14px', borderBottom: '1px solid var(--bd)', fontWeight: 700, fontSize: '13.5px' }}>
              Active &amp; Historical OEM Warranties ({warrantyContracts.length})
            </div>
            {warrantyContracts.length === 0 ? (
              <div style={{ padding: '18px' }} className="muted">No OEM warranty agreements registered yet.</div>
            ) : (
              <table>
                <thead>
                  <tr>
                    <th>Warranty #</th>
                    <th>Equipment</th>
                    <th>OEM / Vendor</th>
                    <th>Coverage Period</th>
                    <th>Days Left</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {warrantyContracts.map((w) => {
                    const st = STATUS_STYLE[w.status] || STATUS_STYLE.active
                    return (
                      <tr key={w.id}>
                        <td style={{ fontFamily: 'monospace', fontWeight: 700 }}>{w.contract_number}</td>
                        <td><Link to={`/assets/${w.asset?.id}`} style={{ fontWeight: 600 }}>{w.asset?.name}</Link></td>
                        <td>{w.vendor_name}</td>
                        <td style={{ fontSize: '12px' }}>{fmtDate(w.start_date)} → {fmtDate(w.end_date)}</td>
                        <td style={{ fontWeight: 700, color: w.days_left < 0 ? '#b91c1c' : '#047857' }}>
                          {w.days_left < 0 ? 'Expired' : `${w.days_left} days`}
                        </td>
                        <td>
                          <span className="b" style={{ background: st.bg, color: st.color, border: `1px solid ${st.border}` }}>
                            {st.label}
                          </span>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            )}
          </div>

          <div className="card table-wrap" style={{ padding: 0 }}>
            <div style={{ padding: '12px 14px', borderBottom: '1px solid var(--bd)', fontWeight: 700, fontSize: '13.5px' }}>
              Equipment OEM Warranty Flag Status (URS-014)
            </div>
            <table>
              <thead>
                <tr>
                  <th>Code</th>
                  <th>Equipment</th>
                  <th>Manufacturer</th>
                  <th>Warranty Status</th>
                </tr>
              </thead>
              <tbody>
                {(assets || []).map((a) => (
                  <tr key={a.id}>
                    <td style={{ fontFamily: 'monospace', fontWeight: 700 }}>{a.code}</td>
                    <td><Link to={`/assets/${a.id}`} style={{ fontWeight: 600 }}>{a.name}</Link></td>
                    <td>{a.manufacturer || '—'}</td>
                    <td>
                      <span className="b" style={{ background: a.under_warranty ? 'var(--tint-green-bg)' : 'var(--surface-soft)', color: a.under_warranty ? 'var(--tint-green-text)' : 'var(--mu)' }}>
                        {a.under_warranty ? '✓ Under OEM Warranty' : 'Out of Warranty'}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* TAB 3: VENDOR REGISTER (SCR-048) */}
      {tab === 'vendors' && (
        <div className="card table-wrap" style={{ padding: 0 }}>
          <table>
            <thead>
              <tr>
                <th>Code</th>
                <th>Vendor Name &amp; Category</th>
                <th>Contact Person</th>
                <th>Phone / Email</th>
                <th className="n">SLA Rating</th>
                <th className="n">Contracts</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {allVendors.map((v) => (
                <tr key={v.id}>
                  <td style={{ fontFamily: 'monospace', fontWeight: 700 }}>{v.code}</td>
                  <td>
                    <strong>{v.name}</strong>
                    <div className="small muted">{v.service_category}</div>
                  </td>
                  <td>{v.contact_person || '—'}</td>
                  <td style={{ fontSize: '12px' }}>
                    <div>{v.phone || '—'}</div>
                    <div className="muted">{v.email}</div>
                  </td>
                  <td className="n"><strong>⭐ {v.sla_rating}</strong></td>
                  <td className="n">{v.contract_count}</td>
                  <td>
                    <span className="b" style={{ background: v.active ? 'var(--tint-green-bg)' : 'var(--surface-soft)', color: v.active ? 'var(--tint-green-text)' : 'var(--mu)' }}>
                      {v.active ? 'Active' : 'Inactive'}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* TAB 4: MAINTENANCE COSTING & BUDGET CONTROL (SCR-051 / SCR-052) */}
      {tab === 'costing' && (
        <div className="stack" style={{ gap: '14px' }}>
          {/* Breakdown Summary Bar */}
          <div className="kpi-grid">
            <div className="kp" style={{ borderTopColor: '#2563eb' }}>
              <span>Spare Parts Spend</span>
              <b>{money(costSum.total_parts_cost || 0)}</b>
              <div className="small muted">Consumed on Work Orders</div>
            </div>
            <div className="kp" style={{ borderTopColor: '#059669' }}>
              <span>Internal Labour Cost</span>
              <b>{money(costSum.total_labour_cost || 0)}</b>
              <div className="small muted">Technician logged hours × rate</div>
            </div>
            <div className="kp" style={{ borderTopColor: '#d97706' }}>
              <span>Vendor / Contractor Invoices</span>
              <b>{money(costSum.total_vendor_cost || 0)}</b>
              <div className="small muted">External repair invoices</div>
            </div>
            <div className="kp" style={{ borderTopColor: '#7c3aed' }}>
              <span>AMC &amp; Contract Value</span>
              <b>{money(costSum.total_amc_spend || 0)}</b>
              <div className="small muted">Annual service agreements</div>
            </div>
          </div>

          {/* Cost Centres Budget Table (SCR-052) */}
          <div className="card table-wrap" style={{ padding: 0 }}>
            <div style={{ padding: '12px 14px', borderBottom: '1px solid var(--bd)', fontWeight: 700, fontSize: '13.5px' }}>
              Cost Centre Maintenance Budgets (SCR-052)
            </div>
            <table>
              <thead>
                <tr>
                  <th>Cost Centre</th>
                  <th className="n">Annual Budget</th>
                  <th className="n">Spent YTD</th>
                  <th className="n">Remaining</th>
                  <th>Utilization</th>
                </tr>
              </thead>
              <tbody>
                {(costing?.cost_centres || []).map((cc) => (
                  <tr key={cc.id}>
                    <td>
                      <strong style={{ fontFamily: 'monospace' }}>{cc.code}</strong> — {cc.name}
                    </td>
                    <td className="n">{money(cc.budget_annual)}</td>
                    <td className="n" style={{ fontWeight: 700 }}>{money(cc.budget_spent)}</td>
                    <td className="n" style={{ color: cc.over_budget ? 'var(--tint-red-text)' : 'var(--tint-green-text)', fontWeight: 600 }}>
                      {money(cc.variance)}
                    </td>
                    <td style={{ minWidth: '140px' }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                        <div style={{ flex: 1, height: '8px', background: 'var(--track-bg)', borderRadius: '999px', overflow: 'hidden' }}>
                          <div style={{ width: `${Math.min(100, cc.utilization_pct)}%`, height: '100%', background: cc.over_budget ? '#dc2626' : '#0f2942' }} />
                        </div>
                        <span style={{ fontSize: '11.5px', fontWeight: 700 }}>{cc.utilization_pct}%</span>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Per-Equipment Cost Breakdown (SCR-051) */}
          <div className="card table-wrap" style={{ padding: 0 }}>
            <div style={{ padding: '12px 14px', borderBottom: '1px solid var(--bd)', fontWeight: 700, fontSize: '13.5px' }}>
              Equipment-Wise Total Maintenance Cost (SCR-051)
            </div>
            <table>
              <thead>
                <tr>
                  <th>Equipment</th>
                  <th className="n">WOs</th>
                  <th className="n">Parts</th>
                  <th className="n">Labour</th>
                  <th className="n">Vendor</th>
                  <th className="n">AMC</th>
                  <th className="n">Total Spend</th>
                </tr>
              </thead>
              <tbody>
                {(costing?.by_asset || []).map((row) => (
                  <tr key={row.asset_id}>
                    <td>
                      <Link to={`/assets/${row.asset_id}`} style={{ fontWeight: 700 }}>{row.asset_name}</Link>
                      <div className="small muted">{row.asset_code}</div>
                    </td>
                    <td className="n">{row.wo_count}</td>
                    <td className="n">{money(row.parts_cost)}</td>
                    <td className="n">{money(row.labour_cost)}</td>
                    <td className="n">{money(row.vendor_cost)}</td>
                    <td className="n">{money(row.amc_cost)}</td>
                    <td className="n" style={{ fontWeight: 800 }}>{money(row.total_cost)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {showContractModal && (
        <ContractModal
          assets={assets || []}
          vendors={allVendors}
          onClose={() => setShowContractModal(false)}
          onSaved={() => {
            setShowContractModal(false)
            reloadAll()
            toast('Contract / AMC registered.', 'ok')
          }}
        />
      )}

      {showVendorModal && (
        <VendorModal
          onClose={() => setShowVendorModal(false)}
          onSaved={() => {
            setShowVendorModal(false)
            reloadAll()
            toast('Vendor saved.', 'ok')
          }}
        />
      )}

      {showBudgetModal && (
        <BudgetModal
          onClose={() => setShowBudgetModal(false)}
          onSaved={() => {
            setShowBudgetModal(false)
            reloadAll()
            toast('Budget cost centre saved.', 'ok')
          }}
        />
      )}
    </div>
  )
}

function ContractModal({ assets, vendors, onClose, onSaved }) {
  const [f, setF] = useState({
    asset_id: assets[0]?.id ? String(assets[0].id) : '',
    vendor_id: vendors[0]?.id ? String(vendors[0].id) : '',
    vendor_name: vendors[0]?.name || '',
    contract_type: 'annual_amc',
    start_date: new Date().toISOString().slice(0, 10),
    end_date: new Date(Date.now() + 365 * 86400000).toISOString().slice(0, 10),
    sla_response_hours: '4',
    visit_frequency: 'quarterly',
    cost: '25000',
    terms: '',
  })
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  const submit = async (e) => {
    e.preventDefault()
    setSaving(true)
    setErr('')
    try {
      await api.post('/api/contracts', {
        ...f,
        asset_id: Number(f.asset_id),
        vendor_id: f.vendor_id ? Number(f.vendor_id) : null,
        sla_response_hours: Number(f.sla_response_hours),
        cost: Number(f.cost),
      })
      onSaved()
    } catch (ex) {
      setErr(ex.message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title="Register AMC / Warranty Contract (SCR-049)" onClose={onClose}>
      <form onSubmit={submit} className="modal-form-compact">
        <ErrorNote error={err} />
        <div className="grid2">
          <div className="field">
            <label>Equipment *</label>
            <select required value={f.asset_id} onChange={(e) => setF({ ...f, asset_id: e.target.value })}>
              {assets.map((a) => <option key={a.id} value={a.id}>{a.code} — {a.name}</option>)}
            </select>
          </div>
          <div className="field">
            <label>Contract Type *</label>
            <select value={f.contract_type} onChange={(e) => setF({ ...f, contract_type: e.target.value })}>
              <option value="annual_amc">Annual AMC</option>
              <option value="warranty">OEM Warranty</option>
              <option value="service_sla">Service SLA</option>
              <option value="preventive_sla">Preventive SLA</option>
            </select>
          </div>
          <div className="field">
            <label>Vendor</label>
            <select
              value={f.vendor_id}
              onChange={(e) => {
                const v = vendors.find((x) => String(x.id) === e.target.value)
                setF({ ...f, vendor_id: e.target.value, vendor_name: v ? v.name : f.vendor_name })
              }}
            >
              <option value="">Custom Vendor Name</option>
              {vendors.map((v) => <option key={v.id} value={v.id}>{v.code} — {v.name}</option>)}
            </select>
          </div>
          <div className="field">
            <label>Vendor Name *</label>
            <input required value={f.vendor_name} onChange={(e) => setF({ ...f, vendor_name: e.target.value })} />
          </div>
          <div className="field"><label>Start Date *</label><input required type="date" value={f.start_date} onChange={(e) => setF({ ...f, start_date: e.target.value })} /></div>
          <div className="field"><label>End Date *</label><input required type="date" value={f.end_date} onChange={(e) => setF({ ...f, end_date: e.target.value })} /></div>
          <div className="field"><label>SLA Response (Hours)</label><input type="number" step="0.5" value={f.sla_response_hours} onChange={(e) => setF({ ...f, sla_response_hours: e.target.value })} /></div>
          <div className="field"><label>Contract Value (₹)</label><input type="number" min="0" value={f.cost} onChange={(e) => setF({ ...f, cost: e.target.value })} /></div>
        </div>
        <div className="field"><label>Terms / Scope</label><input value={f.terms} onChange={(e) => setF({ ...f, terms: e.target.value })} placeholder="e.g. Quarterly preventive visits + 4h breakdown SLA" /></div>
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button type="button" className="bt" onClick={onClose}>Cancel</button>
          <button type="submit" className="bt p" disabled={saving}>{saving ? 'Saving…' : 'Save Contract'}</button>
        </div>
      </form>
    </Modal>
  )
}

function VendorModal({ onClose, onSaved }) {
  const [f, setF] = useState({ code: '', name: '', service_category: 'AMC Service', contact_person: '', phone: '', email: '', sla_rating: '4.5' })
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')
  const submit = async (e) => {
    e.preventDefault()
    setSaving(true)
    setErr('')
    try {
      await api.post('/api/vendors', { ...f, sla_rating: Number(f.sla_rating) })
      onSaved()
    } catch (ex) {
      setErr(ex.message)
    } finally {
      setSaving(false)
    }
  }
  return (
    <Modal title="Register Vendor (SCR-048)" onClose={onClose}>
      <form onSubmit={submit} className="modal-form-compact">
        <ErrorNote error={err} />
        <div className="grid2">
          <div className="field"><label>Vendor Code *</label><input required placeholder="e.g. VND-005" value={f.code} onChange={(e) => setF({ ...f, code: e.target.value })} /></div>
          <div className="field"><label>Vendor Name *</label><input required placeholder="e.g. Bosch Rexroth India" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></div>
          <div className="field"><label>Service Category</label><input value={f.service_category} onChange={(e) => setF({ ...f, service_category: e.target.value })} /></div>
          <div className="field"><label>Contact Person</label><input value={f.contact_person} onChange={(e) => setF({ ...f, contact_person: e.target.value })} /></div>
          <div className="field"><label>Phone</label><input value={f.phone} onChange={(e) => setF({ ...f, phone: e.target.value })} /></div>
          <div className="field"><label>Email</label><input type="email" value={f.email} onChange={(e) => setF({ ...f, email: e.target.value })} /></div>
        </div>
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button type="button" className="bt" onClick={onClose}>Cancel</button>
          <button type="submit" className="bt p" disabled={saving}>{saving ? 'Saving…' : 'Save Vendor'}</button>
        </div>
      </form>
    </Modal>
  )
}

function BudgetModal({ onClose, onSaved }) {
  const [f, setF] = useState({ code: '', name: '', budget_annual: '250000' })
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')
  const submit = async (e) => {
    e.preventDefault()
    setSaving(true)
    setErr('')
    try {
      await api.post('/api/cost-centres', { ...f, budget_annual: Number(f.budget_annual) })
      onSaved()
    } catch (ex) {
      setErr(ex.message)
    } finally {
      setSaving(false)
    }
  }
  return (
    <Modal title="Create Maintenance Budget Cost Centre (SCR-052)" onClose={onClose}>
      <form onSubmit={submit} className="modal-form-compact">
        <ErrorNote error={err} />
        <div className="grid2">
          <div className="field"><label>Cost Centre Code *</label><input required placeholder="e.g. CC-PRESS" value={f.code} onChange={(e) => setF({ ...f, code: e.target.value })} /></div>
          <div className="field"><label>Department / Line *</label><input required placeholder="e.g. Press Shop Maintenance" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></div>
        </div>
        <div className="field"><label>Annual Maintenance Budget (₹) *</label><input required type="number" min="0" value={f.budget_annual} onChange={(e) => setF({ ...f, budget_annual: e.target.value })} /></div>
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button type="button" className="bt" onClick={onClose}>Cancel</button>
          <button type="submit" className="bt p" disabled={saving}>{saving ? 'Saving…' : 'Save Budget'}</button>
        </div>
      </form>
    </Modal>
  )
}
