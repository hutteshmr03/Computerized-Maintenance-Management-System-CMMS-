import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../auth.jsx'
import {
  DinTypeBadge,
  Empty,
  ErrorNote,
  Loading,
  Modal,
  PaginationBar,
  StatusBadge,
  fmtDate,
  fmtDateTime,
  useLoad,
  useToast,
} from '../ui.jsx'

const PAGE_SIZE = 100

const TRIGGER_META = {
  calendar: { label: 'Calendar', icon: '📅', bg: 'var(--tint-blue-bg)', color: 'var(--tint-blue-text)', border: 'var(--tint-blue-border)' },
  running_hours: { label: 'Running Hours', icon: '⏱️', bg: 'var(--tint-violet-bg)', color: 'var(--tint-violet-text)', border: 'var(--tint-violet-border)' },
  condition: { label: 'Condition', icon: '📡', bg: 'var(--tint-amber-bg)', color: 'var(--tint-amber-text)', border: 'var(--tint-amber-border)' },
  event: { label: 'Event', icon: '⚡', bg: 'var(--tint-cyan-bg)', color: 'var(--tint-cyan-text)', border: 'var(--tint-cyan-border)' },
}

const FREQ_PRESETS = {
  daily: { label: 'Daily (Every 1 day)', days: 1 },
  weekly: { label: 'Weekly (Every 7 days)', days: 7 },
  monthly: { label: 'Monthly (Every 30 days)', days: 30 },
  quarterly: { label: 'Quarterly (Every 90 days)', days: 90 },
  yearly: { label: 'Yearly (Every 365 days)', days: 365 },
  custom: { label: 'Custom Days', days: 14 },
}

const EVENT_PRESETS = [
  { value: 'post_breakdown', label: 'Post-Breakdown (After repair closed)' },
  { value: 'after_shift', label: 'End of Production Shift' },
  { value: 'changeover', label: 'Product Line Changeover' },
  { value: 'shutdown', label: 'Planned Plant Shutdown' },
]

function currentMonthStr() {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
}

function shiftMonth(monthStr, delta) {
  const [y, m] = monthStr.split('-').map(Number)
  const d = new Date(y, m - 1 + delta, 1)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
}

export default function Plans() {
  const { can } = useAuth()
  const toast = useToast()
  const canManage = can('plan.manage')
  const canLogReading = can('reading.log') || canManage

  const [tab, setTab] = useState('list') // list | calendar | history
  const [filterTrigger, setFilterTrigger] = useState('')
  const [filterStatus, setFilterStatus] = useState('all') // all | active | overdue | paused
  const [searchTerm, setSearchTerm] = useState('')
  const [page, setPage] = useState(0)

  const planQuery = useMemo(() => {
    const p = new URLSearchParams()
    if (filterTrigger) p.set('trigger_type', filterTrigger)
    if (filterStatus && filterStatus !== 'all') p.set('status', filterStatus)
    if (searchTerm.trim()) p.set('q', searchTerm.trim())
    const qs = p.toString()
    return qs ? `/api/plans?${qs}` : '/api/plans'
  }, [filterTrigger, filterStatus, searchTerm])

  const { data: plansPage, loading, error, reload: reloadPlans } = useLoad(
    () => api.getPage(planQuery, { limit: PAGE_SIZE, offset: page * PAGE_SIZE }),
    [planQuery, page],
  )
  const { data: planSummary, reload: reloadSummary } = useLoad(() => api.get('/api/plans/summary'), [])
  const reload = () => {
    reloadPlans()
    reloadSummary()
  }
  const plans = plansPage?.items
  const totalPlans = plansPage?.total ?? (plans?.length || 0)
  const { data: assets, reload: reloadAssets } = useLoad(() => api.getAll('/api/assets'))

  const [showPlanModal, setShowPlanModal] = useState(false)
  const [editingPlan, setEditingPlan] = useState(null)
  const [detailPlan, setDetailPlan] = useState(null)
  const [showRuntimeModal, setShowRuntimeModal] = useState(false)

  const [triggeringId, setTriggeringId] = useState(null)
  const [evaluating, setEvaluating] = useState(false)

  // SCR-024 Calendar state
  const [calMonth, setCalMonth] = useState(currentMonthStr)
  const [calData, setCalData] = useState(null)
  const [calLoading, setCalLoading] = useState(false)

  // SCR-025 / URS-023 Equipment history state
  const [historyAssetId, setHistoryAssetId] = useState('')
  const [assetHistory, setAssetHistory] = useState(null)
  const [historyLoading, setHistoryLoading] = useState(false)

  const loadCalendar = async (monthStr = calMonth) => {
    setCalLoading(true)
    try {
      const res = await api.get(`/api/plans/calendar?month=${monthStr}`)
      setCalData(res)
    } catch (err) {
      toast(err.message || 'Failed to load PM calendar', 'bad')
    } finally {
      setCalLoading(false)
    }
  }

  useEffect(() => {
    if (tab === 'calendar') {
      loadCalendar(calMonth)
    }
  }, [tab, calMonth])

  useEffect(() => {
    if (tab === 'history' && !historyAssetId && assets?.length) {
      setHistoryAssetId(String(assets[0].id))
    }
  }, [tab, assets, historyAssetId])

  useEffect(() => {
    if (tab === 'history' && historyAssetId) {
      setHistoryLoading(true)
      api
        .get(`/api/assets/${historyAssetId}/pm-history`)
        .then(setAssetHistory)
        .catch((err) => toast(err.message || 'Failed to load equipment PM history', 'bad'))
        .finally(() => setHistoryLoading(false))
    }
  }, [tab, historyAssetId])

  const handleEvaluateEngine = async (eventName = null) => {
    setEvaluating(true)
    try {
      const res = await api.post('/api/plans/evaluate-triggers', {
        event_trigger: eventName,
        include_escalation: true,
      })
      const genCount = res.generated_wos?.length || 0
      const escCount = res.escalated_pms?.length || 0
      toast(
        `PM Engine checked ${res.checked_plans} plans: ${genCount} WO(s) generated, ${escCount} overdue PM(s) escalated.`,
        genCount > 0 ? 'ok' : undefined
      )
      reload()
      if (tab === 'calendar') loadCalendar(calMonth)
    } catch (err) {
      toast(err.message || 'Failed to run PM engine', 'bad')
    } finally {
      setEvaluating(false)
    }
  }

  const handleTrigger = async (plan) => {
    setTriggeringId(plan.id)
    try {
      const res = await api.post(`/api/plans/${plan.id}/trigger`)
      toast(`Generated Work Order ${res.wo_number || '#' + res.id} from ${plan.code}`, 'ok')
      reload()
      if (tab === 'calendar') loadCalendar(calMonth)
    } catch (err) {
      toast(err.message, 'bad')
    } finally {
      setTriggeringId(null)
    }
  }

  const allPlans = plans || []
  const totalRegistered = planSummary?.total ?? totalPlans
  const activeCount = planSummary?.active ?? allPlans.filter((p) => p.active).length
  const overdueCount = planSummary?.overdue ?? allPlans.filter((p) => p.is_overdue).length
  const openWoCount = planSummary?.open_wos ?? allPlans.filter((p) => Boolean(p.open_wo_id)).length
  const triggerCounts = planSummary?.trigger_counts || {
    calendar: allPlans.filter((p) => p.trigger_type === 'calendar').length,
    running_hours: allPlans.filter((p) => p.trigger_type === 'running_hours').length,
    condition: allPlans.filter((p) => p.trigger_type === 'condition').length,
    event: allPlans.filter((p) => p.trigger_type === 'event').length,
  }

  const filteredPlans = allPlans.filter((p) => {
    const q = searchTerm.trim().toLowerCase()
    const matchesSearch =
      !q ||
      p.code?.toLowerCase().includes(q) ||
      p.title?.toLowerCase().includes(q) ||
      p.asset?.name?.toLowerCase().includes(q) ||
      p.asset?.code?.toLowerCase().includes(q)
    const matchesTrigger = !filterTrigger || p.trigger_type === filterTrigger
    const matchesStatus =
      filterStatus === 'all' ||
      (filterStatus === 'active' && p.active) ||
      (filterStatus === 'paused' && !p.active) ||
      (filterStatus === 'overdue' && p.is_overdue)
    return matchesSearch && matchesTrigger && matchesStatus
  })

  return (
    <div className="stack" style={{ maxWidth: '100%' }}>
      {/* Header */}
      <div className="row" style={{ justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '12px' }}>
        <div>
          <h1 style={{ margin: 0, fontSize: '1.5rem', fontWeight: 700 }}>
            4-Trigger Preventive Maintenance Engine (DIN 31051)
          </h1>
          <p className="muted" style={{ margin: '4px 0 0 0', fontSize: '12.5px' }}>
            Calendar, Running Hours, Condition Thresholds &amp; Event triggers with PM Calendar, Checklists &amp; Overdue Escalation (SCR-022 to SCR-025).
          </p>
        </div>

        <div className="row" style={{ gap: '8px', flexWrap: 'wrap' }}>
          {canLogReading && (
            <button type="button" className="bt" onClick={() => setShowRuntimeModal(true)}>
              ⏱️ Update Runtime Hours
            </button>
          )}
          {canManage && (
            <button
              type="button"
              className="bt"
              disabled={evaluating}
              onClick={() => handleEvaluateEngine()}
              title="Evaluate due dates, running hours & condition rules across all plans and escalate missed PMs"
            >
              {evaluating ? 'Evaluating…' : '⚙️ Run 4-Trigger Engine'}
            </button>
          )}
          {canManage && (
            <button
              type="button"
              className="bt p"
              style={{ fontWeight: 600 }}
              onClick={() => {
                setEditingPlan(null)
                setShowPlanModal(true)
              }}
            >
              + New PM Plan
            </button>
          )}
        </div>
      </div>

      {/* KPI Summary Strip */}
      <div className="kpi-grid">
        <div className="kp" style={{ borderTopColor: '#2563eb' }}>
          <span>Active PM Plans</span>
          <b>{activeCount}</b>
          <div className="small muted">{totalRegistered} total registered schedules</div>
        </div>
        <div className="kp" style={{ borderTopColor: overdueCount > 0 ? '#dc2626' : '#059669' }}>
          <span>Overdue / Escalation Watch</span>
          <b style={{ color: overdueCount > 0 ? '#dc2626' : 'inherit' }}>{overdueCount}</b>
          <div className="small muted">Missed PMs auto-escalate (URS-021)</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#d97706' }}>
          <span>Active PM Work Orders</span>
          <b>{openWoCount}</b>
          <div className="small muted">Triggered &amp; currently in progress</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#7c3aed' }}>
          <span>4-Trigger Mix</span>
          <b style={{ fontSize: '14px', lineHeight: 1.5 }}>
            📅 {triggerCounts.calendar} &bull; ⏱️ {triggerCounts.running_hours} &bull; 📡 {triggerCounts.condition} &bull; ⚡ {triggerCounts.event}
          </b>
          <div className="small muted">Cal / Hours / Cond / Event</div>
        </div>
      </div>

      {/* Mode Tabs */}
      <div className="chips" role="tablist" aria-label="PM views" style={{ marginBottom: '2px' }}>
        <button type="button" className="chip" aria-pressed={tab === 'list'} onClick={() => setTab('list')}>
          📋 PM Plan List (SCR-022)
        </button>
        <button type="button" className="chip" aria-pressed={tab === 'calendar'} onClick={() => setTab('calendar')}>
          📅 PM Calendar (SCR-024)
        </button>
        <button type="button" className="chip" aria-pressed={tab === 'history'} onClick={() => setTab('history')}>
          ✅ Equipment Checklists &amp; History (SCR-025)
        </button>
      </div>

      <ErrorNote error={error} />

      {/* TAB 1: PM PLAN LIST (SCR-022) */}
      {tab === 'list' && (
        <>
          <div className="tb" style={{ justifyContent: 'space-between', alignItems: 'center', gap: '10px' }}>
            <div className="chips" style={{ marginBottom: 0 }}>
              {[
                ['all', 'All'],
                ['active', 'Active'],
                ['overdue', 'Overdue'],
                ['paused', 'Paused'],
              ].map(([k, label]) => (
                <button
                  key={k}
                  type="button"
                  className="chip"
                  aria-pressed={filterStatus === k}
                  onClick={() => setFilterStatus(k)}
                >
                  {label}
                </button>
              ))}
            </div>

            <div className="row" style={{ gap: '8px', flexWrap: 'wrap' }}>
              <select
                value={filterTrigger}
                onChange={(e) => { setFilterTrigger(e.target.value); setPage(0) }}
                style={{ width: 'auto', maxWidth: '190px' }}
              >
                <option value="">All Trigger Types</option>
                <option value="calendar">Calendar Interval</option>
                <option value="running_hours">Running Hours</option>
                <option value="condition">Condition Threshold</option>
                <option value="event">Event-Driven</option>
              </select>
              <input
                type="search"
                placeholder="Search code, title, machine..."
                value={searchTerm}
                onChange={(e) => { setSearchTerm(e.target.value); setPage(0) }}
                style={{ minWidth: '220px', maxWidth: '280px' }}
              />
            </div>
          </div>

          {loading && <Loading />}

          {!loading && (
            filteredPlans.length === 0 ? (
              <Empty title="No maintenance plans match your filter">
                Adjust filters or click + New PM Plan to configure a trigger rule.
              </Empty>
            ) : (
              <div className="card table-wrap" style={{ padding: 0 }}>
                <table style={{ width: '100%', borderCollapse: 'collapse' }}>
                  <thead>
                    <tr>
                      <th style={{ padding: '11px 14px' }}>Plan Code</th>
                      <th style={{ padding: '11px 14px' }}>Target Equipment</th>
                      <th style={{ padding: '11px 14px' }}>DIN Activity &amp; Title</th>
                      <th style={{ padding: '11px 14px' }}>4-Trigger Rule</th>
                      <th style={{ padding: '11px 14px' }}>Schedule / Status</th>
                      <th style={{ padding: '11px 14px' }}>Assigned</th>
                      <th style={{ padding: '11px 14px', textAlign: 'right' }}>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredPlans.map((p) => {
                      const tmeta = TRIGGER_META[p.trigger_type] || TRIGGER_META.calendar
                      const hrPct =
                        p.trigger_type === 'running_hours' && p.interval_hours > 0
                          ? Math.min(100, Math.round((p.hours_since_last / p.interval_hours) * 100))
                          : 0
                      return (
                        <tr key={p.id} style={{ opacity: p.active ? 1 : 0.65 }}>
                          <td style={{ padding: '10px 14px', whiteSpace: 'nowrap' }}>
                            <span style={{ fontFamily: 'monospace', fontWeight: 700, fontSize: '13px' }}>{p.code}</span>
                            <div style={{ marginTop: '4px', display: 'flex', gap: '4px', flexWrap: 'wrap' }}>
                              {!p.active && (
                                <span className="b" style={{ background: 'var(--surface-soft)', color: 'var(--mu)', fontSize: '10px' }}>
                                  Paused
                                </span>
                              )}
                              {p.loto_required && (
                                <span className="b" style={{ background: 'var(--tint-red-bg)', color: 'var(--tint-red-text)', border: '1px solid var(--tint-red-border)', fontSize: '10px' }}>
                                  LOTO Req
                                </span>
                              )}
                            </div>
                          </td>

                          <td style={{ padding: '10px 14px', minWidth: '170px' }}>
                            <Link to={`/assets/${p.asset?.id}`} style={{ fontWeight: 600, textDecoration: 'none', color: 'var(--tx)' }}>
                              {p.asset?.name}
                            </Link>
                            <div className="small muted" style={{ fontSize: '11px', marginTop: '2px' }}>
                              {p.asset?.code} &bull; {p.asset?.location} &bull; {p.asset?.running_hours || 0}h
                            </div>
                          </td>

                          <td style={{ padding: '10px 14px', minWidth: '200px', maxWidth: '270px', whiteSpace: 'normal' }}>
                            <DinTypeBadge type={p.din_type} />
                            <div style={{ marginTop: '4px', fontWeight: 600, fontSize: '13px', lineHeight: 1.35 }}>
                              {p.title}
                            </div>
                            <div className="small muted" style={{ fontSize: '11px', marginTop: '2px' }}>
                              {p.checklist_template?.length || 0} checklist step(s) &bull; {p.estimated_hours}h est.
                            </div>
                          </td>

                          <td style={{ padding: '10px 14px', minWidth: '185px' }}>
                            <span
                              className="b"
                              style={{
                                background: tmeta.bg,
                                color: tmeta.color,
                                border: `1px solid ${tmeta.border}`,
                                fontSize: '11px',
                              }}
                            >
                              {tmeta.icon} {tmeta.label}
                            </span>
                            <div className="small muted" style={{ marginTop: '4px', fontSize: '11.5px' }}>
                              {p.trigger_type === 'calendar' &&
                                `${(p.frequency_preset || 'monthly').toUpperCase()} (Every ${p.interval_days}d)`}
                              {p.trigger_type === 'running_hours' && (
                                <>
                                  <div>Every {p.interval_hours}h ({p.hours_since_last}h elapsed)</div>
                                  <div style={{ width: '120px', height: '5px', background: 'var(--track-bg)', borderRadius: '3px', marginTop: '3px', overflow: 'hidden' }}>
                                    <div style={{ width: `${hrPct}%`, height: '100%', background: hrPct >= 100 ? '#dc2626' : '#7c3aed' }} />
                                  </div>
                                </>
                              )}
                              {p.trigger_type === 'condition' &&
                                `${p.condition_metric} ${p.condition_operator || '>='} ${p.condition_threshold}`}
                              {p.trigger_type === 'event' && `On: ${p.event_trigger || 'Manual event'}`}
                            </div>
                          </td>

                          <td style={{ padding: '10px 14px', whiteSpace: 'nowrap' }}>
                            {p.trigger_type === 'calendar' ? (
                              <div style={{ color: p.is_overdue ? 'var(--tint-red-text)' : 'inherit', fontWeight: p.is_overdue ? 700 : 500, fontSize: '12.5px' }}>
                                {p.next_due_date ? fmtDate(p.next_due_date) : '—'}
                              </div>
                            ) : (
                              <div className="small muted">Auto-monitored</div>
                            )}
                            {p.is_overdue && (
                              <span className="b" style={{ marginTop: '3px', background: 'var(--tint-red-bg)', color: 'var(--tint-red-text)', border: '1px solid var(--tint-red-border)', fontSize: '10.5px' }}>
                                ⚠ {p.days_overdue}d Overdue {p.escalation_count > 0 ? `(Esc ×${p.escalation_count})` : ''}
                              </span>
                            )}
                            {p.open_wo_id && (
                              <div style={{ marginTop: '3px' }}>
                                <Link to={`/jobs/${p.open_wo_id}`} className="b" style={{ background: 'var(--tint-green-bg)', color: 'var(--tint-green-text)', border: '1px solid var(--tint-green-border)', fontSize: '10.5px', textDecoration: 'none' }}>
                                  Open: {p.open_wo_number}
                                </Link>
                              </div>
                            )}
                          </td>

                          <td style={{ padding: '10px 14px', fontSize: '12.5px' }}>
                            {p.assigned_to_name ? `👤 ${p.assigned_to_name}` : <span className="muted">Unassigned</span>}
                          </td>

                          <td style={{ padding: '10px 14px', textAlign: 'right', whiteSpace: 'nowrap' }}>
                            <div className="row" style={{ gap: '6px', justifyContent: 'flex-end' }}>
                              <button
                                type="button"
                                className="bt"
                                style={{ fontSize: '11.5px', padding: '5px 10px' }}
                                onClick={() => setDetailPlan(p)}
                              >
                                Checklists &amp; History
                              </button>
                              {canManage && (
                                <button
                                  type="button"
                                  className="bt"
                                  style={{ fontSize: '11.5px', padding: '5px 10px' }}
                                  onClick={() => {
                                    setEditingPlan(p)
                                    setShowPlanModal(true)
                                  }}
                                >
                                  Edit
                                </button>
                              )}
                              {can('job.create') && (
                                <button
                                  type="button"
                                  className="bt p"
                                  style={{ fontSize: '11.5px', padding: '5px 10px' }}
                                  disabled={triggeringId === p.id}
                                  onClick={() => handleTrigger(p)}
                                >
                                  {triggeringId === p.id ? 'Generating…' : '⚡ Trigger WO'}
                                </button>
                              )}
                            </div>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )
          )}
          <PaginationBar page={page} pageSize={PAGE_SIZE} total={totalPlans} onPageChange={setPage} itemLabel="plans" />
        </>
      )}

      {/* TAB 2: PM CALENDAR (SCR-024) */}
      {tab === 'calendar' && (
        <PMCalendarView
          monthStr={calMonth}
          setMonthStr={setCalMonth}
          calData={calData}
          loading={calLoading}
          onRefresh={() => loadCalendar(calMonth)}
        />
      )}

      {/* TAB 3: EQUIPMENT PM HISTORY & COMPLIANCE (SCR-025 / URS-023) */}
      {tab === 'history' && (
        <div className="stack" style={{ gap: '14px' }}>
          <div className="tb" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
            <div className="row" style={{ gap: '10px', alignItems: 'center' }}>
              <label htmlFor="hist-asset" style={{ fontWeight: 600, fontSize: '13px', margin: 0 }}>
                Select Equipment (URS-023):
              </label>
              <select
                id="hist-asset"
                value={historyAssetId}
                onChange={(e) => setHistoryAssetId(e.target.value)}
                style={{ minWidth: '260px' }}
              >
                {(assets || []).map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.code} — {a.name}
                  </option>
                ))}
              </select>
            </div>
            {assetHistory && (
              <div className="row" style={{ gap: '12px', fontSize: '13px' }}>
                <span>Runtime Counter: <strong>{assetHistory.running_hours}h</strong></span>
                <span>Completed PMs: <strong>{assetHistory.completed_pm_wos}/{assetHistory.total_pm_wos}</strong></span>
                <span className="b" style={{ background: 'var(--tint-green-bg)', color: 'var(--tint-green-text)', border: '1px solid var(--tint-green-border)' }}>
                  Compliance: {assetHistory.compliance_pct}%
                </span>
              </div>
            )}
          </div>

          {historyLoading && <Loading />}
          {!historyLoading && assetHistory && (
            assetHistory.items.length === 0 ? (
              <Empty title="No PM work orders logged for this equipment yet">
                Trigger a maintenance plan or run the 4-Trigger Engine to generate scheduled work orders.
              </Empty>
            ) : (
              <div className="card table-wrap" style={{ padding: 0 }}>
                <table style={{ width: '100%', borderCollapse: 'collapse' }}>
                  <thead>
                    <tr>
                      <th style={{ padding: '11px 14px' }}>WO #</th>
                      <th style={{ padding: '11px 14px' }}>PM Task</th>
                      <th style={{ padding: '11px 14px' }}>Due Date</th>
                      <th style={{ padding: '11px 14px' }}>Completed</th>
                      <th style={{ padding: '11px 14px' }}>Checklist Progress</th>
                      <th style={{ padding: '11px 14px' }}>Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {assetHistory.items.map((h) => (
                      <tr key={h.id}>
                        <td style={{ padding: '10px 14px' }}>
                          <Link to={`/jobs/${h.id}`} style={{ fontFamily: 'monospace', fontWeight: 700 }}>
                            {h.wo_number || `WO-${h.id}`}
                          </Link>
                        </td>
                        <td style={{ padding: '10px 14px', fontWeight: 500 }}>{h.title}</td>
                        <td style={{ padding: '10px 14px' }}>{h.due_date ? fmtDate(h.due_date) : '—'}</td>
                        <td style={{ padding: '10px 14px' }}>{h.completed_at ? fmtDateTime(h.completed_at) : '—'}</td>
                        <td style={{ padding: '10px 14px' }}>
                          <strong>{h.checklist_done}/{h.checklist_total}</strong> steps checked
                        </td>
                        <td style={{ padding: '10px 14px' }}>
                          <StatusBadge status={h.status} />
                          {h.on_time === false && (
                            <span className="b" style={{ marginLeft: '6px', background: 'var(--tint-red-bg)', color: 'var(--tint-red-text)', fontSize: '10.5px' }}>
                              Late
                            </span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )
          )}
        </div>
      )}

      {/* CREATE / EDIT PM PLAN MODAL (SCR-023) */}
      {showPlanModal && (
        <PlanFormModal
          plan={editingPlan}
          assets={assets || []}
          onClose={() => {
            setShowPlanModal(false)
            setEditingPlan(null)
          }}
          onSaved={() => {
            setShowPlanModal(false)
            setEditingPlan(null)
            reload()
            toast(editingPlan ? 'PM plan updated.' : 'PM plan created.', 'ok')
          }}
        />
      )}

      {/* PLAN CHECKLIST & EXECUTION HISTORY MODAL (SCR-025) */}
      {detailPlan && (
        <PlanDetailModal
          plan={detailPlan}
          canManage={canManage}
          onClose={() => setDetailPlan(null)}
          onUpdated={() => {
            reload()
          }}
        />
      )}

      {/* UPDATE RUNTIME HOURS MODAL */}
      {showRuntimeModal && (
        <RuntimeHoursModal
          assets={assets || []}
          onClose={() => setShowRuntimeModal(false)}
          onSaved={(msg) => {
            setShowRuntimeModal(false)
            if (msg) {
              reload()
              reloadAssets()
              toast(msg, 'ok')
            }
          }}
        />
      )}
    </div>
  )
}

/* ----------------------------------------------------
   SCR-024: MONTHLY PM CALENDAR VIEW
---------------------------------------------------- */
function PMCalendarView({ monthStr, setMonthStr, calData, loading }) {
  const calendarDays = useMemo(() => {
    const [y, m] = monthStr.split('-').map(Number)
    const first = new Date(y, m - 1, 1)
    const last = new Date(y, m, 0)
    const startWeekday = first.getDay() // 0=Sun
    const cells = []
    for (let i = 0; i < startWeekday; i++) cells.push(null)
    for (let d = 1; d <= last.getDate(); d++) {
      const iso = `${y}-${String(m).padStart(2, '0')}-${String(d).padStart(2, '0')}`
      cells.push({ day: d, iso })
    }
    return cells
  }, [monthStr])

  const eventsByDate = useMemo(() => {
    const map = {}
    for (const ev of calData?.events || []) {
      if (!map[ev.date]) map[ev.date] = []
      map[ev.date].push(ev)
    }
    return map
  }, [calData])

  const overdueEvents = (calData?.events || []).filter((e) => e.is_overdue)

  return (
    <div className="stack" style={{ gap: '12px' }}>
      <div className="tb" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
        <div className="row" style={{ gap: '8px', alignItems: 'center' }}>
          <button type="button" className="bt" onClick={() => setMonthStr(shiftMonth(monthStr, -1))}>
            ← Prev
          </button>
          <input
            type="month"
            value={monthStr}
            onChange={(e) => e.target.value && setMonthStr(e.target.value)}
            style={{ width: 'auto' }}
          />
          <button type="button" className="bt" onClick={() => setMonthStr(shiftMonth(monthStr, 1))}>
            Next →
          </button>
        </div>

        {calData?.summary && (
          <div className="row" style={{ gap: '10px', fontSize: '12.5px' }}>
            <span className="b" style={{ background: 'var(--tint-blue-bg)', color: 'var(--tint-blue-text)' }}>
              Upcoming: {calData.summary.upcoming_count}
            </span>
            <span className="b" style={{ background: 'var(--tint-red-bg)', color: 'var(--tint-red-text)' }}>
              Overdue: {calData.summary.overdue_count}
            </span>
            <span className="b" style={{ background: 'var(--tint-green-bg)', color: 'var(--tint-green-text)' }}>
              Completed: {calData.summary.completed_count}
            </span>
          </div>
        )}
      </div>

      {overdueEvents.length > 0 && (
        <div className="card" style={{ background: 'var(--tint-red-bg)', borderColor: 'var(--tint-red-border)', padding: '10px 14px' }}>
          <div style={{ fontWeight: 700, color: 'var(--tint-red-text)', fontSize: '13px', marginBottom: '4px' }}>
            ⚠ Overdue Preventive Maintenance Alerts ({overdueEvents.length})
          </div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px', fontSize: '12px' }}>
            {overdueEvents.slice(0, 6).map((ev) => (
              <span key={`${ev.kind}-${ev.id}`} className="b" style={{ background: 'var(--card)', color: 'var(--tint-red-text)', border: '1px solid var(--tint-red-border-strong)' }}>
                {ev.date}: {ev.asset_code} — {ev.title}
              </span>
            ))}
          </div>
        </div>
      )}

      {loading && <Loading />}

      {!loading && (
        <div className="card" style={{ padding: '12px', overflowX: 'auto' }}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(7, minmax(115px, 1fr))', gap: '6px' }}>
            {['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'].map((wd) => (
              <div key={wd} style={{ fontWeight: 700, fontSize: '11.5px', color: 'var(--mu)', textAlign: 'center', paddingBottom: '6px' }}>
                {wd}
              </div>
            ))}
            {calendarDays.map((cell, idx) => {
              if (!cell) {
                return <div key={`blank-${idx}`} style={{ minHeight: '86px', background: 'var(--subtle)', borderRadius: '6px' }} />
              }
              const dayEvents = eventsByDate[cell.iso] || []
              const isToday = cell.iso === new Date().toISOString().slice(0, 10)
              return (
                <div
                  key={cell.iso}
                  style={{
                    minHeight: '86px',
                    border: isToday ? '2px solid #2563eb' : '1px solid var(--bd)',
                    borderRadius: '6px',
                    padding: '6px',
                    background: 'var(--card)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '4px',
                  }}
                >
                  <div style={{ fontSize: '11.5px', fontWeight: isToday ? 700 : 600, color: isToday ? 'var(--tint-blue-text)' : 'var(--mu)' }}>
                    {cell.day}
                  </div>
                  {dayEvents.map((ev) => {
                    const bg = ev.is_overdue
                      ? 'var(--tint-red-bg)'
                      : ev.status === 'completed' || ev.status === 'closed'
                      ? 'var(--tint-green-bg)'
                      : ev.kind === 'work_order'
                      ? 'var(--tint-blue-bg)'
                      : 'var(--tint-amber-bg)'
                    const fg = ev.is_overdue
                      ? 'var(--tint-red-text)'
                      : ev.status === 'completed' || ev.status === 'closed'
                      ? 'var(--tint-green-text)'
                      : ev.kind === 'work_order'
                      ? 'var(--tint-blue-text)'
                      : 'var(--tint-amber-text)'
                    const inner = (
                      <div
                        style={{
                          background: bg,
                          color: fg,
                          borderRadius: '4px',
                          padding: '3px 5px',
                          fontSize: '10.5px',
                          fontWeight: 600,
                          lineHeight: 1.25,
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                        }}
                        title={`${ev.asset_name}: ${ev.title}`}
                      >
                        {ev.asset_code || ev.wo_number}: {ev.title}
                      </div>
                    )
                    return ev.kind === 'work_order' ? (
                      <Link key={`${ev.kind}-${ev.id}`} to={`/jobs/${ev.id}`} style={{ textDecoration: 'none' }}>
                        {inner}
                      </Link>
                    ) : (
                      <div key={`${ev.kind}-${ev.id}`}>{inner}</div>
                    )
                  })}
                </div>
              )
            })}
          </div>
        </div>
      )}
    </div>
  )
}

/* ----------------------------------------------------
   SCR-023: CREATE / EDIT PM PLAN MODAL
---------------------------------------------------- */
function PlanFormModal({ plan, assets, onClose, onSaved }) {
  const isEdit = Boolean(plan)
  const [assetId, setAssetId] = useState(plan ? String(plan.asset?.id || '') : '')
  const [dinType, setDinType] = useState(plan?.din_type || 'servicing')
  const [title, setTitle] = useState(plan?.title || '')
  const [description, setDescription] = useState(plan?.description || '')
  const [triggerType, setTriggerType] = useState(plan?.trigger_type || 'calendar')
  const [frequencyPreset, setFrequencyPreset] = useState(plan?.frequency_preset || 'monthly')
  const [intervalDays, setIntervalDays] = useState(plan?.interval_days || 30)
  const [nextDueDate, setNextDueDate] = useState(plan?.next_due_date || '')
  const [intervalHours, setIntervalHours] = useState(plan?.interval_hours || 500)
  const [conditionMetric, setConditionMetric] = useState(plan?.condition_metric || 'vibration')
  const [conditionOperator, setConditionOperator] = useState(plan?.condition_operator || '>=')
  const [conditionThreshold, setConditionThreshold] = useState(plan?.condition_threshold ?? 4.5)
  const [conditionCooldownHours, setConditionCooldownHours] = useState(plan?.condition_cooldown_hours ?? 24)
  const [eventTrigger, setEventTrigger] = useState(plan?.event_trigger || 'post_breakdown')
  const [priority, setPriority] = useState(plan?.priority || 'medium')
  const [estimatedHours, setEstimatedHours] = useState(plan?.estimated_hours || 2.0)
  const [assignedTo, setAssignedTo] = useState(plan?.assigned_to ? String(plan.assigned_to) : '')
  const [lotoRequired, setLotoRequired] = useState(Boolean(plan?.loto_required))
  const [requiresApproval, setRequiresApproval] = useState(Boolean(plan?.requires_approval))
  const [active, setActive] = useState(plan ? Boolean(plan.active) : true)
  const [checklistText, setChecklistText] = useState(
    (plan?.checklist_template && plan.checklist_template.length > 0
      ? plan.checklist_template.join('\n')
      : 'Inspect fluid levels & seals\nCheck drive belt tension\nClean or replace filter assembly')
  )
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  const { data: users } = useLoad(() => api.getAll('/api/users'))

  const handlePresetChange = (preset) => {
    setFrequencyPreset(preset)
    if (FREQ_PRESETS[preset] && preset !== 'custom') {
      setIntervalDays(FREQ_PRESETS[preset].days)
    }
  }

  const handleSubmit = async (e) => {
    e.preventDefault()
    setSaving(true)
    setErr('')
    try {
      const checklist_template = checklistText
        .split('\n')
        .map((s) => s.trim())
        .filter(Boolean)

      const payload = {
        din_type: dinType,
        title,
        description,
        trigger_type: triggerType,
        frequency_preset: frequencyPreset,
        interval_days: triggerType === 'calendar' ? parseInt(intervalDays, 10) : null,
        next_due_date: triggerType === 'calendar' && nextDueDate ? nextDueDate : null,
        interval_hours: triggerType === 'running_hours' ? parseFloat(intervalHours) : null,
        condition_metric: triggerType === 'condition' ? conditionMetric : null,
        condition_operator: triggerType === 'condition' ? conditionOperator : '>=',
        condition_threshold: triggerType === 'condition' ? parseFloat(conditionThreshold) : null,
        condition_cooldown_hours: triggerType === 'condition' ? Math.max(0, parseInt(conditionCooldownHours, 10) || 0) : 24,
        event_trigger: triggerType === 'event' ? eventTrigger : '',
        priority,
        estimated_hours: parseFloat(estimatedHours),
        assigned_to: assignedTo ? parseInt(assignedTo, 10) : null,
        loto_required: lotoRequired,
        requires_approval: requiresApproval,
        checklist_template,
      }

      if (isEdit) {
        await api.put(`/api/plans/${plan.id}`, { ...payload, active })
      } else {
        await api.post('/api/plans', { asset_id: parseInt(assetId, 10), ...payload })
      }
      onSaved()
    } catch (ex) {
      setErr(ex.message || 'Failed to save maintenance plan')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title={isEdit ? `Edit PM Plan (${plan.code})` : 'Create 4-Trigger PM Plan (SCR-023)'} onClose={onClose} maxWidth="680px">
      <form onSubmit={handleSubmit} className="stack">
        <ErrorNote error={err} />

        <div className="row" style={{ alignItems: 'flex-end' }}>
          <div style={{ flex: '1 1 260px', minWidth: 0 }}>
            <label>Machine / Equipment *</label>
            <select required disabled={isEdit} value={assetId} onChange={(e) => setAssetId(e.target.value)}>
              <option value="">Select equipment...</option>
              {assets.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name} ({a.code})
                </option>
              ))}
            </select>
          </div>

          <div style={{ flex: '1 1 240px', minWidth: 0 }}>
            <label>DIN 31051 Activity *</label>
            <select value={dinType} onChange={(e) => setDinType(e.target.value)}>
              <option value="inspection">Inspection (Inspektion)</option>
              <option value="servicing">Servicing (Wartung)</option>
              <option value="repair">Repair (Instandsetzung)</option>
              <option value="improvement">Improvement (Verbesserung)</option>
            </select>
          </div>
        </div>

        <div>
          <label>Plan Title *</label>
          <input
            type="text"
            required
            placeholder="e.g. Weekly Compressor Filter & Oil Check"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
        </div>

        <div className="row" style={{ alignItems: 'flex-end' }}>
          <div style={{ flex: '1.4 1 220px', minWidth: 0 }}>
            <label>Trigger Type *</label>
            <select value={triggerType} onChange={(e) => setTriggerType(e.target.value)}>
              <option value="calendar">1. Calendar Interval (Daily/Weekly/Monthly)</option>
              <option value="running_hours">2. Running Hours Counter</option>
              <option value="condition">3. Condition Sensor Threshold</option>
              <option value="event">4. Event-Driven Trigger</option>
            </select>
          </div>

          {triggerType === 'calendar' && (
            <>
              <div style={{ flex: '1.2 1 190px', minWidth: 0 }}>
                <label>Frequency Preset (URS-016)</label>
                <select value={frequencyPreset} onChange={(e) => handlePresetChange(e.target.value)}>
                  {Object.entries(FREQ_PRESETS).map(([k, v]) => (
                    <option key={k} value={k}>{v.label}</option>
                  ))}
                </select>
              </div>
              <div style={{ flex: '0 0 96px', minWidth: 0 }}>
                <label>Days *</label>
                <input
                  type="number"
                  min="1"
                  required
                  value={intervalDays}
                  onChange={(e) => {
                    setFrequencyPreset('custom')
                    setIntervalDays(e.target.value)
                  }}
                />
              </div>
            </>
          )}

          {triggerType === 'running_hours' && (
            <div style={{ flex: '1 1 200px', minWidth: 0 }}>
              <label>Interval (Running Hours) *</label>
              <input
                type="number"
                min="1"
                step="1"
                required
                value={intervalHours}
                onChange={(e) => setIntervalHours(e.target.value)}
              />
            </div>
          )}

          {triggerType === 'event' && (
            <div style={{ flex: '1 1 220px', minWidth: 0 }}>
              <label>Trigger Event Rule *</label>
              <select value={eventTrigger} onChange={(e) => setEventTrigger(e.target.value)}>
                {EVENT_PRESETS.map((ev) => (
                  <option key={ev.value} value={ev.value}>{ev.label}</option>
                ))}
              </select>
            </div>
          )}
        </div>

        {triggerType === 'calendar' && (
          <div>
            <label>Next Due Date (optional — auto-calculated if blank)</label>
            <input type="date" value={nextDueDate || ''} onChange={(e) => setNextDueDate(e.target.value)} />
          </div>
        )}

        {triggerType === 'condition' && (
          <div className="row" style={{ alignItems: 'flex-end' }}>
            <div style={{ flex: '1.3 1 170px', minWidth: 0 }}>
              <label>Condition Metric</label>
              <select value={conditionMetric} onChange={(e) => setConditionMetric(e.target.value)}>
                <option value="vibration">Vibration (mm/s)</option>
                <option value="temperature">Temperature (°C)</option>
                <option value="oil_pressure">Oil Pressure (bar)</option>
              </select>
            </div>
            <div style={{ flex: '0 0 115px', minWidth: 0 }}>
              <label>Rule</label>
              <select value={conditionOperator} onChange={(e) => setConditionOperator(e.target.value)}>
                <option value=">=">&gt;= (Above)</option>
                <option value="<=">&lt;= (Below)</option>
              </select>
            </div>
            <div style={{ flex: '1 1 130px', minWidth: 0 }}>
              <label>Threshold Value *</label>
              <input
                type="number"
                step="0.1"
                required
                value={conditionThreshold}
                onChange={(e) => setConditionThreshold(e.target.value)}
              />
            </div>
            <div style={{ flex: '0 0 125px', minWidth: 0 }}>
              <label>Cooldown (Hours)</label>
              <input
                type="number"
                min="0"
                step="1"
                value={conditionCooldownHours}
                onChange={(e) => setConditionCooldownHours(e.target.value)}
              />
            </div>
          </div>
        )}

        <div className="row" style={{ alignItems: 'flex-end' }}>
          <div style={{ flex: '1 1 140px', minWidth: 0 }}>
            <label>Priority</label>
            <select value={priority} onChange={(e) => setPriority(e.target.value)}>
              <option value="critical">Critical</option>
              <option value="high">High</option>
              <option value="medium">Medium</option>
              <option value="low">Low</option>
            </select>
          </div>
          <div style={{ flex: '0 0 115px', minWidth: 0 }}>
            <label>Est. Hours</label>
            <input type="number" step="0.5" value={estimatedHours} onChange={(e) => setEstimatedHours(e.target.value)} />
          </div>
          <div style={{ flex: '1.4 1 220px', minWidth: 0 }}>
            <label>Default Assignee</label>
            <select value={assignedTo} onChange={(e) => setAssignedTo(e.target.value)}>
              <option value="">(Unassigned)</option>
              {users?.map((u) => (
                <option key={u.id} value={u.id}>
                  {u.name} ({u.role})
                </option>
              ))}
            </select>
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
            <input type="checkbox" checked={lotoRequired} onChange={(e) => setLotoRequired(e.target.checked)} style={{ width: 'auto', margin: 0 }} />
            <strong>Require LOTO Safety Permit</strong>
          </label>
          <label style={{ display: 'flex', alignItems: 'center', gap: '8px', cursor: 'pointer', margin: 0, color: 'var(--tx)' }}>
            <input type="checkbox" checked={requiresApproval} onChange={(e) => setRequiresApproval(e.target.checked)} style={{ width: 'auto', margin: 0 }} />
            <strong>Require Manager Approval Before Execution</strong>
          </label>
          {isEdit && (
            <label style={{ display: 'flex', alignItems: 'center', gap: '8px', cursor: 'pointer', margin: 0, color: 'var(--tx)' }}>
              <input type="checkbox" checked={active} onChange={(e) => setActive(e.target.checked)} style={{ width: 'auto', margin: 0 }} />
              <strong>Schedule Active</strong>
            </label>
          )}
        </div>

        <div>
          <label>PM Checklist Steps Template (SCR-025 — one step per line)</label>
          <textarea rows="4" value={checklistText} onChange={(e) => setChecklistText(e.target.value)} />
        </div>

        <div className="row" style={{ justifyContent: 'flex-end', marginTop: '8px' }}>
          <button type="button" className="bt" onClick={onClose}>Cancel</button>
          <button type="submit" className="bt p" disabled={saving}>
            {saving ? 'Saving…' : isEdit ? 'Update PM Plan' : 'Save PM Plan'}
          </button>
        </div>
      </form>
    </Modal>
  )
}

/* ----------------------------------------------------
   SCR-025: PLAN CHECKLIST & EXECUTION HISTORY MODAL
---------------------------------------------------- */
function PlanDetailModal({ plan, canManage, onClose, onUpdated }) {
  const toast = useToast()
  const [steps, setSteps] = useState(plan.checklist_template || [])
  const [newStep, setNewStep] = useState('')
  const [saving, setSaving] = useState(false)
  const { data: history, loading: histLoading } = useLoad(() => api.get(`/api/plans/${plan.id}/history`), [plan.id])

  const saveSteps = async (nextSteps) => {
    setSaving(true)
    try {
      await api.put(`/api/plans/${plan.id}`, { checklist_template: nextSteps })
      setSteps(nextSteps)
      toast('PM checklist template updated.', 'ok')
      onUpdated()
    } catch (err) {
      toast(err.message || 'Failed to save checklist', 'bad')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title={`${plan.code} — Checklists & Execution History (SCR-025)`} onClose={onClose}>
      <div className="stack" style={{ gap: '14px' }}>
        <div style={{ background: 'var(--subtle)', border: '1px solid var(--bd)', borderRadius: '8px', padding: '10px 12px', fontSize: '12.5px' }}>
          <div style={{ fontWeight: 700, fontSize: '14px' }}>{plan.title}</div>
          <div className="muted" style={{ marginTop: '2px' }}>
            {plan.asset?.code} — {plan.asset?.name} &bull; Trigger: <strong>{plan.trigger_type}</strong>
          </div>
        </div>

        <div>
          <div style={{ fontWeight: 700, fontSize: '13px', marginBottom: '6px' }}>
            Standard PM Checklist Steps ({steps.length})
          </div>
          {steps.length === 0 ? (
            <div className="small muted">No checklist steps configured yet.</div>
          ) : (
            <div className="stack" style={{ gap: '6px' }}>
              {steps.map((st, idx) => (
                <div key={idx} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '6px 10px', border: '1px solid var(--bd)', borderRadius: '6px', background: 'var(--card)', fontSize: '12.5px' }}>
                  <span><strong>{idx + 1}.</strong> {st}</span>
                  {canManage && (
                    <button
                      type="button"
                      className="bt"
                      style={{ padding: '2px 8px', fontSize: '11px' }}
                      disabled={saving}
                      onClick={() => saveSteps(steps.filter((_, i) => i !== idx))}
                    >
                      Remove
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}

          {canManage && (
            <div className="row" style={{ gap: '8px', marginTop: '8px' }}>
              <input
                type="text"
                placeholder="Add new checklist inspection step..."
                value={newStep}
                onChange={(e) => setNewStep(e.target.value)}
                style={{ flex: 1 }}
              />
              <button
                type="button"
                className="bt p"
                disabled={saving || !newStep.trim()}
                onClick={() => {
                  const next = [...steps, newStep.trim()]
                  setNewStep('')
                  saveSteps(next)
                }}
              >
                + Add Step
              </button>
            </div>
          )}
        </div>

        <div>
          <div style={{ fontWeight: 700, fontSize: '13px', marginBottom: '6px' }}>
            Past Generated PM Work Orders
          </div>
          {histLoading && <Loading />}
          {!histLoading && (history || []).length === 0 && (
            <div className="small muted">No Work Orders generated from this plan yet.</div>
          )}
          {!histLoading && (history || []).length > 0 && (
            <div className="stack" style={{ gap: '6px', maxHeight: '220px', overflowY: 'auto' }}>
              {history.map((h) => (
                <div key={h.id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '8px 10px', border: '1px solid var(--bd)', borderRadius: '6px', fontSize: '12px' }}>
                  <div>
                    <Link to={`/jobs/${h.id}`} style={{ fontFamily: 'monospace', fontWeight: 700 }}>
                      {h.wo_number}
                    </Link>
                    <span className="muted" style={{ marginLeft: '8px' }}>
                      Due {h.due_date ? fmtDate(h.due_date) : '—'} &bull; Checklist {h.checklist_done}/{h.checklist_total}
                    </span>
                  </div>
                  <StatusBadge status={h.status} />
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button type="button" className="bt" onClick={onClose}>Close</button>
        </div>
      </div>
    </Modal>
  )
}

/* ----------------------------------------------------
   UPDATE EQUIPMENT RUNNING HOURS MODAL
---------------------------------------------------- */
function RuntimeHoursModal({ assets, onClose, onSaved }) {
  const [assetId, setAssetId] = useState(assets[0]?.id ? String(assets[0].id) : '')
  const [mode, setMode] = useState('delta') // delta | total
  const [hoursVal, setHoursVal] = useState('24')
  const [notes, setNotes] = useState('')
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  const selectedAsset = assets.find((a) => String(a.id) === String(assetId))

  const handleSubmit = async (e) => {
    e.preventDefault()
    setSaving(true)
    setErr('')
    try {
      const payload =
        mode === 'delta'
          ? { delta_hours: parseFloat(hoursVal), notes }
          : { running_hours: parseFloat(hoursVal), notes }
      const res = await api.post(`/api/assets/${assetId}/running-hours`, payload)
      if (res?._offlineQueued) {
        onSaved(null)
        return
      }
      const woMsg = res.auto_wo_created
        ? ` Auto-triggered ${res.generated_wos.length} Running-Hours PM Work Order!`
        : ''
      onSaved(`Runtime updated to ${res.running_hours}h.${woMsg}`)
    } catch (ex) {
      setErr(ex.message || 'Failed to update running hours')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title="Update Equipment Runtime Hours" onClose={onClose}>
      <form onSubmit={handleSubmit} className="stack">
        <ErrorNote error={err} />
        <div>
          <label>Equipment *</label>
          <select required value={assetId} onChange={(e) => setAssetId(e.target.value)}>
            {assets.map((a) => (
              <option key={a.id} value={a.id}>
                {a.code} — {a.name} (Current: {a.running_hours || 0}h)
              </option>
            ))}
          </select>
        </div>

        {selectedAsset && (
          <div className="small muted">
            Current Hour Meter: <strong>{selectedAsset.running_hours || 0} hours</strong>
          </div>
        )}

        <div className="row">
          <div style={{ flex: 1 }}>
            <label>Update Mode</label>
            <select value={mode} onChange={(e) => setMode(e.target.value)}>
              <option value="delta">Add Shift / Operating Hours (+h)</option>
              <option value="total">Set Exact Hour Meter Reading</option>
            </select>
          </div>
          <div style={{ flex: 1 }}>
            <label>{mode === 'delta' ? 'Hours to Add *' : 'New Meter Value (h) *'}</label>
            <input type="number" step="0.5" min="0.5" required value={hoursVal} onChange={(e) => setHoursVal(e.target.value)} />
          </div>
        </div>

        <div>
          <label>Notes (Optional)</label>
          <input type="text" placeholder="e.g. Shift A + B logged runtime" value={notes} onChange={(e) => setNotes(e.target.value)} />
        </div>

        <div className="row" style={{ justifyContent: 'flex-end', marginTop: '8px' }}>
          <button type="button" className="bt" onClick={onClose}>Cancel</button>
          <button type="submit" className="bt p" disabled={saving}>
            {saving ? 'Updating…' : 'Save Runtime & Check PM Triggers'}
          </button>
        </div>
      </form>
    </Modal>
  )
}
