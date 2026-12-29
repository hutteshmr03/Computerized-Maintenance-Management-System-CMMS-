import { useState, useMemo } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../auth.jsx'
import {
  CriticalityBadge,
  ErrorNote,
  Loading,
  Modal,
  useLoad,
  useToast,
} from '../ui.jsx'

function parseUtcIso(raw) {
  if (!raw) return null
  const s = String(raw).trim()
  if (!s) return null
  const hasTz = /[zZ]$|[+-]\d{2}:?\d{2}$/.test(s)
  const d = new Date(hasTz ? s : `${s}Z`)
  return Number.isNaN(d.getTime()) ? null : d
}

function localDayIndex(dt, firstDay) {
  const a = Date.UTC(dt.getFullYear(), dt.getMonth(), dt.getDate())
  const b = Date.UTC(firstDay.getFullYear(), firstDay.getMonth(), firstDay.getDate())
  return Math.round((a - b) / 86400000)
}

function toLocalDateTimeInput(raw) {
  const d = parseUtcIso(raw)
  if (!d) return ''
  const pad = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export default function Gantt() {
  const { can } = useAuth()
  const toast = useToast()
  const { data: schedule, loading, error, reload } = useLoad(() => api.get('/api/jobs/gantt'))
  const [rescheduleJob, setRescheduleJob] = useState(null)
  const [filterTech, setFilterTech] = useState('')
  const [searchTerm, setSearchTerm] = useState('')

  // Compute date range for timeline display (normalized to local calendar days)
  const timelineData = useMemo(() => {
    const now = new Date()
    const firstDay = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 2)

    const days = []
    for (let i = 0; i < 14; i++) {
      days.push(new Date(firstDay.getFullYear(), firstDay.getMonth(), firstDay.getDate() + i))
    }

    if (!schedule || schedule.length === 0) return { days, items: [] }

    const filtered = []
    for (const item of schedule) {
      const matchesTech = !filterTech || item.assigned_to_name === filterTech
      const matchesSearch =
        !searchTerm ||
        item.title.toLowerCase().includes(searchTerm.toLowerCase()) ||
        item.wo_number.toLowerCase().includes(searchTerm.toLowerCase()) ||
        item.asset.toLowerCase().includes(searchTerm.toLowerCase())
      if (!matchesTech || !matchesSearch) continue

      const startDt = parseUtcIso(item.start)
      if (!startDt) continue
      const estHours = Number(item.estimated_hours) > 0 ? Number(item.estimated_hours) : 3
      let endDt = parseUtcIso(item.end)
      if (!endDt || endDt <= startDt) {
        endDt = new Date(startDt.getTime() + estHours * 3600000)
      }

      const startDayIdx = localDayIndex(startDt, firstDay)
      // For exact midnight boundaries (e.g. 00:00 next day after 24h job), keep span on the preceding calendar day
      const effectiveEndDt = endDt.getTime() > startDt.getTime() &&
        endDt.getHours() === 0 &&
        endDt.getMinutes() === 0 &&
        endDt.getSeconds() === 0 &&
        endDt.getMilliseconds() === 0
        ? new Date(endDt.getTime() - 1)
        : endDt
      const endDayIdx = Math.max(startDayIdx, localDayIndex(effectiveEndDt, firstDay))

      if (endDayIdx < 0 || startDayIdx > 13) continue

      const clippedStart = Math.max(0, startDayIdx)
      const clippedEnd = Math.min(13, endDayIdx)
      const durationDays = Math.max(1, clippedEnd - clippedStart + 1)
      filtered.push({
        ...item,
        _startDayOffset: clippedStart,
        _durationDays: durationDays,
      })
    }

    return { days, items: filtered }
  }, [schedule, filterTech, searchTerm])

  const technicians = useMemo(() => {
    if (!schedule) return []
    const set = new Set(schedule.map((x) => x.assigned_to_name).filter(Boolean))
    return Array.from(set)
  }, [schedule])

  return (
    <div className="stack" style={{ maxWidth: '100%' }}>
      <div className="row" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
        <div>
          <h1>Maintenance Scheduling (Gantt)</h1>
          <p className="muted" style={{ margin: 0 }}>
            Timeline view of active work orders. Drag and reschedule work across technician calendars.
          </p>
        </div>
        <div className="row">
          <Link to="/kanban" className="btn">
            Kanban View
          </Link>
          <Link to="/jobs" className="btn">
            List View
          </Link>
        </div>
      </div>

      <ErrorNote error={error} />

      {/* Filter toolbar */}
      <div className="card tb" style={{ gap: '12px', marginBottom: '14px' }}>
        <input
          type="search"
          placeholder="Filter scheduled jobs..."
          value={searchTerm}
          onChange={(e) => setSearchTerm(e.target.value)}
          style={{ flex: 1, minWidth: '200px' }}
        />
        <select value={filterTech} onChange={(e) => setFilterTech(e.target.value)} style={{ width: '200px' }}>
          <option value="">All Technicians</option>
          {technicians.map((t) => (
            <option key={t} value={t}>
              {t}
            </option>
          ))}
        </select>
      </div>

      {loading && <Loading />}

      {/* Gantt Timeline Container */}
      <div className="panel" style={{ padding: '16px', overflowX: 'auto' }}>
        <div style={{ minWidth: '900px' }}>
          {/* Timeline Header Row */}
          <div
            style={{
              display: 'grid',
              gridTemplateColumns: '260px repeat(14, 1fr)',
              borderBottom: '2px solid var(--line)',
              paddingBottom: '8px',
              fontWeight: 600,
              fontSize: '0.85rem',
            }}
          >
            <div>Work Order / Asset</div>
            {timelineData.days.map((d, i) => {
              const isToday = d.toDateString() === new Date().toDateString()
              return (
                <div
                  key={i}
                  style={{
                    textAlign: 'center',
                    backgroundColor: isToday ? 'var(--warn-bg)' : 'transparent',
                    borderRadius: '4px',
                    padding: '2px 0',
                    color: isToday ? 'var(--warn)' : 'var(--ink-2)',
                  }}
                >
                  <div style={{ fontSize: '0.75rem', textTransform: 'uppercase' }}>
                    {d.toLocaleDateString('en-US', { weekday: 'short' })}
                  </div>
                  <div>{d.getDate()}</div>
                </div>
              )
            })}
          </div>

          {/* Job Rows */}
          {timelineData.items.length === 0 ? (
            <div style={{ padding: '3rem 1rem', textAlign: 'center', color: 'var(--ink-3)' }}>
              No active work orders currently scheduled in this window.
            </div>
          ) : (
            timelineData.items.map((job) => {
              const startDayOffset = job._startDayOffset
              const durationDays = job._durationDays

              return (
                <div
                  key={job.id}
                  style={{
                    display: 'grid',
                    gridTemplateColumns: '260px repeat(14, 1fr)',
                    alignItems: 'center',
                    padding: '8px 0',
                    borderBottom: '1px solid var(--line)',
                  }}
                >
                  {/* Left Job Info */}
                  <div style={{ paddingRight: '12px' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                      <Link
                        to={`/jobs/${job.id}`}
                        style={{ fontWeight: 600, fontSize: '0.9rem', color: 'var(--ink)', textDecoration: 'none' }}
                      >
                        {job.wo_number}
                      </Link>
                      {job.criticality && <CriticalityBadge grade={job.criticality} />}
                    </div>
                    <div className="small muted" style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {job.title}
                    </div>
                    <div className="small" style={{ color: 'var(--info)' }}>
                      👤 {job.assigned_to_name || 'Unassigned'}
                    </div>
                  </div>

                  {/* Gantt Bar spanning grid columns */}
                  <div
                    style={{
                      gridColumn: `${startDayOffset + 2} / span ${durationDays}`,
                      display: 'flex',
                      alignItems: 'center',
                    }}
                  >
                    <div
                      onClick={() => can('job.plan') && setRescheduleJob(job)}
                      style={{
                        width: '100%',
                        backgroundColor:
                          job.priority === 'critical'
                            ? 'var(--bad)'
                            : job.priority === 'high'
                            ? 'var(--warn)'
                            : 'var(--info)',
                        color: '#ffffff',
                        padding: '6px 10px',
                        borderRadius: '6px',
                        fontSize: '0.8rem',
                        fontWeight: 500,
                        cursor: can('job.plan') ? 'pointer' : 'default',
                        boxShadow: '0 2px 4px rgba(0,0,0,0.1)',
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        overflow: 'hidden',
                        whiteSpace: 'nowrap',
                      }}
                      title={can('job.plan') ? 'Click to reschedule' : undefined}
                    >
                      <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>
                        {job.asset} ({job.estimated_hours || 3}h)
                      </span>
                      {can('job.plan') && <span style={{ opacity: 0.8, fontSize: '0.75rem' }}>✎</span>}
                    </div>
                  </div>
                </div>
              )
            })
          )}
        </div>
      </div>

      {rescheduleJob && (
        <RescheduleModal
          job={rescheduleJob}
          onClose={() => setRescheduleJob(null)}
          onSuccess={() => {
            setRescheduleJob(null)
            reload()
            toast(`Job ${rescheduleJob.wo_number} rescheduled.`, 'ok')
          }}
        />
      )}
    </div>
  )
}

function RescheduleModal({ job, onClose, onSuccess }) {
  const initialStartInput = toLocalDateTimeInput(job.start)
  const initialEst = job.estimated_hours != null && Number(job.estimated_hours) > 0 ? String(job.estimated_hours) : ''
  const [scheduledStart, setScheduledStart] = useState(initialStartInput)
  const [estimatedHours, setEstimatedHours] = useState(initialEst || '4')
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  const handleSubmit = async (e) => {
    e.preventDefault()
    setSaving(true)
    setErr('')
    try {
      const payload = {}
      const startChanged = scheduledStart !== initialStartInput
      if (startChanged) {
        const parsed = new Date(scheduledStart)
        if (!scheduledStart || Number.isNaN(parsed.getTime())) {
          setErr('Please enter a valid scheduled start date and time.')
          setSaving(false)
          return
        }
        payload.scheduled_start = parsed.toISOString()
      }
      const nextEstNum = parseFloat(estimatedHours)
      const estChanged = initialEst === ''
        ? (String(estimatedHours).trim() !== '' && String(estimatedHours) !== '4')
        : (Math.abs(nextEstNum - parseFloat(initialEst)) > 1e-9 || Number.isNaN(nextEstNum))
      if (estChanged) {
        payload.estimated_hours = nextEstNum
      }
      await api.put(`/api/jobs/${job.id}/reschedule`, payload)
      onSuccess()
    } catch (e) {
      setErr(e.message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title={`Reschedule ${job.wo_number}`} onClose={onClose}>
      <form onSubmit={handleSubmit} className="stack">
        <ErrorNote error={err} />
        <div>
          <label>Work Order</label>
          <div style={{ fontWeight: 600 }}>{job.title}</div>
          <div className="small muted">Machine: {job.asset}</div>
        </div>

        <div>
          <label>Scheduled Start Time *</label>
          <input
            type="datetime-local"
            required
            value={scheduledStart}
            onChange={(e) => setScheduledStart(e.target.value)}
          />
        </div>

        <div>
          <label>Estimated Duration (Hours) *</label>
          <input
            type="number"
            step="0.5"
            min="0.5"
            required
            value={estimatedHours}
            onChange={(e) => setEstimatedHours(e.target.value)}
          />
        </div>

        <div className="row" style={{ justifyContent: 'flex-end', marginTop: '1rem' }}>
          <button type="button" onClick={onClose}>Cancel</button>
          <button type="submit" className="primary" disabled={saving}>
            {saving ? 'Saving…' : 'Save Schedule'}
          </button>
        </div>
      </form>
    </Modal>
  )
}
