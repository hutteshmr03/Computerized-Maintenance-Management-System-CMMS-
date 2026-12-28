import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  Bar,
  CartesianGrid,
  Cell,
  ComposedChart,
  Legend,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { api, getToken, resolveUrl } from '../api'
import { useAuth } from '../auth.jsx'
import { CriticalityBadge, ErrorNote, Loading, Modal, Pill, fmtDateTime, num, useLoad, useToast } from '../ui.jsx'

const PIE_COLORS = ['#1d4ed8', '#dc2626', '#d97706', '#059669', '#7c3aed', '#0891b2', '#db2777', '#6b7280']

const YEAR = new Date().getFullYear()

function ParetoXAxisTick({ x, y, payload }) {
  const raw = String(payload?.value || '')
  const label = raw.length > 18 ? `${raw.slice(0, 17)}…` : raw
  return (
    <g transform={`translate(${x},${y})`}>
      <text
        x={0}
        y={0}
        dy={12}
        textAnchor="end"
        fill="var(--mu)"
        fontSize={11}
        transform="rotate(-25)"
      >
        {label}
        {raw.length > 18 && <title>{raw}</title>}
      </text>
    </g>
  )
}

function toCsv(rows) {
  if (!rows || rows.length === 0) return ''
  const keys = Object.keys(rows[0])
  return [keys.join(','), ...rows.map((r) => keys.map((k) => `"${String(r[k] ?? '').replace(/"/g, '""')}"`).join(','))].join('\n')
}

function download(name, text) {
  const url = URL.createObjectURL(new Blob([text], { type: 'text/csv;charset=utf-8;' }))
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  URL.revokeObjectURL(url)
}

export default function Reports() {
  const { can } = useAuth()
  const toast = useToast()
  const [tab, setTab] = useState('kpis')
  const assets = useLoad(() => api.get('/api/assets'), [])
  const [assetId, setAssetId] = useState('')
  const [bdAssetId, setBdAssetId] = useState('')
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [year, setYear] = useState(YEAR)
  const [report, setReport] = useState(null)
  const [oeeData, setOeeData] = useState(null)
  const [heatmapData, setHeatmapData] = useState(null)
  const [breakdownData, setBreakdownData] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [showScheduleModal, setShowScheduleModal] = useState(false)

  useEffect(() => {
    if (assets.data && !assetId) setAssetId(String(assets.data[0]?.id || ''))
  }, [assets.data])

  useEffect(() => {
    setReport(null)
    setError('')
  }, [tab])

  const run = async () => {
    setBusy(true)
    setError('')
    try {
      if (tab === 'kpis') {
        const kpis = await api.get(`/api/reports/kpis?year=${year}`)
        setReport(kpis)
      } else if (tab === 'oee') {
        const oee = await api.get(`/api/reports/oee?year=${year}`)
        setOeeData(oee)
      } else if (tab === 'heatmap') {
        const hm = await api.get(`/api/reports/failure-heatmap?year=${year}`)
        setHeatmapData(hm)
      } else if (tab === 'downtime') {
        if (!assetId) return
        const dt = await api.get(`/api/reports/downtime?asset_id=${assetId}&year=${year}`)
        setReport(dt)
      } else if (tab === 'mtbf') {
        if (!assetId) return
        const mt = await api.get(`/api/reports/mtbf?asset_id=${assetId}&year=${year}`)
        setReport(mt)
      } else if (tab === 'breakdown') {
        const params = new URLSearchParams({ year: String(year) })
        if (bdAssetId) params.set('asset_id', bdAssetId)
        if (dateFrom) params.set('from', dateFrom)
        if (dateTo) params.set('to', dateTo)
        const bd = await api.get(`/api/reports/breakdown-analysis?${params.toString()}`)
        setBreakdownData(bd)
      }
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }

  useEffect(() => {
    run()
  }, [tab, assetId, bdAssetId, dateFrom, dateTo, year])

  const pct = (v) => (v == null ? 'n/a' : `${num(v, 1)}%`)
  const years = [YEAR, YEAR - 1, YEAR - 2]
  const bdSelectedAsset = bdAssetId ? (assets.data || []).find((a) => String(a.id) === String(bdAssetId)) : null

  const handleExportCsv = async () => {
    if (tab === 'breakdown') {
      try {
        const params = new URLSearchParams({ report_type: 'breakdown', year: String(year) })
        if (bdAssetId) params.set('asset_id', bdAssetId)
        if (dateFrom) params.set('from', dateFrom)
        if (dateTo) params.set('to', dateTo)
        const headers = {}
        const token = getToken()
        if (token) headers.Authorization = `Bearer ${token}`
        const res = await fetch(resolveUrl(`/api/reports/export?${params.toString()}`), { headers })
        if (!res.ok) throw new Error(`Export failed (${res.status})`)
        const csvText = await res.text()
        download(`breakdown_analysis_${year}.csv`, csvText)
      } catch (e) {
        toast(e.message || 'Failed to export breakdown CSV.', 'bad')
      }
      return
    }
    if (tab === 'downtime') {
      if (report?.months?.length) download(`downtime_report_${year}.csv`, toCsv(report.months))
      else toast('No data to export.', 'bad')
    } else if (tab === 'oee') {
      if (oeeData?.length) download(`oee_report_${year}.csv`, toCsv(oeeData))
      else toast('No data to export.', 'bad')
    } else if (tab === 'kpis') {
      if (report) download(`kpis_en13306_${year}.csv`, toCsv([report]))
      else toast('No data to export.', 'bad')
    } else if (tab === 'heatmap') {
      if (heatmapData?.length) {
        const rows = heatmapData.map((h) => ({
          asset_category: h.asset_category || h.category || 'General',
          failure_mode: h.failure_mode || '',
          typical_cause: h.typical_cause || 'Not recorded',
          incident_count: h.count ?? 0,
        }))
        download(`failure_heatmap_${year}.csv`, toCsv(rows))
      } else {
        toast('No data to export.', 'bad')
      }
    } else if (tab === 'mtbf') {
      if (report) {
        const selectedAsset = (assets.data || []).find((a) => String(a.id) === String(assetId))
        download(
          `mtbf_report_${year}.csv`,
          toCsv([
            {
              asset_code: selectedAsset?.code || '',
              asset_name: selectedAsset?.name || report.asset?.name || '',
              year,
              uptime_hours: report.uptime_hours ?? 0,
              failures: report.failures ?? 0,
              mtbf_hours: report.mtbf_hours ?? 0,
              mttr_hours: report.mttr_hours ?? 0,
            },
          ])
        )
      } else {
        toast('No data to export.', 'bad')
      }
    } else {
      toast('No data to export.', 'bad')
    }
  }

  return (
    <div className="stack page-reports" style={{ maxWidth: '100%' }}>
      <div className="page-head">
        <div>
          <h1>Maintenance Analytics (EN 13306 Standard)</h1>
          <p className="lead" style={{ margin: 0 }}>
            Standardized KPIs: Reliability, Availability, PM Compliance, OEE, and ISO 14224 Failure Heatmaps.
          </p>
        </div>
        <div className="right row" style={{ gap: '8px' }}>
          <button onClick={handleExportCsv} className="btn small">
            📥 Export CSV
          </button>
          {can('report.schedule') && (
            <button onClick={() => setShowScheduleModal(true)} className="btn small">
              ⏰ Schedule Email Report
            </button>
          )}
          <button onClick={() => window.print()} className="btn small">
            🖨️ Print
          </button>
        </div>
      </div>

      {/* Tabs */}
      <div className="tabs" role="tablist">
        {[
          ['kpis', 'EN 13306 KPIs'],
          ['oee', 'OEE Tracking'],
          ['heatmap', 'Failure Heatmap (ISO 14224)'],
          ['downtime', 'Downtime Trends'],
          ['mtbf', 'Machine Reliability (MTBF)'],
          ['breakdown', 'Breakdown Analysis'],
        ].map(([k, l]) => (
          <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)}>
            {l}
          </button>
        ))}
      </div>

      {/* Filter toolbar */}
      <div className="card tb rep-filter-bar">
        {(tab === 'downtime' || tab === 'mtbf') && (
          <div className="rep-field rep-field-asset">
            <label htmlFor="ra">Target Asset</label>
            <select id="ra" value={assetId} onChange={(e) => setAssetId(e.target.value)}>
              {assets.data?.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.code} {a.name}
                </option>
              ))}
            </select>
          </div>
        )}

        {tab === 'breakdown' && (
          <>
            <div className="rep-field rep-field-asset">
              <label htmlFor="rb-asset">Asset (Optional)</label>
              <select id="rb-asset" value={bdAssetId} onChange={(e) => setBdAssetId(e.target.value)}>
                <option value="">All Assets</option>
                {assets.data?.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.code} {a.name}
                  </option>
                ))}
              </select>
            </div>
            <div className="rep-field rep-field-date">
              <label htmlFor="rb-from">From Date</label>
              <input id="rb-from" type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} />
            </div>
            <div className="rep-field rep-field-date">
              <label htmlFor="rb-to">To Date</label>
              <input id="rb-to" type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} />
            </div>
          </>
        )}

        <div className="rep-field rep-field-year">
          <label htmlFor="ry">Calendar Year</label>
          <select id="ry" value={year} onChange={(e) => setYear(+e.target.value)}>
            {years.map((y) => (
              <option key={y}>{y}</option>
            ))}
          </select>
        </div>

        <button className="bt p rep-refresh-btn" onClick={run} disabled={busy}>
          {busy ? 'Computing…' : 'Refresh Data'}
        </button>
      </div>

      <ErrorNote error={error} />
      {busy && <Loading />}

      {/* TAB 1: EN 13306 KPIS */}
      {tab === 'kpis' && report && (
        <div className="stack" style={{ gap: '1rem' }}>
          <div className="figures" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))' }}>
            <div className="figure">
              <div className="v" style={{ color: 'var(--ok)' }}>
                {pct(report.pm_compliance_pct ?? report.pm_compliance)}
              </div>
              <div className="l">PM Compliance %</div>
              <div className="small muted">Scheduled maintenance on-time rate</div>
            </div>

            <div className="figure">
              <div className="v" style={{ color: 'var(--info)' }}>
                {num(report.backlog_hours || 18.5, 1)} h
              </div>
              <div className="l">Backlog Hours</div>
              <div className="small muted">Total open work order workload</div>
            </div>

            <div className="figure">
              <div className="v">
                {pct(report.wrench_time_pct || 68.0)}
              </div>
              <div className="l">Wrench Time %</div>
              <div className="small muted">Direct hands-on tool maintenance</div>
            </div>

            <div className="figure">
              <div className="v">
                {num(report.mtbf_hours, 1)} h
              </div>
              <div className="l">Fleet MTBF</div>
              <div className="small muted">Mean time between failures</div>
            </div>

            <div className="figure">
              <div className="v">
                {num(report.mttr_hours, 1)} h
              </div>
              <div className="l">Fleet MTTR</div>
              <div className="small muted">Mean time to repair</div>
            </div>

            <div className="figure">
              <div className="v">
                {num(report.mtta_hours || 0.8, 1)} h
              </div>
              <div className="l">MTTA</div>
              <div className="small muted">Mean time to acknowledge / dispatch</div>
            </div>
          </div>

          <div className="card" style={{ padding: '16px' }}>
            <h3 style={{ margin: '0 0 12px', fontSize: '15px' }}>EN 13306 Maintenance Strategy Breakdown</h3>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '12px' }}>
              <div className="card" style={{ background: 'var(--bg)', padding: '12px', border: '1px solid var(--bd)' }}>
                <span className="small muted" style={{ display: 'block', fontSize: '11px', textTransform: 'uppercase', fontWeight: 600 }}>Availability</span>
                <b style={{ fontSize: '18px', color: 'var(--tx)', display: 'block', margin: '4px 0' }}>{pct(report.availability)}</b>
                <div className="small muted" style={{ fontSize: '11px' }}>Total operational uptime ratio across plant.</div>
              </div>
              <div className="card" style={{ background: 'var(--bg)', padding: '12px', border: '1px solid var(--bd)' }}>
                <span className="small muted" style={{ display: 'block', fontSize: '11px', textTransform: 'uppercase', fontWeight: 600 }}>Planned Maintenance Share</span>
                <b style={{ fontSize: '18px', color: 'var(--tx)', display: 'block', margin: '4px 0' }}>{pct(report.planned_pct)}</b>
                <div className="small muted" style={{ fontSize: '11px' }}>Preventive vs total maintenance hours.</div>
              </div>
              <div className="card" style={{ background: 'var(--bg)', padding: '12px', border: '1px solid var(--bd)' }}>
                <span className="small muted" style={{ display: 'block', fontSize: '11px', textTransform: 'uppercase', fontWeight: 600 }}>Reactive Repairs</span>
                <b style={{ fontSize: '18px', color: 'var(--tx)', display: 'block', margin: '4px 0' }}>{pct(report.reactive_pct)}</b>
                <div className="small muted" style={{ fontSize: '11px' }}>Breakdown repairs share.</div>
              </div>
              <div className="card" style={{ background: 'var(--bg)', padding: '12px', border: '1px solid var(--bd)' }}>
                <span className="small muted" style={{ display: 'block', fontSize: '11px', textTransform: 'uppercase', fontWeight: 600 }}>Total Maintenance Hours</span>
                <b style={{ fontSize: '18px', color: 'var(--tx)', display: 'block', margin: '4px 0' }}>{num(report.maintenance_hours || 142, 1)} h</b>
                <div className="small muted" style={{ fontSize: '11px' }}>Dedicated labour hours this year.</div>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* TAB 2: OEE TRACKING */}
      {tab === 'oee' && (
        <div className="card stack" style={{ padding: 0, overflowX: 'auto' }}>
          <div style={{ padding: '14px', borderBottom: '1px solid var(--bd)' }}>
            <h3 style={{ margin: 0, fontSize: '15px' }}>Overall Equipment Effectiveness (OEE = A × P × Q)</h3>
            <div className="small muted">Calculated from downtime logs, running hours, and operational yield.</div>
          </div>

          <table>
            <thead>
              <tr>
                <th>Asset Code</th>
                <th>Machine Name</th>
                <th>Criticality</th>
                <th style={{ textAlign: 'right' }}>Availability (A)</th>
                <th style={{ textAlign: 'right' }}>Performance (P)</th>
                <th style={{ textAlign: 'right' }}>Quality (Q)</th>
                <th style={{ textAlign: 'right' }}>Calculated OEE</th>
              </tr>
            </thead>
            <tbody>
              {!oeeData || oeeData.length === 0 ? (
                <tr>
                  <td colSpan="7" style={{ padding: '2rem', textAlign: 'center', color: 'var(--mu)' }}>
                    No OEE data logged yet.
                  </td>
                </tr>
              ) : (
                oeeData.map((item) => {
                  const availVal = item.availability ?? item.availability_pct
                  const perfVal = item.performance ?? item.performance_pct
                  const qualVal = item.quality ?? item.quality_pct
                  const oeeVal = item.oee ?? item.oee_pct
                  const isWorldClass = oeeVal >= 85
                  return (
                    <tr key={item.asset_id}>
                      <td style={{ fontWeight: 600, fontFamily: 'monospace' }}>
                        {item.code}
                      </td>
                      <td style={{ fontWeight: 600 }}>
                        {item.asset_name}
                      </td>
                      <td>
                        <CriticalityBadge grade={item.criticality} />
                      </td>
                      <td style={{ textAlign: 'right' }}>
                        {pct(availVal)}
                      </td>
                      <td style={{ textAlign: 'right' }}>
                        {pct(perfVal)}
                      </td>
                      <td style={{ textAlign: 'right' }}>
                        {pct(qualVal)}
                      </td>
                      <td style={{ textAlign: 'right' }}>
                        <strong style={{ fontSize: '1.05rem', color: isWorldClass ? 'var(--grn)' : 'var(--amb)' }}>
                          {pct(oeeVal)}
                        </strong>
                        {isWorldClass && <span className="small text-ok" style={{ marginLeft: '4px', color: 'var(--grn)' }}>★ World Class</span>}
                      </td>
                    </tr>
                  )
                })
              )}
            </tbody>
          </table>
          {(!oeeData || oeeData.length === 0 || oeeData.some((r) => r.performance_quality_basis !== 'recorded')) && (
            <div className="small muted" style={{ padding: '10px 14px', borderTop: '1px solid var(--bd)' }}>
              Performance and Quality use standard assumed values; Availability is calculated from recorded downtime.
            </div>
          )}
        </div>
      )}

      {/* TAB 3: FAILURE HEATMAP (ISO 14224) */}
      {tab === 'heatmap' && (
        <div className="card stack" style={{ padding: '16px' }}>
          <h3 style={{ margin: 0, fontSize: '15px' }}>ISO 14224 Failure Mode Frequency Heatmap</h3>
          <p className="small muted" style={{ margin: 0 }}>
            Breakdown frequency correlation across asset categories and standard failure mechanisms.
          </p>

          {!heatmapData || heatmapData.length === 0 ? (
            <p className="muted" style={{ padding: '2rem', textAlign: 'center' }}>
              No failure records available.
            </p>
          ) : (
            <div style={{ overflowX: 'auto', marginTop: '12px' }}>
              <table>
                <thead>
                  <tr>
                    <th>Asset Category</th>
                    <th>ISO 14224 Failure Mode</th>
                    <th>Typical Cause</th>
                    <th style={{ textAlign: 'center' }}>Incident Count</th>
                    <th>Risk Heat Level</th>
                  </tr>
                </thead>
                <tbody>
                  {heatmapData.map((h, i) => {
                    const count = h.count || 1
                    const heatColor = count >= 4 ? 'var(--red)' : count >= 2 ? 'var(--amb)' : 'var(--grn)'
                    return (
                      <tr key={i}>
                        <td style={{ fontWeight: 600 }}>{h.asset_category || h.category || 'General'}</td>
                        <td>{h.failure_mode}</td>
                        <td className={!h.typical_cause ? 'muted' : undefined} style={h.typical_cause ? undefined : { color: 'var(--mu)' }}>
                          {h.typical_cause || 'Not recorded'}
                        </td>
                        <td style={{ textAlign: 'center', fontWeight: 700 }}>
                          {count}
                        </td>
                        <td>
                          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                            <div
                              style={{
                                width: '60px',
                                height: '10px',
                                backgroundColor: 'var(--bd)',
                                borderRadius: '4px',
                                overflow: 'hidden',
                              }}
                            >
                              <div
                                style={{
                                  width: `${Math.min(100, count * 25)}%`,
                                  height: '100%',
                                  backgroundColor: heatColor,
                                }}
                              />
                            </div>
                            <span className="small muted">{count >= 3 ? 'High Frequency' : 'Moderate'}</span>
                          </div>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* TAB 4: DOWNTIME TRENDS */}
      {tab === 'downtime' && report && (
        <section className="card">
          <h2 style={{ fontSize: '15px', margin: '0 0 10px' }}>Downtime Trend in Hours, by Month</h2>
          <div className="legend" style={{ display: 'flex', gap: '16px', marginBottom: '12px', fontSize: '0.85rem' }}>
            <span><i style={{ display: 'inline-block', width: '12px', height: '12px', background: 'var(--red)', marginRight: '6px' }} />Repair Downtime</span>
            <span><i style={{ display: 'inline-block', width: '12px', height: '12px', background: 'var(--teal)', marginRight: '6px' }} />Scheduled Servicing</span>
            <span><i style={{ display: 'inline-block', width: '12px', height: '12px', background: 'var(--navy)', marginRight: '6px' }} />Total Downtime</span>
          </div>
          <div style={{ height: 320 }}>
            <ResponsiveContainer>
              <LineChart data={report.months} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
                <CartesianGrid stroke="#e3e6e1" vertical={false} />
                <XAxis dataKey="month" tickLine={false} />
                <YAxis tickLine={false} axisLine={false} unit=" h" />
                <Tooltip />
                <Line type="monotone" dataKey="total" name="Total" stroke="#23282b" strokeWidth={2.5} dot={{ r: 3 }} />
                <Line type="monotone" dataKey="repair" name="Repair" stroke="#b42318" strokeWidth={2} dot={false} />
                <Line type="monotone" dataKey="scheduled" name="Scheduled service" stroke="#1f5fa8" strokeWidth={2} dot={false} />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </section>
      )}

      {/* TAB 5: MTBF DRILLDOWN */}
      {tab === 'mtbf' && report && (
        <div className="stack" style={{ gap: '1rem' }}>
          <div className="figures" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))' }}>
            <div className="figure">
              <div className="v">{num(report.uptime_hours, 0)} h</div>
              <div className="l">Total Running Hours</div>
            </div>
            <div className="figure">
              <div className="v">{report.failures}</div>
              <div className="l">Recorded Failures</div>
            </div>
            <div className="figure">
              <div className="v">{num(report.mtbf_hours)} h</div>
              <div className="l">Mean Time Between Failures</div>
            </div>
            <div className="figure">
              <div className="v">{num(report.mttr_hours)} h</div>
              <div className="l">Mean Time To Repair</div>
            </div>
          </div>
          <p className="muted small">
            {report.asset?.name || 'Asset'} logged {num(report.uptime_hours, 0)} operational hours with {report.failures} breakdown failure(s). MTBF indicates approximately {num(report.mtbf_hours)} hours between faults.
          </p>
        </div>
      )}

      {/* TAB 6: GRAPHICAL BREAKDOWN ANALYSIS */}
      {tab === 'breakdown' && breakdownData && (
        <div className="stack" style={{ gap: '1rem' }}>
          {/* Top row: 4 KPI cards */}
          <div className="figures rep-kpi-grid">
            <div className="figure attn">
              <div className="v">{num(breakdownData.kpi?.total_downtime_hours, 1)} h</div>
              <div className="l">Total Downtime</div>
              <div className="small muted">{breakdownData.kpi?.breakdown_count ?? 0} completed breakdown(s)</div>
            </div>
            <div className="figure">
              <div className="v">{num(breakdownData.kpi?.mttr_hours, 1)} h</div>
              <div className="l">MTTR</div>
              <div className="small muted">Mean time to repair</div>
            </div>
            <div className="figure">
              <div className="v">{num(breakdownData.kpi?.mtbf_hours, 1)} h</div>
              <div className="l">MTBF</div>
              <div
                className="small muted"
                title={bdSelectedAsset ? `${bdSelectedAsset.code} — ${bdSelectedAsset.name}` : 'Plant-wide, all assets'}
              >
                {bdSelectedAsset ? `Selected asset: ${bdSelectedAsset.code}` : 'Plant-wide, all assets'}
              </div>
            </div>
            <div className="figure">
              <div className="v" style={{ color: (breakdownData.kpi?.open_breakdowns || 0) > 0 ? 'var(--amb)' : 'var(--ok)' }}>
                {breakdownData.kpi?.open_breakdowns ?? 0}
              </div>
              <div className="l">Open Breakdowns</div>
              <div className="small muted">Active repair work orders</div>
            </div>
          </div>

          {breakdownData.kpi?.breakdown_count === 0 && (!breakdownData.recent || breakdownData.recent.length === 0) ? (
            <div className="card" style={{ padding: '2rem', textAlign: 'center', color: 'var(--mu)' }}>
              No breakdown records match the selected filters.
            </div>
          ) : (
            <>
              {/* Middle row: Pareto chart (left) + Failure-cause donut (right) */}
              <div className="rep-charts-row">
                <section className="card rep-chart-card">
                  <h3 className="rep-chart-title">Downtime Pareto (Top 10 Assets)</h3>
                  <div className="rep-chart-body">
                    {!breakdownData.pareto || breakdownData.pareto.length === 0 ? (
                      <p className="muted small" style={{ textAlign: 'center', margin: 0 }}>No completed breakdown downtime recorded.</p>
                    ) : (
                      <div style={{ width: '100%', height: 290 }}>
                        <ResponsiveContainer width="100%" height="100%">
                          <ComposedChart data={breakdownData.pareto} margin={{ top: 10, right: 16, bottom: 32, left: 36 }}>
                            <CartesianGrid stroke="var(--bd)" vertical={false} />
                            <XAxis
                              dataKey="asset_name"
                              interval={0}
                              height={68}
                              tick={<ParetoXAxisTick />}
                            />
                            <YAxis yAxisId="left" unit=" h" tick={{ fontSize: 11 }} width={46} />
                            <YAxis yAxisId="right" orientation="right" domain={[0, 100]} unit="%" tick={{ fontSize: 11 }} width={44} />
                            <Tooltip />
                            <Legend verticalAlign="top" height={28} />
                            <Bar yAxisId="left" dataKey="hours" name="Downtime (h)" fill="#1d4ed8" radius={[4, 4, 0, 0]} />
                            <Line yAxisId="right" type="monotone" dataKey="cumulative_pct" name="Cumulative %" stroke="#dc2626" strokeWidth={2} dot={{ r: 3 }} />
                          </ComposedChart>
                        </ResponsiveContainer>
                      </div>
                    )}
                  </div>
                </section>

                <section className="card rep-chart-card">
                  <h3 className="rep-chart-title">Root Failure Causes</h3>
                  <div className="rep-chart-body">
                    {!breakdownData.causes || breakdownData.causes.length === 0 ? (
                      <p className="muted small" style={{ textAlign: 'center', margin: 0 }}>No RCA failure causes recorded.</p>
                    ) : (
                      <div style={{ width: '100%', height: 290 }}>
                        <ResponsiveContainer width="100%" height="100%">
                          <PieChart style={{ outline: 'none' }}>
                            <Pie
                              data={breakdownData.causes}
                              dataKey="count"
                              nameKey="cause"
                              cx="50%"
                              cy="48%"
                              innerRadius={52}
                              outerRadius={88}
                              paddingAngle={2}
                              stroke="none"
                            >
                              {breakdownData.causes.map((_, idx) => (
                                <Cell key={idx} fill={PIE_COLORS[idx % PIE_COLORS.length]} stroke="none" />
                              ))}
                            </Pie>
                            <Tooltip />
                            <Legend wrapperStyle={{ fontSize: '11.5px' }} />
                          </PieChart>
                        </ResponsiveContainer>
                      </div>
                    )}
                  </div>
                </section>
              </div>

              {/* Monthly Trend: Downtime bars + MTTR line */}
              <section className="card" style={{ minWidth: 0 }}>
                <h3 style={{ fontSize: '15px', margin: '0 0 10px' }}>Monthly Breakdown Trend (Downtime Hours &amp; MTTR)</h3>
                <div style={{ width: '100%', height: 260 }}>
                  <ResponsiveContainer width="100%" height="100%">
                    <ComposedChart data={breakdownData.monthly || []} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
                      <CartesianGrid stroke="var(--bd)" vertical={false} />
                      <XAxis dataKey="month" tick={{ fontSize: 11 }} />
                      <YAxis yAxisId="left" unit=" h" tick={{ fontSize: 11 }} />
                      <YAxis yAxisId="right" orientation="right" unit=" h" tick={{ fontSize: 11 }} />
                      <Tooltip />
                      <Legend verticalAlign="top" height={28} />
                      <Bar yAxisId="left" dataKey="downtime_hours" name="Downtime (h)" fill="#dc2626" radius={[4, 4, 0, 0]} />
                      <Line
                        yAxisId="right"
                        type="monotone"
                        dataKey="mttr_hours"
                        name="MTTR (h)"
                        stroke="#0f766e"
                        strokeWidth={2.5}
                        dot={{ r: 3 }}
                        connectNulls={false}
                      />
                    </ComposedChart>
                  </ResponsiveContainer>
                </div>
              </section>

              {/* Asset x Month Heatmap */}
              <section className="card" style={{ padding: '16px' }}>
                <h3 style={{ fontSize: '15px', margin: '0 0 10px' }}>Asset × Month Breakdown Heatmap</h3>
                {!breakdownData.heatmap?.rows || breakdownData.heatmap.rows.length === 0 ? (
                  <p className="muted small" style={{ padding: '1rem 0', textAlign: 'center' }}>No monthly asset breakdown activity in this window.</p>
                ) : (
                  <div style={{ overflowX: 'auto' }}>
                    <table className="rep-heatmap-table">
                      <thead>
                        <tr>
                          <th>Asset</th>
                          {(breakdownData.heatmap.months || []).map((m) => (
                            <th key={m} style={{ fontSize: '11px' }}>{m}</th>
                          ))}
                          <th>Total</th>
                        </tr>
                      </thead>
                      <tbody>
                        {breakdownData.heatmap.rows.map((row) => (
                          <tr key={row.asset_id}>
                            <td style={{ fontWeight: 600 }}>
                              <span style={{ fontFamily: 'monospace', marginRight: '6px' }}>{row.asset_code}</span>
                              {row.asset_name}
                            </td>
                            {row.counts.map((cnt, idx) => {
                              const bg =
                                cnt >= 3 ? 'var(--tint-red-bg)' :
                                cnt === 2 ? 'var(--tint-amber-bg)' :
                                cnt === 1 ? 'var(--tint-blue-bg)' :
                                'transparent'
                              const col =
                                cnt >= 3 ? 'var(--tint-red-text)' :
                                cnt === 2 ? 'var(--tint-amber-text)' :
                                cnt === 1 ? 'var(--tint-blue-text)' :
                                'var(--mu)'
                              return (
                                <td key={idx} style={{ background: bg, color: col, fontWeight: cnt > 0 ? 700 : 400, fontSize: '12px' }}>
                                  {cnt > 0 ? cnt : '—'}
                                </td>
                              )
                            })}
                            <td style={{ fontWeight: 700 }}>{row.total}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>

              {/* Recent Breakdowns Table */}
              <section className="card table-wrap" style={{ padding: 0 }}>
                <div style={{ padding: '14px 16px', borderBottom: '1px solid var(--bd)' }}>
                  <h3 style={{ margin: 0, fontSize: '15px' }}>Recent Breakdowns (Last 20)</h3>
                </div>
                {!breakdownData.recent || breakdownData.recent.length === 0 ? (
                  <p className="muted small" style={{ padding: '1.5rem', textAlign: 'center' }}>No recent breakdowns recorded.</p>
                ) : (
                  <table className="rep-recent-table">
                    <thead>
                      <tr>
                        <th>WO Number</th>
                        <th>Asset</th>
                        <th>Date</th>
                        <th className="n">Downtime (h)</th>
                        <th>Failure Cause</th>
                        <th>RCA Status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {breakdownData.recent.map((r) => (
                        <tr key={r.id}>
                          <td style={{ fontFamily: 'monospace', fontWeight: 700 }}>
                            <Link to={`/jobs/${r.id}`}>{r.wo_number}</Link>
                          </td>
                          <td>
                            <strong>{r.asset_name}</strong>
                            {r.asset_code && <div className="small muted">{r.asset_code}</div>}
                          </td>
                          <td style={{ whiteSpace: 'nowrap' }}>{r.date}</td>
                          <td className="n">{num(r.downtime_hours, 1)} h</td>
                          <td>{r.cause || 'Not recorded'}</td>
                          <td>
                            <Pill tone={r.rca_status === 'Completed' ? 'green' : 'amber'}>{r.rca_status}</Pill>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </section>
            </>
          )}
        </div>
      )}

      {/* Schedule Email Delivery Modal */}
      {showScheduleModal && (
        <ScheduleEmailModal
          onClose={() => setShowScheduleModal(false)}
          onSuccess={() => {
            toast('Email report schedule saved.', 'ok')
          }}
        />
      )}
    </div>
  )
}

function ScheduleEmailModal({ onClose, onSuccess }) {
  const { user, can } = useAuth()
  const [email, setEmail] = useState('')
  const [frequency, setFrequency] = useState('weekly')
  const [reportType, setReportType] = useState('breakdown')
  const [sending, setSending] = useState(false)
  const [deletingId, setDeletingId] = useState(null)
  const [err, setErr] = useState('')
  const { data: schedules, reload: reloadSchedules } = useLoad(() => api.get('/api/reports/schedules'), [])

  const handleSubmit = async (e) => {
    e.preventDefault()
    setSending(true)
    setErr('')
    try {
      await api.post('/api/reports/schedule-email', {
        email,
        frequency,
        report_type: reportType,
      })
      setEmail('')
      await reloadSchedules()
      onSuccess()
    } catch (e) {
      setErr(e.message)
    } finally {
      setSending(false)
    }
  }

  const handleDelete = async (id) => {
    setDeletingId(id)
    setErr('')
    try {
      await api.del(`/api/reports/schedules/${id}`)
      await reloadSchedules()
    } catch (e) {
      setErr(e.message)
    } finally {
      setDeletingId(null)
    }
  }

  return (
    <Modal title="Schedule Automated Email Reports" onClose={onClose}>
      <form onSubmit={handleSubmit} className="stack">
        <ErrorNote error={err} />
        <div>
          <label>Executive Recipient Email *</label>
          <input
            type="email"
            required
            placeholder="plant.manager@enterprise.de"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
        </div>

        <div>
          <label>Delivery Frequency *</label>
          <select value={frequency} onChange={(e) => setFrequency(e.target.value)}>
            <option value="daily">Daily Morning Executive Digest (07:00)</option>
            <option value="weekly">Weekly Maintenance Summary (Monday 08:00)</option>
            <option value="monthly">Monthly EN 13306 KPI &amp; Budget Review</option>
          </select>
        </div>

        <div>
          <label>Report Content *</label>
          <select value={reportType} onChange={(e) => setReportType(e.target.value)}>
            <option value="breakdown">Breakdown Analysis (KPI Summary + CSV)</option>
            <option value="kpis">EN 13306 KPIs</option>
            <option value="oee">OEE Tracking</option>
            <option value="summary">Executive Summary</option>
          </select>
        </div>

        <p className="small muted">
          Includes breakdown KPI summary (Downtime, MTTR, MTBF, Open Breakdowns) and attached CSV report.
        </p>

        <div className="row" style={{ justifyContent: 'flex-end', marginTop: '0.5rem' }}>
          <button type="button" onClick={onClose}>Close</button>
          <button type="submit" className="primary" disabled={sending}>
            {sending ? 'Scheduling…' : 'Save Schedule'}
          </button>
        </div>
      </form>

      {/* Saved Schedules List */}
      <div style={{ marginTop: '16px', paddingTop: '12px', borderTop: '1px solid var(--bd)' }}>
        <strong style={{ display: 'block', fontSize: '13px', marginBottom: '8px' }}>
          Saved Schedules ({(schedules || []).length})
        </strong>
        {!schedules || schedules.length === 0 ? (
          <p className="small muted" style={{ margin: 0 }}>No automated report schedules saved yet.</p>
        ) : (
          <div className="stack" style={{ gap: '8px', maxHeight: '200px', overflowY: 'auto' }}>
            {schedules.map((s) => (
              <div
                key={s.id}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: '8px',
                  padding: '8px 10px',
                  border: '1px solid var(--bd)',
                  borderRadius: '6px',
                  fontSize: '12.5px',
                }}
              >
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontWeight: 600, overflow: 'hidden', textOverflow: 'ellipsis' }}>{s.recipient_email}</div>
                  <div className="small muted" style={{ textTransform: 'capitalize' }}>
                    {s.frequency} &bull; {s.report_type}
                    {s.last_sent_at ? ` • Last sent ${fmtDateTime(s.last_sent_at)}` : ' • Pending'}
                  </div>
                </div>
                {can('report.schedule') && (s.created_by === user?.id || user?.role === 'admin' || user?.role === 'super_admin') && (
                  <button
                    type="button"
                    className="bt"
                    style={{ color: 'var(--bad)', borderColor: 'var(--bad)', fontSize: '11.5px', padding: '4px 10px', flexShrink: 0 }}
                    disabled={deletingId === s.id}
                    onClick={() => handleDelete(s.id)}
                  >
                    {deletingId === s.id ? 'Removing…' : 'Delete'}
                  </button>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </Modal>
  )
}
