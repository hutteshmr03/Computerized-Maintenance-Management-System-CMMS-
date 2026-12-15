import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { api } from '../api'
import { useAuth } from '../auth.jsx'
import { CriticalityBadge, Empty, ErrorNote, Loading, Modal, StatusBadge, fmtDateTime, useLoad, useToast } from '../ui.jsx'

const STATUS_BADGE = {
  normal: { label: 'Normal', bg: 'var(--tint-green-bg)', color: 'var(--tint-green-text)', border: 'var(--tint-green-border)' },
  warning: { label: 'Warning', bg: 'var(--tint-amber-bg)', color: 'var(--tint-amber-text)', border: 'var(--tint-amber-border)' },
  critical: { label: 'Critical', bg: 'var(--tint-red-bg)', color: 'var(--tint-red-text)', border: 'var(--tint-red-border)' },
}

const ALERT_STATUS = {
  active: { label: 'Active', bg: 'var(--tint-red-bg)', color: 'var(--tint-red-text)', border: 'var(--tint-red-border)' },
  acknowledged: { label: 'Acknowledged', bg: 'var(--tint-amber-bg)', color: 'var(--tint-amber-text)', border: 'var(--tint-amber-border)' },
  resolved: { label: 'Resolved', bg: 'var(--tint-green-bg)', color: 'var(--tint-green-text)', border: 'var(--tint-green-border)' },
}

export default function Utilities() {
  const { user, can } = useAuth()
  const toast = useToast()
  const canLog = can('reading.log') || ['admin', 'super_admin', 'maintenance_manager', 'maintenance_engineer', 'technician'].includes(user?.role)
  const canEditSensor = ['admin', 'super_admin', 'maintenance_manager', 'maintenance_engineer'].includes(user?.role)
  const canActAlert = ['admin', 'super_admin', 'maintenance_manager', 'maintenance_engineer', 'technician', 'production_manager'].includes(user?.role)

  const { data: overview, error, loading, reload } = useLoad(() => api.get('/api/utilities/overview'), [])
  const { data: sensors, reload: reloadSensors } = useLoad(() => api.get('/api/iot/sensors'), [])
  const { data: alerts, reload: reloadAlerts } = useLoad(() => api.get('/api/iot/alerts'), [])
  const { data: assets } = useLoad(() => api.get('/api/assets'), [])

  const [tab, setTab] = useState('dashboard') // dashboard | utilities | sensors | alerts
  const [selectedSensorId, setSelectedSensorId] = useState('')
  const [dashData, setDashData] = useState(null)
  const [dashLoading, setDashLoading] = useState(false)
  const [alertFilter, setAlertFilter] = useState('all')

  const [showMeterModal, setShowMeterModal] = useState(false)
  const [showSensorModal, setShowSensorModal] = useState(false)
  const [editingSensor, setEditingSensor] = useState(null)
  const [showIngestModal, setShowIngestModal] = useState(false)

  const loadDashboard = async (sid = selectedSensorId) => {
    setDashLoading(true)
    try {
      const url = sid ? `/api/iot/dashboard?sensor_id=${sid}` : '/api/iot/dashboard'
      const res = await api.get(url)
      setDashData(res)
      if (!sid && res?.selected_sensor?.id) {
        setSelectedSensorId(String(res.selected_sensor.id))
      }
    } catch (e) {
      toast(e.message || 'Failed to load IoT dashboard', 'bad')
    } finally {
      setDashLoading(false)
    }
  }

  useEffect(() => {
    loadDashboard(selectedSensorId)
  }, [selectedSensorId])

  const reloadAll = () => {
    reload()
    reloadSensors()
    reloadAlerts()
    loadDashboard(selectedSensorId)
  }

  const handleAlertAction = async (alertId, action) => {
    try {
      await api.post(`/api/iot/alerts/${alertId}/action/${action}`, {})
      toast(`Alert ${action}d.`, 'ok')
      reloadAll()
    } catch (e) {
      toast(e.message || 'Failed to update alert', 'bad')
    }
  }

  const sum = overview?.summary || {}
  const dashSum = dashData?.summary || {}
  const allAlerts = alerts || []
  const filteredAlerts = allAlerts.filter((a) => alertFilter === 'all' || a.status === alertFilter)

  return (
    <div className="stack" style={{ maxWidth: '100%' }}>
      {/* Header */}
      <div className="row" style={{ justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '12px' }}>
        <div>
          <h1 style={{ margin: 0, fontSize: '1.5rem', fontWeight: 700 }}>
            Utilities &amp; IoT Condition Telemetry
          </h1>
          <p className="muted" style={{ margin: '4px 0 0 0', fontSize: '12.5px' }}>
            Compressors, Chillers, Boilers &amp; Generators monitoring, IoT gateway sensors, live trends &amp; threshold alerts (SCR-043 to SCR-047).
          </p>
        </div>

        <div className="row" style={{ gap: '8px', flexWrap: 'wrap' }}>
          {canLog && (
            <button type="button" className="bt" onClick={() => setShowMeterModal(true)}>
              + Log Utility Meter
            </button>
          )}
          {canLog && (
            <button type="button" className="bt" onClick={() => setShowSensorModal(true)}>
              + Register IoT Sensor
            </button>
          )}
          {canLog && (
            <button type="button" className="bt p" style={{ fontWeight: 600 }} onClick={() => setShowIngestModal(true)}>
              ⚡ Ingest Sensor Reading
            </button>
          )}
        </div>
      </div>

      {/* KPI Strip */}
      <div className="kpi-grid">
        <div className="kp" style={{ borderTopColor: '#2563eb' }}>
          <span>Utility Assets</span>
          <b>{sum.total_utilities ?? 0}</b>
          <div className="small muted">Compressors, Generators, Chillers &amp; Boilers</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#059669' }}>
          <span>Active IoT Sensors</span>
          <b>{sum.active_sensors ?? dashSum.total_sensors ?? 0}</b>
          <div className="small muted">{dashSum.healthy_sensors ?? 0} normal &bull; {dashSum.warning_sensors ?? 0} warn</div>
        </div>
        <div className="kp" style={{ borderTopColor: (sum.active_alerts ?? 0) > 0 ? '#dc2626' : '#059669' }}>
          <span>Active Sensor Alerts</span>
          <b style={{ color: (sum.active_alerts ?? 0) > 0 ? '#dc2626' : 'inherit' }}>{sum.active_alerts ?? 0}</b>
          <div className="small muted">{sum.critical_alerts ?? 0} critical threshold breaches</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#0e7490' }}>
          <span>Recent Meter Logs</span>
          <b>{(overview?.meter_readings || []).length}</b>
          <div className="small muted">Energy &amp; utility consumption readings</div>
        </div>
      </div>

      {/* Mode Tabs */}
      <div className="chips" role="tablist" aria-label="Utilities and IoT views" style={{ marginBottom: '2px' }}>
        <button type="button" className="chip" aria-pressed={tab === 'dashboard'} onClick={() => setTab('dashboard')}>
          📡 IoT Telemetry Dashboard (SCR-046)
        </button>
        <button type="button" className="chip" aria-pressed={tab === 'utilities'} onClick={() => setTab('utilities')}>
          🏭 Utility Register &amp; Meters (SCR-043/044)
        </button>
        <button type="button" className="chip" aria-pressed={tab === 'sensors'} onClick={() => setTab('sensors')}>
          🎛️ Sensor Master (SCR-045)
        </button>
        <button type="button" className="chip" aria-pressed={tab === 'alerts'} onClick={() => setTab('alerts')}>
          🚨 Sensor Alerts ({allAlerts.filter((a) => a.status === 'active').length}) (SCR-047)
        </button>
      </div>

      <ErrorNote error={error} />

      {/* TAB 1: IOT DASHBOARD (SCR-046) */}
      {tab === 'dashboard' && (
        <div className="stack" style={{ gap: '14px' }}>
          <div className="tb" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
            <div className="row" style={{ gap: '10px', alignItems: 'center' }}>
              <label htmlFor="sel-sensor" style={{ fontWeight: 600, fontSize: '13px', margin: 0 }}>
                Telemetry Stream:
              </label>
              <select
                id="sel-sensor"
                value={selectedSensorId}
                onChange={(e) => setSelectedSensorId(e.target.value)}
                style={{ minWidth: '280px' }}
              >
                {(sensors || []).map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.sensor_code} — {s.name} ({s.asset_code})
                  </option>
                ))}
              </select>
            </div>
            <button type="button" className="bt" onClick={() => loadDashboard(selectedSensorId)}>
              Refresh Stream
            </button>
          </div>

          {dashLoading && <Loading />}

          {!dashLoading && dashData?.selected_sensor && (
            <div className="card">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '12px', flexWrap: 'wrap', gap: '8px' }}>
                <div>
                  <h2 style={{ margin: 0, fontSize: '15px' }}>
                    {dashData.selected_sensor.sensor_code}: {dashData.selected_sensor.name}
                  </h2>
                  <div className="small muted">
                    Metric: <strong>{dashData.selected_sensor.metric}</strong> ({dashData.selected_sensor.unit}) &bull; Warning:{' '}
                    {dashData.selected_sensor.warning_threshold ?? '—'} &bull; Critical:{' '}
                    {dashData.selected_sensor.critical_threshold ?? '—'}
                  </div>
                </div>
              </div>

              {(dashData.history || []).length === 0 ? (
                <Empty title="No telemetry points yet">Click Ingest Sensor Reading to stream live data.</Empty>
              ) : (
                <div style={{ width: '100%', height: 260 }}>
                  <ResponsiveContainer>
                    <LineChart data={dashData.history} margin={{ top: 10, right: 20, left: 0, bottom: 5 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="var(--grid-stroke-alt)" />
                      <XAxis dataKey="time" tick={{ fontSize: 11 }} />
                      <YAxis tick={{ fontSize: 11 }} />
                      <Tooltip />
                      {dashData.selected_sensor.warning_threshold != null && (
                        <ReferenceLine
                          y={dashData.selected_sensor.warning_threshold}
                          stroke="#d97706"
                          strokeDasharray="4 4"
                          label={{ value: 'Warn', fill: '#b45309', fontSize: 10 }}
                        />
                      )}
                      {dashData.selected_sensor.critical_threshold != null && (
                        <ReferenceLine
                          y={dashData.selected_sensor.critical_threshold}
                          stroke="#dc2626"
                          strokeDasharray="4 4"
                          label={{ value: 'Crit', fill: '#b91c1c', fontSize: 10 }}
                        />
                      )}
                      <Line
                        type="monotone"
                        dataKey="value"
                        stroke="#0f2942"
                        strokeWidth={2.5}
                        dot={{ r: 4 }}
                        activeDot={{ r: 6 }}
                      />
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              )}
            </div>
          )}

          {/* Live Sensor Cards */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: '12px' }}>
            {(sensors || []).map((s) => {
              const sm = STATUS_BADGE[s.last_status] || STATUS_BADGE.normal
              return (
                <div
                  key={s.id}
                  className="card"
                  style={{ cursor: 'pointer', borderTop: `3px solid ${sm.color}` }}
                  onClick={() => setSelectedSensorId(String(s.id))}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <span style={{ fontFamily: 'monospace', fontWeight: 700, fontSize: '12px' }}>{s.sensor_code}</span>
                    <span className="b" style={{ background: sm.bg, color: sm.color, border: `1px solid ${sm.border}`, fontSize: '10.5px' }}>
                      {sm.label}
                    </span>
                  </div>
                  <div style={{ fontWeight: 700, fontSize: '14px', marginTop: '6px' }}>{s.name}</div>
                  <div className="small muted">{s.asset_code} — {s.asset_name}</div>
                  <div style={{ fontSize: '22px', fontWeight: 800, marginTop: '8px', color: sm.color }}>
                    {s.last_value != null ? `${s.last_value} ${s.unit}` : 'No data'}
                  </div>
                  <div className="small muted" style={{ fontSize: '11px', marginTop: '4px' }}>
                    Gateway: {s.gateway_id} &bull; Rule: {s.operator} {s.critical_threshold ?? '—'} {s.unit}
                  </div>
                </div>
              )
            })}
          </div>
        </div>
      )}

      {/* TAB 2: UTILITY REGISTER & METERS (SCR-043 / SCR-044) */}
      {tab === 'utilities' && (
        <div className="stack" style={{ gap: '14px' }}>
          {loading && <Loading />}
          {!loading && (
            <div className="card table-wrap" style={{ padding: 0 }}>
              <table>
                <thead>
                  <tr>
                    <th>Utility Equipment</th>
                    <th>Type</th>
                    <th>Location</th>
                    <th>Status</th>
                    <th>Sensors / Alerts</th>
                    <th>Latest Meter</th>
                  </tr>
                </thead>
                <tbody>
                  {(overview?.utilities || []).map((u) => (
                    <tr key={u.id}>
                      <td>
                        <Link to={`/assets/${u.id}`} style={{ fontWeight: 700 }}>{u.name}</Link>
                        <div className="small muted" style={{ fontFamily: 'monospace' }}>{u.code} &bull; <CriticalityBadge grade={u.criticality} /></div>
                      </td>
                      <td style={{ textTransform: 'capitalize', fontWeight: 600 }}>{u.utility_type}</td>
                      <td>{u.location}</td>
                      <td><StatusBadge status={u.status} /></td>
                      <td>
                        {u.sensor_count} sensor(s)
                        {u.active_alerts > 0 && (
                          <span className="b" style={{ marginLeft: '6px', background: 'var(--tint-red-bg)', color: 'var(--tint-red-text)', fontSize: '10.5px' }}>
                            {u.active_alerts} alert(s)
                          </span>
                        )}
                      </td>
                      <td>
                        {u.latest_meter ? (
                          <div>
                            <strong>{u.latest_meter.reading_value} {u.latest_meter.unit}</strong>
                            <div className="small muted">+{u.latest_meter.delta_consumption} ({u.latest_meter.meter_name})</div>
                          </div>
                        ) : (
                          <span className="small muted">No readings</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          <div className="card table-wrap" style={{ padding: 0 }}>
            <div style={{ padding: '12px 14px', borderBottom: '1px solid var(--bd)', fontWeight: 700, fontSize: '13.5px' }}>
              Recent Utility Meter Logs
            </div>
            <table>
              <thead>
                <tr>
                  <th>Recorded At</th>
                  <th>Equipment</th>
                  <th>Meter</th>
                  <th className="n">Reading</th>
                  <th className="n">Delta</th>
                  <th>By</th>
                </tr>
              </thead>
              <tbody>
                {(overview?.meter_readings || []).map((mr) => (
                  <tr key={mr.id}>
                    <td style={{ fontSize: '12px' }}>{fmtDateTime(mr.recorded_at)}</td>
                    <td><strong>{mr.asset_name}</strong> <span className="small muted">({mr.asset_code})</span></td>
                    <td>{mr.meter_name}</td>
                    <td className="n"><strong>{mr.reading_value} {mr.unit}</strong></td>
                    <td className="n">+{mr.delta_consumption} {mr.unit}</td>
                    <td style={{ fontSize: '12px' }}>{mr.recorded_by}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* TAB 3: SENSOR MASTER (SCR-045) */}
      {tab === 'sensors' && (
        <div className="card table-wrap" style={{ padding: 0 }}>
          <table>
            <thead>
              <tr>
                <th>Sensor Code</th>
                <th>Name &amp; Asset</th>
                <th>Metric</th>
                <th>Warning / Critical</th>
                <th>Gateway</th>
                <th>Last Reading</th>
                <th>Status</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {(sensors || []).map((s) => {
                const sm = STATUS_BADGE[s.last_status] || STATUS_BADGE.normal
                return (
                  <tr key={s.id} style={{ opacity: s.active ? 1 : 0.6 }}>
                    <td style={{ fontFamily: 'monospace', fontWeight: 700 }}>{s.sensor_code}</td>
                    <td>
                      <strong>{s.name}</strong>
                      <div className="small muted">{s.asset_code} — {s.asset_name}</div>
                    </td>
                    <td style={{ textTransform: 'capitalize' }}>{s.metric} ({s.unit})</td>
                    <td style={{ fontSize: '12px' }}>
                      Warn {s.operator} {s.warning_threshold ?? '—'} &bull; Crit {s.operator} {s.critical_threshold ?? '—'}
                    </td>
                    <td style={{ fontFamily: 'monospace', fontSize: '12px' }}>{s.gateway_id}</td>
                    <td><strong>{s.last_value != null ? `${s.last_value} ${s.unit}` : '—'}</strong></td>
                    <td>
                      <span className="b" style={{ background: sm.bg, color: sm.color, border: `1px solid ${sm.border}` }}>
                        {sm.label}
                      </span>
                    </td>
                    <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                      {canEditSensor && (
                        <button
                          type="button"
                          className="bt"
                          style={{ fontSize: '11.5px', padding: '4px 10px' }}
                          onClick={() => setEditingSensor(s)}
                        >
                          Edit Thresholds
                        </button>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}

      {/* TAB 4: SENSOR ALERTS (SCR-047) */}
      {tab === 'alerts' && (
        <div className="stack" style={{ gap: '12px' }}>
          <div className="chips" style={{ marginBottom: 0 }}>
            {[
              ['all', 'All Alerts'],
              ['active', 'Active'],
              ['acknowledged', 'Acknowledged'],
              ['resolved', 'Resolved'],
            ].map(([k, label]) => (
              <button key={k} type="button" className="chip" aria-pressed={alertFilter === k} onClick={() => setAlertFilter(k)}>
                {label}
              </button>
            ))}
          </div>

          {filteredAlerts.length === 0 ? (
            <Empty title="No sensor alerts match your filter">All monitored utility and equipment sensors are within safe operating bounds.</Empty>
          ) : (
            <div className="card table-wrap" style={{ padding: 0 }}>
              <table>
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Severity</th>
                    <th>Sensor &amp; Equipment</th>
                    <th>Alert Detail</th>
                    <th>Status</th>
                    <th>Auto WO</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {filteredAlerts.map((a) => {
                    const am = ALERT_STATUS[a.status] || ALERT_STATUS.active
                    return (
                      <tr key={a.id}>
                        <td style={{ whiteSpace: 'nowrap', fontSize: '12px' }}>{fmtDateTime(a.created_at)}</td>
                        <td>
                          <span className="b" style={{ background: a.severity === 'critical' ? 'var(--tint-red-bg)' : 'var(--tint-amber-bg)', color: a.severity === 'critical' ? 'var(--tint-red-text)' : 'var(--tint-amber-text)', textTransform: 'uppercase', fontSize: '10.5px' }}>
                            {a.severity}
                          </span>
                        </td>
                        <td>
                          <strong>{a.sensor_code || a.metric}</strong>
                          <div className="small muted">{a.asset_code} — {a.asset_name}</div>
                        </td>
                        <td style={{ fontSize: '12.5px' }}>{a.message}</td>
                        <td>
                          <span className="b" style={{ background: am.bg, color: am.color, border: `1px solid ${am.border}`, fontSize: '11px' }}>
                            {am.label}
                          </span>
                        </td>
                        <td>
                          {a.job_id ? (
                            <Link to={`/jobs/${a.job_id}`} style={{ fontFamily: 'monospace', fontWeight: 700 }}>
                              WO #{a.job_id}
                            </Link>
                          ) : (
                            <span className="small muted">—</span>
                          )}
                        </td>
                        <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                          {canActAlert && a.status === 'active' && (
                            <button type="button" className="bt" style={{ fontSize: '11px', padding: '4px 8px', marginRight: '4px' }} onClick={() => handleAlertAction(a.id, 'acknowledge')}>
                              Acknowledge
                            </button>
                          )}
                          {canActAlert && a.status !== 'resolved' && (
                            <button type="button" className="bt p" style={{ fontSize: '11px', padding: '4px 8px' }} onClick={() => handleAlertAction(a.id, 'resolve')}>
                              Resolve
                            </button>
                          )}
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

      {showMeterModal && (
        <MeterModal
          assets={assets || []}
          onClose={() => setShowMeterModal(false)}
          onSaved={() => {
            setShowMeterModal(false)
            reloadAll()
            toast('Utility meter reading recorded.', 'ok')
          }}
        />
      )}

      {showSensorModal && (
        <SensorModal
          assets={assets || []}
          onClose={() => setShowSensorModal(false)}
          onSaved={() => {
            setShowSensorModal(false)
            reloadAll()
            toast('IoT sensor registered.', 'ok')
          }}
        />
      )}

      {editingSensor && (
        <EditSensorModal
          sensor={editingSensor}
          onClose={() => setEditingSensor(null)}
          onSaved={() => {
            setEditingSensor(null)
            reloadAll()
            toast('Sensor thresholds updated.', 'ok')
          }}
        />
      )}

      {showIngestModal && (
        <IngestModal
          sensors={sensors || []}
          onClose={() => setShowIngestModal(false)}
          onSaved={(msg) => {
            setShowIngestModal(false)
            reloadAll()
            toast(msg, 'ok')
          }}
        />
      )}
    </div>
  )
}

function MeterModal({ assets, onClose, onSaved }) {
  const [f, setF] = useState({ asset_id: assets[0]?.id ? String(assets[0].id) : '', meter_name: 'Main kWh Energy Meter', reading_value: '', unit: 'kWh', notes: '' })
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')
  const submit = async (e) => {
    e.preventDefault()
    setSaving(true)
    setErr('')
    try {
      await api.post('/api/utilities/meters', { ...f, asset_id: Number(f.asset_id), reading_value: Number(f.reading_value) })
      onSaved()
    } catch (ex) {
      setErr(ex.message)
    } finally {
      setSaving(false)
    }
  }
  return (
    <Modal title="Log Utility Meter Reading (SCR-044)" onClose={onClose}>
      <form onSubmit={submit} className="stack">
        <ErrorNote error={err} />
        <div className="field">
          <label>Utility Equipment *</label>
          <select required value={f.asset_id} onChange={(e) => setF({ ...f, asset_id: e.target.value })}>
            {assets.map((a) => <option key={a.id} value={a.id}>{a.code} — {a.name}</option>)}
          </select>
        </div>
        <div className="grid2">
          <div className="field"><label>Meter Name *</label><input required value={f.meter_name} onChange={(e) => setF({ ...f, meter_name: e.target.value })} /></div>
          <div className="field"><label>Unit</label><input value={f.unit} onChange={(e) => setF({ ...f, unit: e.target.value })} /></div>
          <div className="field"><label>Meter Reading *</label><input required type="number" step="0.1" value={f.reading_value} onChange={(e) => setF({ ...f, reading_value: e.target.value })} /></div>
          <div className="field"><label>Notes</label><input value={f.notes} onChange={(e) => setF({ ...f, notes: e.target.value })} /></div>
        </div>
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button type="button" className="bt" onClick={onClose}>Cancel</button>
          <button type="submit" className="bt p" disabled={saving}>{saving ? 'Saving…' : 'Save Reading'}</button>
        </div>
      </form>
    </Modal>
  )
}

function SensorModal({ assets, onClose, onSaved }) {
  const [f, setF] = useState({ sensor_code: '', name: '', asset_id: assets[0]?.id ? String(assets[0].id) : '', metric: 'vibration', unit: 'mm/s', operator: '>=', warning_threshold: '4.5', critical_threshold: '7.1', gateway_id: 'GW-PLANT-A-01' })
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')
  const submit = async (e) => {
    e.preventDefault()
    setSaving(true)
    setErr('')
    try {
      await api.post('/api/iot/sensors', {
        ...f,
        asset_id: Number(f.asset_id),
        warning_threshold: f.warning_threshold ? Number(f.warning_threshold) : null,
        critical_threshold: f.critical_threshold ? Number(f.critical_threshold) : null,
      })
      onSaved()
    } catch (ex) {
      setErr(ex.message)
    } finally {
      setSaving(false)
    }
  }
  return (
    <Modal title="Register IoT Sensor (SCR-045)" onClose={onClose}>
      <form onSubmit={submit} className="stack">
        <ErrorNote error={err} />
        <div className="grid2">
          <div className="field"><label>Sensor Code *</label><input required placeholder="e.g. SNS-BOIL-PRS" value={f.sensor_code} onChange={(e) => setF({ ...f, sensor_code: e.target.value })} /></div>
          <div className="field"><label>Sensor Name *</label><input required placeholder="e.g. Boiler Steam Pressure" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></div>
          <div className="field">
            <label>Equipment *</label>
            <select required value={f.asset_id} onChange={(e) => setF({ ...f, asset_id: e.target.value })}>
              {assets.map((a) => <option key={a.id} value={a.id}>{a.code} — {a.name}</option>)}
            </select>
          </div>
          <div className="field"><label>Gateway ID</label><input value={f.gateway_id} onChange={(e) => setF({ ...f, gateway_id: e.target.value })} /></div>
          <div className="field">
            <label>Metric</label>
            <select value={f.metric} onChange={(e) => setF({ ...f, metric: e.target.value })}>
              <option value="vibration">Vibration</option>
              <option value="temperature">Temperature</option>
              <option value="oil_pressure">Oil Pressure</option>
              <option value="pressure">Steam / Air Pressure</option>
              <option value="power_kw">Power (kW)</option>
            </select>
          </div>
          <div className="field"><label>Unit</label><input value={f.unit} onChange={(e) => setF({ ...f, unit: e.target.value })} /></div>
          <div className="field">
            <label>Rule Operator</label>
            <select value={f.operator} onChange={(e) => setF({ ...f, operator: e.target.value })}>
              <option value=">=">&gt;= (High Breach)</option>
              <option value="<=">&lt;= (Low Drop Breach)</option>
            </select>
          </div>
          <div className="field"><label>Warning Threshold</label><input type="number" step="0.1" value={f.warning_threshold} onChange={(e) => setF({ ...f, warning_threshold: e.target.value })} /></div>
          <div className="field"><label>Critical Threshold</label><input type="number" step="0.1" value={f.critical_threshold} onChange={(e) => setF({ ...f, critical_threshold: e.target.value })} /></div>
        </div>
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button type="button" className="bt" onClick={onClose}>Cancel</button>
          <button type="submit" className="bt p" disabled={saving}>{saving ? 'Saving…' : 'Register Sensor'}</button>
        </div>
      </form>
    </Modal>
  )
}

function IngestModal({ sensors, onClose, onSaved }) {
  const [code, setCode] = useState(sensors[0]?.sensor_code || '')
  const [val, setVal] = useState('')
  const [notes, setNotes] = useState('')
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')
  const submit = async (e) => {
    e.preventDefault()
    setSaving(true)
    setErr('')
    try {
      const res = await api.post('/api/iot/ingest', { sensor_code: code, value: Number(val), notes })
      const woInfo = res.auto_wo_number ? ` Auto-created ${res.auto_wo_number}!` : ''
      onSaved(`Ingested ${res.sensor_code}=${res.value} (${res.status}).${woInfo}`)
    } catch (ex) {
      setErr(ex.message)
    } finally {
      setSaving(false)
    }
  }
  return (
    <Modal title="Ingest IoT Gateway Reading (SCR-046)" onClose={onClose}>
      <form onSubmit={submit} className="stack">
        <ErrorNote error={err} />
        <div className="field">
          <label>IoT Sensor *</label>
          <select required value={code} onChange={(e) => setCode(e.target.value)}>
            {sensors.map((s) => <option key={s.id} value={s.sensor_code}>{s.sensor_code} — {s.name} ({s.unit})</option>)}
          </select>
        </div>
        <div className="grid2">
          <div className="field"><label>Measured Value *</label><input required type="number" step="0.1" value={val} onChange={(e) => setVal(e.target.value)} autoFocus /></div>
          <div className="field"><label>Gateway Note</label><input placeholder="e.g. Peak shift load" value={notes} onChange={(e) => setNotes(e.target.value)} /></div>
        </div>
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button type="button" className="bt" onClick={onClose}>Cancel</button>
          <button type="submit" className="bt p" disabled={saving}>{saving ? 'Streaming…' : 'Send Telemetry'}</button>
        </div>
      </form>
    </Modal>
  )
}

function EditSensorModal({ sensor, onClose, onSaved }) {
  const [operator, setOperator] = useState(sensor.operator || '>=')
  const [warnTh, setWarnTh] = useState(sensor.warning_threshold != null ? String(sensor.warning_threshold) : '')
  const [critTh, setCritTh] = useState(sensor.critical_threshold != null ? String(sensor.critical_threshold) : '')
  const [gatewayId, setGatewayId] = useState(sensor.gateway_id || '')
  const [active, setActive] = useState(Boolean(sensor.active))
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  const submit = async (e) => {
    e.preventDefault()
    setSaving(true)
    setErr('')
    try {
      await api.put(`/api/iot/sensors/${sensor.id}`, {
        operator,
        warning_threshold: warnTh !== '' ? Number(warnTh) : null,
        critical_threshold: critTh !== '' ? Number(critTh) : null,
        gateway_id: gatewayId,
        active,
      })
      onSaved()
    } catch (ex) {
      setErr(ex.message || 'Failed to update sensor thresholds')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title={`Edit Thresholds: ${sensor.sensor_code}`} onClose={onClose}>
      <form onSubmit={submit} className="stack">
        <ErrorNote error={err} />
        <div className="small muted">
          {sensor.name} &bull; {sensor.asset_code} ({sensor.metric} in {sensor.unit})
        </div>
        <div className="grid2">
          <div className="field">
            <label>Rule Operator</label>
            <select value={operator} onChange={(e) => setOperator(e.target.value)}>
              <option value=">=">&gt;= (High Breach)</option>
              <option value="<=">&lt;= (Low Drop Breach)</option>
            </select>
          </div>
          <div className="field">
            <label>Gateway ID</label>
            <input type="text" value={gatewayId} onChange={(e) => setGatewayId(e.target.value)} />
          </div>
          <div className="field">
            <label>Warning Threshold ({sensor.unit})</label>
            <input type="number" step="0.1" value={warnTh} onChange={(e) => setWarnTh(e.target.value)} />
          </div>
          <div className="field">
            <label>Critical Threshold ({sensor.unit})</label>
            <input type="number" step="0.1" value={critTh} onChange={(e) => setCritTh(e.target.value)} />
          </div>
        </div>
        <label style={{ display: 'flex', alignItems: 'center', gap: '8px', cursor: 'pointer', margin: 0 }}>
          <input type="checkbox" checked={active} onChange={(e) => setActive(e.target.checked)} style={{ width: 'auto' }} />
          <strong>Sensor Active</strong>
        </label>
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button type="button" className="bt" onClick={onClose}>Cancel</button>
          <button type="submit" className="bt p" disabled={saving}>{saving ? 'Saving…' : 'Save Thresholds'}</button>
        </div>
      </form>
    </Modal>
  )
}
