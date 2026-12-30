import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../auth.jsx'
import { Empty, ErrorNote, Loading, Modal, Pill, fmtDateTime, money, useLoad, useToast } from '../ui.jsx'

const TX_META = {
  stock_in: { label: 'Stock In', bg: 'var(--tint-green-bg)', color: 'var(--tint-green-text)', border: 'var(--tint-green-border)' },
  reserve: { label: 'Reserved', bg: 'var(--tint-amber-bg)', color: 'var(--tint-amber-text)', border: 'var(--tint-amber-border)' },
  unreserve: { label: 'Unreserved', bg: 'var(--surface-soft)', color: 'var(--mu)', border: 'var(--border-subtle)' },
  issue: { label: 'Issued to WO', bg: 'var(--tint-blue-bg)', color: 'var(--tint-blue-text)', border: 'var(--tint-blue-border)' },
  return: { label: 'Returned', bg: 'var(--tint-cyan-bg)', color: 'var(--tint-cyan-text)', border: 'var(--tint-cyan-border)' },
  transfer: { label: 'Transfer', bg: 'var(--tint-violet-bg)', color: 'var(--tint-violet-text)', border: 'var(--tint-violet-border)' },
  adjustment: { label: 'Adjustment', bg: 'var(--tint-red-bg)', color: 'var(--tint-red-text)', border: 'var(--tint-red-border)' },
}

function StockBar({ p }) {
  const top = Math.max(p.max_level, p.stock, 1)
  const fillPct = Math.min(100, Math.round((p.stock / top) * 100))
  const minPct = Math.min(100, Math.round((p.min_level / top) * 100))
  const isNearMin = !p.low && p.min_level > 0 && p.stock <= p.min_level * 1.35
  const barColor = p.low ? '#dc2626' : isNearMin ? '#d97706' : '#059669'

  return (
    <div title={`Stock: ${p.stock} ${p.unit} | Min: ${p.min_level} | Max: ${p.max_level}`} style={{ minWidth: '105px' }}>
      <div
        style={{
          position: 'relative',
          height: '9px',
          width: '100%',
          background: 'var(--track-bg)',
          borderRadius: '999px',
          overflow: 'visible',
        }}
      >
        <div
          style={{
            width: `${fillPct}%`,
            height: '100%',
            background: barColor,
            borderRadius: '999px',
            transition: 'width 0.2s ease',
          }}
        />
        {p.min_level > 0 && (
          <div
            style={{
              position: 'absolute',
              left: `${minPct}%`,
              top: '-2px',
              bottom: '-2px',
              width: '2px',
              background: 'var(--gauge-fill)',
              borderRadius: '1px',
            }}
          />
        )}
      </div>
      <div className="small muted" style={{ fontSize: '10.5px', marginTop: '3px', display: 'flex', justifyContent: 'space-between' }}>
        <span style={{ color: barColor, fontWeight: 600 }}>{p.low ? 'Low' : isNearMin ? 'Near Min' : 'OK'}</span>
        <span>{fillPct}%</span>
      </div>
    </div>
  )
}

export default function Parts() {
  const { can } = useAuth()
  const toast = useToast()
  const manage = can('part.manage')
  const canProcure = can('procurement.manage')

  const { data: parts, error, loading, reload } = useLoad(() => api.getAll('/api/parts'), [])
  const { data: warehouses, reload: reloadWarehouses } = useLoad(() => api.get('/api/warehouses'), [])

  const [tab, setTab] = useState('parts') // parts | stock | transactions | warehouses
  const [searchTerm, setSearchTerm] = useState('')
  const [catFilter, setCatFilter] = useState('')

  // Tab 2: Warehouse stock balances
  const [whFilter, setWhFilter] = useState('')
  const [lowOnly, setLowOnly] = useState(false)
  const [whStocks, setWhStocks] = useState(null)
  const [stockLoading, setStockLoading] = useState(false)

  // Tab 3: Transactions ledger
  const [txTypeFilter, setTxTypeFilter] = useState('all')
  const [txs, setTxs] = useState(null)
  const [txLoading, setTxLoading] = useState(false)

  // Modals
  const [receiving, setReceiving] = useState(null)
  const [receiveQty, setReceiveQty] = useState('')
  const [receiveWhId, setReceiveWhId] = useState('')
  const [receiveNotes, setReceiveNotes] = useState('')

  const [addingPart, setAddingPart] = useState(false)
  const [f, setF] = useState({
    sku: '',
    name: '',
    category: 'Mechanical',
    unit: 'pcs',
    stock: '',
    min_level: '',
    max_level: '',
    vendor: '',
    unit_cost: '',
    location_bin: 'Warehouse A-1',
    warehouse_id: '',
  })

  const [addingWh, setAddingWh] = useState(false)
  const [whForm, setWhForm] = useState({ code: '', name: '', location_area: '', manager_name: '' })

  const [transferModal, setTransferModal] = useState(false)
  const [tf, setTf] = useState({ part_id: '', from_warehouse_id: '', to_warehouse_id: '', qty: '1', bin_code: 'A-1', notes: '' })

  const [err, setErr] = useState('')

  const loadWhStock = async () => {
    setStockLoading(true)
    try {
      const qs = new URLSearchParams()
      if (whFilter) qs.set('warehouse_id', whFilter)
      if (lowOnly) qs.set('low_only', 'true')
      const res = await api.get(`/api/inventory/stock?${qs.toString()}`)
      setWhStocks(res)
    } catch (e) {
      toast(e.message || 'Failed to load stock balances', 'bad')
    } finally {
      setStockLoading(false)
    }
  }

  const loadTxs = async () => {
    setTxLoading(true)
    try {
      const qs = new URLSearchParams()
      if (whFilter) qs.set('warehouse_id', whFilter)
      if (txTypeFilter !== 'all') qs.set('tx_type', txTypeFilter)
      const res = await api.get(`/api/inventory/transactions?${qs.toString()}`)
      setTxs(res)
    } catch (e) {
      toast(e.message || 'Failed to load inventory transactions', 'bad')
    } finally {
      setTxLoading(false)
    }
  }

  useEffect(() => {
    if (tab === 'stock') loadWhStock()
  }, [tab, whFilter, lowOnly])

  useEffect(() => {
    if (tab === 'transactions') loadTxs()
  }, [tab, whFilter, txTypeFilter])

  const reloadAll = () => {
    reload()
    reloadWarehouses()
    if (tab === 'stock') loadWhStock()
    if (tab === 'transactions') loadTxs()
  }

  const allParts = parts || []
  const allWarehouses = warehouses || []
  const low = allParts.filter((p) => p.low)
  const totalUnits = allParts.reduce((s, p) => s + (p.stock || 0), 0)
  const totalReserved = allParts.reduce((s, p) => s + (p.reserved || 0), 0)
  const totalValue = allParts.reduce((s, p) => s + (p.stock || 0) * (p.unit_cost || 0), 0)

  const categories = [...new Set(allParts.map((p) => p.category || 'General'))]
  const filteredParts = allParts.filter((p) => {
    const q = searchTerm.trim().toLowerCase()
    const matchSearch =
      !q ||
      p.sku?.toLowerCase().includes(q) ||
      p.name?.toLowerCase().includes(q) ||
      p.vendor?.toLowerCase().includes(q)
    const matchCat = !catFilter || (p.category || 'General') === catFilter
    return matchSearch && matchCat
  })

  const filteredWhStocks = (whStocks || []).filter((s) => {
    const q = searchTerm.trim().toLowerCase()
    return (
      !q ||
      s.sku?.toLowerCase().includes(q) ||
      s.part_name?.toLowerCase().includes(q) ||
      s.warehouse_name?.toLowerCase().includes(q)
    )
  })

  const receive = async () => {
    setErr('')
    try {
      const p = await api.post(`/api/parts/${receiving.id}/stock`, {
        qty: Number(receiveQty),
        warehouse_id: receiveWhId ? Number(receiveWhId) : undefined,
        notes: receiveNotes,
      })
      toast(`Added ${receiveQty} ${receiving.unit}. ${p.name} total now ${p.stock}.`, 'ok')
      setReceiving(null)
      setReceiveQty('')
      setReceiveNotes('')
      reloadAll()
    } catch (e) {
      setErr(e.message)
    }
  }

  const createPart = async (e) => {
    e.preventDefault()
    setErr('')
    try {
      await api.post('/api/parts', {
        ...f,
        stock: +f.stock || 0,
        min_level: +f.min_level || 0,
        max_level: +f.max_level || 0,
        unit_cost: +f.unit_cost || 0,
        warehouse_id: f.warehouse_id ? Number(f.warehouse_id) : undefined,
      })
      toast('Spare part saved to inventory.', 'ok')
      setAddingPart(false)
      setF({
        sku: '',
        name: '',
        category: 'Mechanical',
        unit: 'pcs',
        stock: '',
        min_level: '',
        max_level: '',
        vendor: '',
        unit_cost: '',
        location_bin: 'Warehouse A-1',
        warehouse_id: '',
      })
      reloadAll()
    } catch (e2) {
      setErr(e2.message)
    }
  }

  const createWarehouse = async (e) => {
    e.preventDefault()
    setErr('')
    try {
      await api.post('/api/warehouses', whForm)
      toast(`Warehouse ${whForm.code.toUpperCase()} created.`, 'ok')
      setAddingWh(false)
      setWhForm({ code: '', name: '', location_area: '', manager_name: '' })
      reloadAll()
    } catch (ex) {
      setErr(ex.message)
    }
  }

  const handleTransfer = async (e) => {
    e.preventDefault()
    setErr('')
    try {
      const res = await api.post('/api/inventory/transfer', {
        part_id: Number(tf.part_id),
        from_warehouse_id: Number(tf.from_warehouse_id),
        to_warehouse_id: Number(tf.to_warehouse_id),
        qty: Number(tf.qty),
        bin_code: tf.bin_code,
        notes: tf.notes,
      })
      toast(res.message, 'ok')
      setTransferModal(false)
      reloadAll()
    } catch (ex) {
      setErr(ex.message)
    }
  }

  const raisePurchaseRequest = async (part) => {
    const reqQty = Math.max(1, part.order_qty || part.max_level - part.stock || 5)
    try {
      const res = await api.post('/api/procurement/requests', { part_id: part.id, qty: reqQty })
      toast(`Raised Purchase Requisition ${res.pr_number} for ${reqQty} ${part.unit} of ${part.name}.`, 'ok')
    } catch (ex) {
      toast(ex.message || 'Failed to raise Purchase Requisition', 'bad')
    }
  }

  const set = (k, v) => setF((x) => ({ ...x, [k]: v }))

  return (
    <div className="stack" style={{ maxWidth: '100%' }}>
      {/* Header */}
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
            Multi-Warehouse Inventory &amp; Spare Parts
          </h1>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexShrink: 0, flexWrap: 'wrap' }}>
          {manage && allWarehouses.length >= 2 && (
            <button
              type="button"
              className="bt"
              onClick={() => {
                setErr('')
                setTf({
                  part_id: allParts[0]?.id ? String(allParts[0].id) : '',
                  from_warehouse_id: allWarehouses[0]?.id ? String(allWarehouses[0].id) : '',
                  to_warehouse_id: allWarehouses[1]?.id ? String(allWarehouses[1].id) : '',
                  qty: '1',
                  bin_code: 'B-1',
                  notes: '',
                })
                setTransferModal(true)
              }}
            >
              ⇄ Transfer Stock
            </button>
          )}
          {manage && (
            <button
              type="button"
              className="bt"
              onClick={() => {
                setErr('')
                setAddingWh(true)
              }}
            >
              + Add Warehouse
            </button>
          )}
          {manage && (
            <button
              type="button"
              className="bt p"
              style={{ fontWeight: 600 }}
              onClick={() => {
                setErr('')
                set('warehouse_id', allWarehouses[0]?.id ? String(allWarehouses[0].id) : '')
                setAddingPart(true)
              }}
            >
              + Add Spare Part
            </button>
          )}
        </div>
      </div>

      {/* KPI Strip */}
      <div className="kpi-grid">
        <div className="kp" style={{ borderTopColor: '#2563eb', display: 'flex', flexDirection: 'column', justifyContent: 'flex-start', gap: '6px' }}>
          <span>Spare Part SKUs</span>
          <b>{allParts.length}</b>
          <div className="small muted">Across {allWarehouses.length} active warehouse(s)</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#7c3aed', display: 'flex', flexDirection: 'column', justifyContent: 'flex-start', gap: '6px' }}>
          <span>Units On-Hand / Reserved</span>
          <b>{totalUnits}</b>
          <div className="small muted">
            {totalReserved} reserved &bull; {Math.max(0, totalUnits - totalReserved)} available
          </div>
        </div>
        <div className="kp" style={{ borderTopColor: low.length > 0 ? '#dc2626' : '#059669', display: 'flex', flexDirection: 'column', justifyContent: 'flex-start', gap: '6px' }}>
          <span>Low Stock Alerts</span>
          <b style={{ color: low.length > 0 ? '#dc2626' : 'inherit' }}>{low.length}</b>
          <div className="small muted">At or below minimum reorder level</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#0e7490', display: 'flex', flexDirection: 'column', justifyContent: 'flex-start', gap: '6px' }}>
          <span>Total Inventory Value</span>
          <b>{money(totalValue)}</b>
          <div className="small muted">Current valuation across all stores</div>
        </div>
      </div>

      {/* Navigation Tabs */}
      <div className="chips" role="tablist" aria-label="Inventory views" style={{ marginBottom: 0 }}>
        <button type="button" className="chip" aria-pressed={tab === 'parts'} onClick={() => setTab('parts')}>
          🔩 Spare Parts Master
        </button>
        <button type="button" className="chip" aria-pressed={tab === 'stock'} onClick={() => setTab('stock')}>
          🏭 Warehouse Stock Balances
        </button>
        <button type="button" className="chip" aria-pressed={tab === 'transactions'} onClick={() => setTab('transactions')}>
          📒 Stock Transfer History
        </button>
        <button type="button" className="chip" aria-pressed={tab === 'warehouses'} onClick={() => setTab('warehouses')}>
          🏢 Warehouses Master
        </button>
      </div>

      <ErrorNote error={error} />

      {/* Low Stock Reorder Alert Banner */}
      {tab === 'parts' && low.length > 0 && (
        <section className="card" style={{ borderLeft: '4px solid var(--red)', padding: '12px 16px' }}>
          <div className="row" style={{ justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px' }}>
            <h2 style={{ fontSize: '15px', margin: 0 }}>Low-Stock Reorder Alerts ({low.length})</h2>
            <Link to="/procurement" className="bt" style={{ fontSize: '12px', padding: '5px 10px' }}>
              Open Procurement →
            </Link>
          </div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
            {low.map((p) => (
              <div
                key={p.id}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: '8px',
                  background: 'var(--tint-red-bg)',
                  border: '1px solid var(--tint-red-border)',
                  borderRadius: '6px',
                  padding: '5px 10px',
                  fontSize: '12px',
                }}
              >
                <span>
                  <strong>{p.name}</strong> ({p.stock}/{p.min_level} min &bull; Order {p.order_qty})
                </span>
                {canProcure && (
                  <button
                    type="button"
                    className="bt p"
                    style={{ fontSize: '11px', padding: '2px 8px' }}
                    onClick={() => raisePurchaseRequest(p)}
                  >
                    + Raise PR
                  </button>
                )}
              </div>
            ))}
          </div>
        </section>
      )}

      {/* TAB 1: SPARE PARTS MASTER */}
      {tab === 'parts' && (
        <>
          <div className="tb" style={{ justifyContent: 'space-between', alignItems: 'center', gap: '10px', marginBottom: 0 }}>
            <select value={catFilter} onChange={(e) => setCatFilter(e.target.value)} style={{ width: 'auto', minWidth: '170px' }}>
              <option value="">All Categories</option>
              {categories.map((c) => (
                <option key={c} value={c}>{c}</option>
              ))}
            </select>
            <input
              type="search"
              placeholder="Search SKU, part name, vendor..."
              value={searchTerm}
              onChange={(e) => setSearchTerm(e.target.value)}
              style={{ width: '280px', maxWidth: '100%' }}
            />
          </div>

          {loading && !parts && <Loading />}
          {parts && filteredParts.length === 0 && (
            <Empty title="No spare parts match">{manage ? 'Add your first part to start tracking stock.' : 'No parts found.'}</Empty>
          )}
          {parts && filteredParts.length > 0 && (
            <div className="card table-wrap" style={{ padding: 0 }}>
              <table>
                <thead>
                  <tr>
                    <th style={{ padding: '11px 10px 11px 16px' }}>Part &amp; Category</th>
                    <th style={{ padding: '11px 10px' }}>Vendor</th>
                    <th className="n" style={{ padding: '11px 10px' }}>On-Hand / Avail</th>
                    <th style={{ padding: '11px 10px' }}>Warehouse Split</th>
                    <th style={{ padding: '11px 10px' }}>Level</th>
                    <th className="n" style={{ padding: '11px 10px' }}>Unit Cost</th>
                    <th style={{ padding: '11px 16px 11px 10px', textAlign: 'right' }}>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredParts.map((p) => (
                    <tr key={p.id}>
                      <td style={{ padding: '12px 10px 12px 16px', whiteSpace: 'normal', verticalAlign: 'middle' }}>
                        <strong>{p.name}</strong>
                        <div className="small muted" style={{ marginTop: '2px' }}>{p.sku} &bull; {p.category || 'General'}</div>
                      </td>
                      <td style={{ padding: '12px 10px', whiteSpace: 'normal', verticalAlign: 'middle' }}>{p.vendor || '—'}</td>
                      <td className="n" style={{ padding: '12px 10px', whiteSpace: 'nowrap', verticalAlign: 'middle' }}>
                        <strong>{p.stock}</strong> {p.unit}
                        <div className="small muted" style={{ fontSize: '11px', marginTop: '2px' }}>
                          {p.reserved > 0 ? `${p.reserved} res / ${p.available} avail` : `Min ${p.min_level} / Max ${p.max_level}`}
                        </div>
                        {p.low && <div style={{ marginTop: '3px' }}><Pill tone="red">Low stock</Pill></div>}
                      </td>
                      <td style={{ padding: '12px 10px', whiteSpace: 'normal', verticalAlign: 'middle' }}>
                        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px' }}>
                          {(p.warehouses || []).map((w) => (
                            <span key={w.warehouse_id} className="b" style={{ background: 'var(--subtle)', fontSize: '10.5px' }}>
                              {w.warehouse_code}: <strong>{w.on_hand}</strong> ({w.bin_code})
                            </span>
                          ))}
                        </div>
                      </td>
                      <td style={{ padding: '12px 10px', minWidth: 110, verticalAlign: 'middle' }}><StockBar p={p} /></td>
                      <td className="n" style={{ padding: '12px 10px', verticalAlign: 'middle' }}>{money(p.unit_cost)}</td>
                      <td style={{ padding: '12px 16px 12px 10px', textAlign: 'right', whiteSpace: 'nowrap', verticalAlign: 'middle' }}>
                        {manage && (
                          <button
                            type="button"
                            className="bt"
                            style={{ fontSize: '11.5px', padding: '5px 10px' }}
                            onClick={() => {
                              setErr('')
                              setReceiveWhId(p.warehouses?.[0]?.warehouse_id ? String(p.warehouses[0].warehouse_id) : (allWarehouses[0]?.id ? String(allWarehouses[0].id) : ''))
                              setReceiving(p)
                            }}
                          >
                            + Receive Stock
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}

      {/* TAB 2: PER-WAREHOUSE STOCK BALANCES */}
      {tab === 'stock' && (
        <>
          <div className="tb" style={{ justifyContent: 'space-between', alignItems: 'center', gap: '10px', flexWrap: 'wrap', marginBottom: 0 }}>
            <div className="row" style={{ gap: '10px', alignItems: 'center' }}>
              <select value={whFilter} onChange={(e) => setWhFilter(e.target.value)} style={{ width: 'auto', minWidth: '210px' }}>
                <option value="">All Warehouses</option>
                {allWarehouses.map((w) => (
                  <option key={w.id} value={w.id}>{w.code} — {w.name}</option>
                ))}
              </select>
              <label style={{ display: 'flex', alignItems: 'center', gap: '6px', margin: 0, cursor: 'pointer', fontSize: '12.5px' }}>
                <input type="checkbox" checked={lowOnly} onChange={(e) => setLowOnly(e.target.checked)} style={{ width: 'auto' }} />
                Low stock only
              </label>
            </div>
            <input
              type="search"
              placeholder="Search part or warehouse..."
              value={searchTerm}
              onChange={(e) => setSearchTerm(e.target.value)}
              style={{ width: '260px', maxWidth: '100%' }}
            />
          </div>

          {stockLoading && <Loading />}
          {!stockLoading && filteredWhStocks.length === 0 && (
            <Empty title="No stock balances found">Try another warehouse filter or receive parts.</Empty>
          )}
          {!stockLoading && filteredWhStocks.length > 0 && (
            <div className="card table-wrap" style={{ padding: 0 }}>
              <table>
                <thead>
                  <tr>
                    <th style={{ padding: '11px 10px 11px 16px' }}>Warehouse</th>
                    <th style={{ padding: '11px 10px' }}>Bin</th>
                    <th style={{ padding: '11px 10px' }}>Part</th>
                    <th className="n" style={{ padding: '11px 10px' }}>On-Hand</th>
                    <th className="n" style={{ padding: '11px 10px' }}>Reserved (WO)</th>
                    <th className="n" style={{ padding: '11px 10px' }}>Available</th>
                    <th style={{ padding: '11px 16px 11px 10px', textAlign: 'right' }}>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredWhStocks.map((s) => (
                    <tr key={s.id}>
                      <td style={{ padding: '12px 10px 12px 16px', whiteSpace: 'normal', verticalAlign: 'middle' }}>
                        <strong>{s.warehouse_code}</strong>
                        <div className="small muted">{s.warehouse_name}</div>
                      </td>
                      <td style={{ padding: '12px 10px', fontFamily: 'monospace', verticalAlign: 'middle' }}>{s.bin_code}</td>
                      <td style={{ padding: '12px 10px', whiteSpace: 'normal', verticalAlign: 'middle' }}>
                        <strong>{s.part_name}</strong>
                        <div className="small muted">{s.sku}</div>
                      </td>
                      <td className="n" style={{ padding: '12px 10px', verticalAlign: 'middle' }}>{s.on_hand} {s.unit}</td>
                      <td className="n" style={{ padding: '12px 10px', color: s.reserved_qty > 0 ? '#b45309' : 'var(--mu)', fontWeight: s.reserved_qty > 0 ? 700 : 400, verticalAlign: 'middle' }}>
                        {s.reserved_qty}
                      </td>
                      <td className="n" style={{ padding: '12px 10px', fontWeight: 700, color: s.available_qty <= s.min_level ? '#b91c1c' : '#047857', verticalAlign: 'middle' }}>
                        {s.available_qty} {s.unit}
                      </td>
                      <td style={{ padding: '12px 16px 12px 10px', textAlign: 'right', verticalAlign: 'middle' }}>
                        {manage && allWarehouses.length >= 2 && s.available_qty > 0 && (
                          <button
                            type="button"
                            className="bt"
                            style={{ fontSize: '11.5px', padding: '5px 10px' }}
                            onClick={() => {
                              const dest = allWarehouses.find((w) => w.id !== s.warehouse_id)
                              setErr('')
                              setTf({
                                part_id: String(s.part_id),
                                from_warehouse_id: String(s.warehouse_id),
                                to_warehouse_id: dest ? String(dest.id) : '',
                                qty: '1',
                                bin_code: s.bin_code || 'A-1',
                                notes: '',
                              })
                              setTransferModal(true)
                            }}
                          >
                            ⇄ Transfer
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}

      {/* TAB 3: STOCK TRANSACTIONS LEDGER */}
      {tab === 'transactions' && (
        <>
          <div className="tb" style={{ justifyContent: 'space-between', alignItems: 'center', gap: '10px', flexWrap: 'wrap', marginBottom: 0 }}>
            <div className="row" style={{ gap: '8px' }}>
              <select value={txTypeFilter} onChange={(e) => setTxTypeFilter(e.target.value)} style={{ width: 'auto', minWidth: '175px' }}>
                <option value="all">All Movements</option>
                <option value="stock_in">Stock In / GRN</option>
                <option value="reserve">WO Reservation</option>
                <option value="unreserve">Unreserved</option>
                <option value="issue">Issued to WO</option>
                <option value="return">Returned to Store</option>
                <option value="transfer">Warehouse Transfer</option>
                <option value="adjustment">Adjustment</option>
              </select>
              <select value={whFilter} onChange={(e) => setWhFilter(e.target.value)} style={{ width: 'auto', minWidth: '190px' }}>
                <option value="">All Warehouses</option>
                {allWarehouses.map((w) => (
                  <option key={w.id} value={w.id}>{w.code} — {w.name}</option>
                ))}
              </select>
            </div>
            <button type="button" className="bt" onClick={loadTxs}>Refresh</button>
          </div>

          {txLoading && <Loading />}
          {!txLoading && (txs || []).length === 0 && (
            <Empty title="No stock transactions recorded yet">
              Stock receipts, transfers, and Work Order part reservations will appear here.
            </Empty>
          )}
          {!txLoading && (txs || []).length > 0 && (
            <div className="card table-wrap" style={{ padding: 0 }}>
              <table>
                <thead>
                  <tr>
                    <th style={{ padding: '11px 10px 11px 16px' }}>Timestamp</th>
                    <th style={{ padding: '11px 10px' }}>Type</th>
                    <th style={{ padding: '11px 10px' }}>Part</th>
                    <th style={{ padding: '11px 10px' }}>Warehouse</th>
                    <th className="n" style={{ padding: '11px 10px' }}>Qty</th>
                    <th style={{ padding: '11px 10px' }}>Reference &amp; Notes</th>
                    <th style={{ padding: '11px 16px 11px 10px' }}>By</th>
                  </tr>
                </thead>
                <tbody>
                  {txs.map((t) => {
                    const m = TX_META[t.tx_type] || TX_META.stock_in
                    return (
                      <tr key={t.id}>
                        <td style={{ padding: '12px 10px 12px 16px', whiteSpace: 'nowrap', fontSize: '12px', verticalAlign: 'middle' }}>{fmtDateTime(t.created_at)}</td>
                        <td style={{ padding: '12px 10px', verticalAlign: 'middle' }}>
                          <span className="b" style={{ background: m.bg, color: m.color, border: `1px solid ${m.border}`, fontSize: '11px' }}>
                            {m.label}
                          </span>
                        </td>
                        <td style={{ padding: '12px 10px', whiteSpace: 'normal', verticalAlign: 'middle' }}>
                          <strong>{t.part_name}</strong>
                          <div className="small muted">{t.part_sku}</div>
                        </td>
                        <td style={{ padding: '12px 10px', whiteSpace: 'normal', fontSize: '12.5px', verticalAlign: 'middle' }}>
                          {t.to_warehouse_name ? `${t.warehouse_name} → ${t.to_warehouse_name}` : t.warehouse_name}
                        </td>
                        <td className="n" style={{ padding: '12px 10px', fontWeight: 700, verticalAlign: 'middle' }}>{t.qty}</td>
                        <td style={{ padding: '12px 10px', whiteSpace: 'normal', fontSize: '12px', verticalAlign: 'middle' }}>
                          {t.job_id ? (
                            <Link to={`/jobs/${t.job_id}`} style={{ fontFamily: 'monospace', fontWeight: 700, marginRight: '6px' }}>
                              {t.reference || `WO-${t.job_id}`}
                            </Link>
                          ) : (
                            t.reference && <span style={{ fontFamily: 'monospace', fontWeight: 600, marginRight: '6px' }}>{t.reference}</span>
                          )}
                          <span className="muted">{t.notes}</span>
                        </td>
                        <td style={{ padding: '12px 16px 12px 10px', fontSize: '12px', verticalAlign: 'middle' }}>{t.performed_by}</td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}

      {/* TAB 4: WAREHOUSES MASTER */}
      {tab === 'warehouses' && (
        <div className="card table-wrap" style={{ padding: 0 }}>
          <table>
            <thead>
              <tr>
                <th style={{ padding: '11px 10px 11px 16px' }}>Code</th>
                <th style={{ padding: '11px 10px' }}>Warehouse Name</th>
                <th style={{ padding: '11px 10px' }}>Plant Area</th>
                <th style={{ padding: '11px 10px' }}>Store Keeper</th>
                <th className="n" style={{ padding: '11px 10px' }}>Active SKUs</th>
                <th className="n" style={{ padding: '11px 10px' }}>Total Units</th>
                <th className="n" style={{ padding: '11px 10px' }}>Reserved</th>
                <th className="n" style={{ padding: '11px 16px 11px 10px' }}>Stock Value</th>
              </tr>
            </thead>
            <tbody>
              {allWarehouses.map((w) => (
                <tr key={w.id}>
                  <td style={{ padding: '12px 10px 12px 16px', fontFamily: 'monospace', fontWeight: 700, verticalAlign: 'middle' }}>{w.code}</td>
                  <td style={{ padding: '12px 10px', verticalAlign: 'middle' }}><strong>{w.name}</strong></td>
                  <td style={{ padding: '12px 10px', verticalAlign: 'middle' }}>{w.location_area}</td>
                  <td style={{ padding: '12px 10px', verticalAlign: 'middle' }}>{w.manager_name || '—'}</td>
                  <td className="n" style={{ padding: '12px 10px', verticalAlign: 'middle' }}>{w.sku_count}</td>
                  <td className="n" style={{ padding: '12px 10px', verticalAlign: 'middle' }}>{w.total_units}</td>
                  <td className="n" style={{ padding: '12px 10px', verticalAlign: 'middle' }}>{w.total_reserved}</td>
                  <td className="n" style={{ padding: '12px 16px 12px 10px', fontWeight: 700, verticalAlign: 'middle' }}>{money(w.inventory_value)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* RECEIVE STOCK MODAL */}
      {receiving && (
        <Modal title={`Receive Stock: ${receiving.name}`} onClose={() => setReceiving(null)}>
          <ErrorNote error={err} />
          <div className="stack">
            <div className="field">
              <label htmlFor="rwh">Destination Warehouse</label>
              <select id="rwh" value={receiveWhId} onChange={(e) => setReceiveWhId(e.target.value)}>
                {allWarehouses.map((w) => (
                  <option key={w.id} value={w.id}>{w.code} — {w.name}</option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="rq">Quantity Received</label>
              <input id="rq" type="number" min="1" value={receiveQty} onChange={(e) => setReceiveQty(e.target.value)} autoFocus />
              <div className="hint">Total across warehouses: {receiving.stock} {receiving.unit}.</div>
            </div>
            <div className="field">
              <label htmlFor="rn">Notes / GRN Ref (Optional)</label>
              <input id="rn" type="text" placeholder="e.g. GRN-2026-104" value={receiveNotes} onChange={(e) => setReceiveNotes(e.target.value)} />
            </div>
            <div className="row" style={{ justifyContent: 'flex-end' }}>
              <button type="button" className="bt" onClick={() => setReceiving(null)}>Cancel</button>
              <button type="button" className="bt p" disabled={!(+receiveQty > 0)} onClick={receive}>Receive Stock</button>
            </div>
          </div>
        </Modal>
      )}

      {/* ADD SPARE PART MODAL */}
      {addingPart && (
        <Modal title="Add Spare Part" onClose={() => setAddingPart(false)}>
          <form onSubmit={createPart} className="modal-form-compact">
            <ErrorNote error={err} />
            <div className="grid2">
              <div className="field"><label htmlFor="s1">SKU *</label><input id="s1" value={f.sku} onChange={(e) => set('sku', e.target.value)} required autoFocus /></div>
              <div className="field"><label htmlFor="s2">Part Name *</label><input id="s2" value={f.name} onChange={(e) => set('name', e.target.value)} required /></div>
              <div className="field">
                <label htmlFor="scat">Category</label>
                <select id="scat" value={f.category} onChange={(e) => set('category', e.target.value)}>
                  <option value="Mechanical">Mechanical</option>
                  <option value="Electrical">Electrical</option>
                  <option value="Hydraulic">Hydraulic</option>
                  <option value="Consumable">Consumable</option>
                  <option value="Safety">Safety</option>
                  <option value="General">General</option>
                </select>
              </div>
              <div className="field"><label htmlFor="s3">Vendor</label><input id="s3" value={f.vendor} onChange={(e) => set('vendor', e.target.value)} /></div>
              <div className="field"><label htmlFor="s4">Unit Cost (₹)</label><input id="s4" type="number" min="0" value={f.unit_cost} onChange={(e) => set('unit_cost', e.target.value)} /></div>
              <div className="field"><label htmlFor="s6">Unit</label><input id="s6" value={f.unit} onChange={(e) => set('unit', e.target.value)} /></div>
              <div className="field">
                <label htmlFor="swh">Initial Warehouse</label>
                <select id="swh" value={f.warehouse_id} onChange={(e) => set('warehouse_id', e.target.value)}>
                  {allWarehouses.map((w) => (
                    <option key={w.id} value={w.id}>{w.code} — {w.name}</option>
                  ))}
                </select>
              </div>
              <div className="field"><label htmlFor="s5">Opening Stock</label><input id="s5" type="number" min="0" value={f.stock} onChange={(e) => set('stock', e.target.value)} /></div>
              <div className="field"><label htmlFor="s7">Minimum Level</label><input id="s7" type="number" min="0" value={f.min_level} onChange={(e) => set('min_level', e.target.value)} /></div>
              <div className="field"><label htmlFor="s8">Maximum Level</label><input id="s8" type="number" min="0" value={f.max_level} onChange={(e) => set('max_level', e.target.value)} /></div>
            </div>
            <div className="row" style={{ justifyContent: 'flex-end' }}>
              <button type="button" className="bt" onClick={() => setAddingPart(false)}>Cancel</button>
              <button type="submit" className="bt p">Save Part</button>
            </div>
          </form>
        </Modal>
      )}

      {/* ADD WAREHOUSE MODAL */}
      {addingWh && (
        <Modal title="Register Warehouse Storeroom" onClose={() => setAddingWh(false)}>
          <form onSubmit={createWarehouse} className="modal-form-compact">
            <ErrorNote error={err} />
            <div className="grid2">
              <div className="field">
                <label htmlFor="whc">Warehouse Code *</label>
                <input id="whc" required placeholder="e.g. WH-UTILITY" value={whForm.code} onChange={(e) => setWhForm({ ...whForm, code: e.target.value })} />
              </div>
              <div className="field">
                <label htmlFor="whn">Warehouse Name *</label>
                <input id="whn" required placeholder="e.g. Utility Boilers Store" value={whForm.name} onChange={(e) => setWhForm({ ...whForm, name: e.target.value })} />
              </div>
              <div className="field">
                <label htmlFor="whl">Plant / Location Area</label>
                <input id="whl" placeholder="e.g. Utility Block" value={whForm.location_area} onChange={(e) => setWhForm({ ...whForm, location_area: e.target.value })} />
              </div>
              <div className="field">
                <label htmlFor="whm">Store Manager / Keeper</label>
                <input id="whm" placeholder="e.g. Meena Store" value={whForm.manager_name} onChange={(e) => setWhForm({ ...whForm, manager_name: e.target.value })} />
              </div>
            </div>
            <div className="row" style={{ justifyContent: 'flex-end' }}>
              <button type="button" className="bt" onClick={() => setAddingWh(false)}>Cancel</button>
              <button type="submit" className="bt p">Save Warehouse</button>
            </div>
          </form>
        </Modal>
      )}

      {/* INTER-WAREHOUSE STOCK TRANSFER MODAL */}
      {transferModal && (
        <Modal title="Transfer Spare Parts Between Warehouses" onClose={() => setTransferModal(false)}>
          <form onSubmit={handleTransfer} style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
            <ErrorNote error={err} />
            <div className="field" style={{ marginBottom: 0 }}>
              <label>Spare Part *</label>
              <select required value={tf.part_id} onChange={(e) => setTf({ ...tf, part_id: e.target.value })}>
                {allParts.map((p) => (
                  <option key={p.id} value={p.id}>{p.sku} — {p.name} ({p.available} avail)</option>
                ))}
              </select>
            </div>
            <div className="grid2" style={{ gap: '12px' }}>
              <div className="field" style={{ marginBottom: 0 }}>
                <label>From Warehouse *</label>
                <select required value={tf.from_warehouse_id} onChange={(e) => setTf({ ...tf, from_warehouse_id: e.target.value })}>
                  {allWarehouses.map((w) => (
                    <option key={w.id} value={w.id}>{w.code} — {w.name}</option>
                  ))}
                </select>
              </div>
              <div className="field" style={{ marginBottom: 0 }}>
                <label>To Warehouse *</label>
                <select required value={tf.to_warehouse_id} onChange={(e) => setTf({ ...tf, to_warehouse_id: e.target.value })}>
                  {allWarehouses.map((w) => (
                    <option key={w.id} value={w.id}>{w.code} — {w.name}</option>
                  ))}
                </select>
              </div>
            </div>
            <div className="field" style={{ marginBottom: 0 }}>
              <label>Quantity to Transfer *</label>
              <input type="number" min="1" required value={tf.qty} onChange={(e) => setTf({ ...tf, qty: e.target.value })} />
            </div>
            <div className="field" style={{ marginBottom: 0 }}>
              <label>Transfer Note</label>
              <input type="text" placeholder="e.g. Shift stock to Plant B" value={tf.notes} onChange={(e) => setTf({ ...tf, notes: e.target.value })} />
            </div>
            <div className="row" style={{ justifyContent: 'flex-end', marginTop: '4px', gap: '8px' }}>
              <button type="button" className="bt" onClick={() => setTransferModal(false)}>Cancel</button>
              <button type="submit" className="bt p">Execute Transfer</button>
            </div>
          </form>
        </Modal>
      )}
    </div>
  )
}
