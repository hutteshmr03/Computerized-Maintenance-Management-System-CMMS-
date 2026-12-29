import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../auth.jsx'
import { Empty, ErrorNote, Loading, Modal, StatusBadge, useLoad, useToast } from '../ui.jsx'

const AVAIL_META = {
  available: { label: 'Available', bg: 'var(--tint-green-bg)', color: 'var(--tint-green-text)', border: 'var(--tint-green-border)' },
  busy: { label: 'Busy on Job', bg: 'var(--tint-amber-bg)', color: 'var(--tint-amber-text)', border: 'var(--tint-amber-border)' },
  off_shift: { label: 'Off-Shift', bg: 'var(--surface-soft)', color: 'var(--mu)', border: 'var(--border-subtle)' },
  on_leave: { label: 'On Leave', bg: 'var(--tint-red-bg)', color: 'var(--tint-red-text)', border: 'var(--tint-red-border)' },
}

const TRADES = ['Mechanical', 'Electrical & PLC', 'Hydraulics', 'Instrumentation', 'Welding', 'HVAC', 'Multi-Skill']

export default function Workforce() {
  const { user, can } = useAuth()
  const toast = useToast()
  const canManage = can('workforce.manage')
  const canDispatch = can('workforce.dispatch')
  const canViewAllWorkforce = canManage || canDispatch

  const { data: techs, error, loading, reload } = useLoad(() => api.get('/api/technicians'), [])
  const { data: shifts, reload: reloadShifts } = useLoad(() => api.getAll('/api/shifts'), [])
  const { data: jobs, reload: reloadJobs } = useLoad(() => api.getAll('/api/jobs'), [])

  const [tab, setTab] = useState('technicians') // technicians | shifts | dispatch
  const [skillFilter, setSkillFilter] = useState('')
  const [shiftFilter, setShiftFilter] = useState('')
  const [availFilter, setAvailFilter] = useState('all')
  const [searchTerm, setSearchTerm] = useState('')

  const [editingTech, setEditingTech] = useState(null)
  const [showShiftModal, setShowShiftModal] = useState(false)
  const [assigningJob, setAssigningJob] = useState(null)

  const reloadAll = () => {
    reload()
    reloadShifts()
    reloadJobs()
  }

  const allTechs = canViewAllWorkforce ? (techs || []) : (techs || []).filter((t) => t.user_id === user?.id)
  const myShiftIds = new Set(allTechs.map((t) => t.shift_id).filter(Boolean))
  const allShifts = canViewAllWorkforce ? (shifts || []) : (shifts || []).filter((s) => myShiftIds.has(s.id))
  const openJobs = (jobs || []).filter(
    (j) =>
      ['created', 'planned', 'sent_for_approval', 'approved', 'in_progress'].includes(j.status) &&
      (canViewAllWorkforce || j.assigned_to === user?.id || (j.assignments || []).some((a) => a.user_id === user?.id))
  )

  const availableCount = allTechs.filter((t) => t.availability === 'available').length
  const totalOpenAssigned = canViewAllWorkforce
    ? allTechs.reduce((s, t) => s + (t.open_wo_count || 0), 0)
    : openJobs.length

  const filteredTechs = allTechs.filter((t) => {
    const q = searchTerm.trim().toLowerCase()
    const matchQ =
      !q ||
      t.name?.toLowerCase().includes(q) ||
      t.employee_code?.toLowerCase().includes(q) ||
      t.primary_trade?.toLowerCase().includes(q) ||
      (t.skills || []).some((s) => s.toLowerCase().includes(q))
    const matchShift = !shiftFilter || String(t.shift_id) === String(shiftFilter)
    const matchAvail = availFilter === 'all' || t.availability === availFilter
    const matchSkill =
      !skillFilter ||
      t.primary_trade?.toLowerCase().includes(skillFilter.toLowerCase()) ||
      (t.skills || []).some((s) => s.toLowerCase().includes(skillFilter.toLowerCase()))
    return matchQ && matchShift && matchAvail && matchSkill
  })

  return (
    <div className="stack" style={{ maxWidth: '100%' }}>
      {/* Header */}
      <div className="row" style={{ justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '12px' }}>
        <div>
          <h1 style={{ margin: 0, fontSize: '1.5rem', fontWeight: 700 }}>
            Technician Shift &amp; Skill Allocation
          </h1>
        </div>

        <div className="row" style={{ gap: '8px' }}>
          {canManage && (
            <button type="button" className="bt p" style={{ fontWeight: 600 }} onClick={() => setShowShiftModal(true)}>
              + New Shift
            </button>
          )}
        </div>
      </div>

      {/* KPI Strip */}
      <div className="kpi-grid">
        <div className="kp" style={{ borderTopColor: '#2563eb' }}>
          <span>Technical Workforce</span>
          <b>{allTechs.length}</b>
          <div className="small muted">Technicians &amp; Maintenance Engineers</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#059669' }}>
          <span>Available Now</span>
          <b>{availableCount}</b>
          <div className="small muted">Ready for Work Order dispatch</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#7c3aed' }}>
          <span>Active Plant Shifts</span>
          <b>{allShifts.filter((s) => s.active).length}</b>
          <div className="small muted">24×7 shift coverage configured</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#d97706' }}>
          <span>Active WO Workload</span>
          <b>{totalOpenAssigned}</b>
          <div className="small muted">
            {canViewAllWorkforce ? `${openJobs.filter((j) => !j.assigned_to).length} unassigned open job(s)` : 'Assigned to you'}
          </div>
        </div>
      </div>

      {/* Mode Tabs */}
      <div className="chips" role="tablist" aria-label="Workforce views" style={{ marginBottom: '2px' }}>
        <button type="button" className="chip" aria-pressed={tab === 'technicians'} onClick={() => setTab('technicians')}>
          Technician Master &amp; Skills (SCR-034)
        </button>
        <button type="button" className="chip" aria-pressed={tab === 'shifts'} onClick={() => setTab('shifts')}>
          Shift Management (SCR-036)
        </button>
        <button type="button" className="chip" aria-pressed={tab === 'dispatch'} onClick={() => setTab('dispatch')}>
          Work Order Dispatch (SCR-035)
        </button>
      </div>

      <ErrorNote error={error} />

      {/* TAB 1: TECHNICIAN MASTER & SKILLS (SCR-034) */}
      {tab === 'technicians' && (
        <>
          <div className="tb" style={{ justifyContent: 'space-between', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
            <div className="row" style={{ gap: '8px', flexWrap: 'wrap' }}>
              <select value={availFilter} onChange={(e) => setAvailFilter(e.target.value)} style={{ width: 'auto' }}>
                <option value="all">All Availability</option>
                <option value="available">Available</option>
                <option value="busy">Busy on Job</option>
                <option value="off_shift">Off-Shift</option>
                <option value="on_leave">On Leave</option>
              </select>
              <select value={shiftFilter} onChange={(e) => setShiftFilter(e.target.value)} style={{ width: 'auto' }}>
                <option value="">All Shifts</option>
                {allShifts.map((s) => (
                  <option key={s.id} value={s.id}>{s.code} — {s.name}</option>
                ))}
              </select>
              <input
                type="text"
                placeholder="Filter skill (e.g. Hydraulics)"
                value={skillFilter}
                onChange={(e) => setSkillFilter(e.target.value)}
                style={{ width: '175px' }}
              />
            </div>

            <input
              type="search"
              placeholder="Search technician name or ID..."
              value={searchTerm}
              onChange={(e) => setSearchTerm(e.target.value)}
              style={{ minWidth: '210px', maxWidth: '280px' }}
            />
          </div>

          {loading && !techs && <Loading />}
          {techs && filteredTechs.length === 0 && (
            <Empty title="No technicians match filters">Clear filters to see all workforce profiles.</Empty>
          )}
          {techs && filteredTechs.length > 0 && (
            <div className="card table-wrap" style={{ padding: 0 }}>
              <table>
                <thead>
                  <tr>
                    <th>Tech ID &amp; Name</th>
                    <th>Primary Trade &amp; Skills</th>
                    <th>Safety Certifications</th>
                    <th>Assigned Shift</th>
                    <th>Workload</th>
                    <th>Availability</th>
                    <th className="n">Rate</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {filteredTechs.map((t) => {
                    const am = AVAIL_META[t.availability] || AVAIL_META.available
                    const canEditThis = canManage || user?.id === t.user_id
                    return (
                      <tr key={t.id}>
                        <td>
                          <div style={{ fontWeight: 700 }}>{t.name}</div>
                          <div className="small muted" style={{ fontFamily: 'monospace', fontSize: '11px' }}>
                            {t.employee_code} &bull; {t.role.replace('_', ' ')}
                          </div>
                        </td>
                        <td style={{ minWidth: '190px' }}>
                          <div style={{ fontWeight: 600, fontSize: '12.5px', marginBottom: '4px' }}>
                            {t.primary_trade ? t.primary_trade : <span className="muted">Not set</span>}
                          </div>
                          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px' }}>
                            {(t.skills || []).length === 0 ? (
                              <span className="small muted">Not set</span>
                            ) : (
                              t.skills.map((s) => (
                                <span key={s} className="b" style={{ background: 'var(--tint-blue-bg)', color: 'var(--tint-blue-text)', border: '1px solid var(--tint-blue-border)', fontSize: '10.5px' }}>
                                  {s}
                                </span>
                              ))
                            )}
                          </div>
                        </td>
                        <td>
                          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px' }}>
                            {(t.certifications || []).length === 0 ? (
                              <span className="small muted">Not set</span>
                            ) : (
                              t.certifications.map((c) => (
                                <span key={c} className="b" style={{ background: 'var(--tint-green-soft)', color: 'var(--tint-green-text)', border: '1px solid var(--tint-green-border-soft)', fontSize: '10.5px' }}>
                                  ✓ {c}
                                </span>
                              ))
                            )}
                          </div>
                        </td>
                        <td style={{ fontSize: '12.5px' }}>
                          {t.shift_code ? (
                            <>
                              <strong>{t.shift_code}</strong>
                              <div className="small muted" style={{ fontSize: '11px' }}>{t.shift_name}</div>
                            </>
                          ) : (
                            <span className="small muted">Not set</span>
                          )}
                        </td>
                        <td style={{ whiteSpace: 'nowrap', fontSize: '12px' }}>
                          <strong>{t.open_wo_count}</strong> open
                          <div className="small muted" style={{ fontSize: '11px' }}>{t.completed_wo_count} completed</div>
                        </td>
                        <td>
                          <span className="b" style={{ background: am.bg, color: am.color, border: `1px solid ${am.border}`, fontSize: '11px' }}>
                            {am.label}
                          </span>
                        </td>
                        <td className="n">
                          {t.hourly_rate && Number(t.hourly_rate) > 0 ? `₹${t.hourly_rate}/h` : <span className="small muted">Not set</span>}
                        </td>
                        <td style={{ textAlign: 'right' }}>
                          {canEditThis && (
                            <button
                              type="button"
                              className="bt"
                              style={{ fontSize: '11.5px', padding: '4px 10px' }}
                              onClick={() => setEditingTech(t)}
                            >
                              {canManage ? 'Edit Profile' : 'Set Status'}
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
        </>
      )}

      {/* TAB 2: SHIFT MANAGEMENT (SCR-036) */}
      {tab === 'shifts' && (
        allShifts.length === 0 ? (
          <Empty title="No shift assigned">No shift is currently assigned to your profile.</Empty>
        ) : (
          <div className="card table-wrap" style={{ padding: 0 }}>
            <table>
              <thead>
                <tr>
                  <th>Shift Code</th>
                  <th>Shift Name</th>
                  <th>Timing</th>
                  <th>Supervisor</th>
                  <th className="n">Assigned Technicians</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {allShifts.map((s) => (
                  <tr key={s.id}>
                    <td style={{ fontFamily: 'monospace', fontWeight: 700 }}>{s.code}</td>
                    <td><strong>{s.name}</strong></td>
                    <td style={{ fontFamily: 'monospace' }}>{s.start_time} – {s.end_time}</td>
                    <td>{s.supervisor_name || '—'}</td>
                    <td className="n"><strong>{s.technician_count}</strong></td>
                    <td>
                      <span className="b" style={{ background: s.active ? 'var(--tint-green-bg)' : 'var(--surface-soft)', color: s.active ? 'var(--tint-green-text)' : 'var(--mu)' }}>
                        {s.active ? 'Active' : 'Inactive'}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )
      )}

      {/* TAB 3: WORK ORDER DISPATCH & BALANCING (SCR-035) */}
      {tab === 'dispatch' && (
        <div className="card table-wrap" style={{ padding: 0 }}>
          {openJobs.length === 0 ? (
            <Empty title="No open Work Orders to dispatch">All active jobs are closed.</Empty>
          ) : (
            <table>
              <thead>
                <tr>
                  <th>WO #</th>
                  <th>Equipment &amp; Task</th>
                  <th>Priority</th>
                  <th>Status</th>
                  <th>Assigned Lead / Crew</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {openJobs.map((j) => (
                  <tr key={j.id}>
                    <td>
                      <Link to={`/jobs/${j.id}`} style={{ fontFamily: 'monospace', fontWeight: 700 }}>
                        {j.wo_number || `WO-${j.id}`}
                      </Link>
                    </td>
                    <td>
                      <strong>{j.title}</strong>
                      <div className="small muted">{j.asset?.name} ({j.asset?.code})</div>
                    </td>
                    <td style={{ textTransform: 'capitalize', fontWeight: 600 }}>{j.priority}</td>
                    <td><StatusBadge status={j.status} /></td>
                    <td style={{ fontSize: '12.5px' }}>
                      {j.assigned_to_name ? (
                        <strong>👤 {j.assigned_to_name}</strong>
                      ) : (
                        <span style={{ color: '#b91c1c', fontWeight: 600 }}>⚠ Unassigned</span>
                      )}
                      {(j.assignments || []).length > 1 && (
                        <div className="small muted">+{j.assignments.length - 1} helper(s)</div>
                      )}
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      {canDispatch && (
                        <button
                          type="button"
                          className="bt p"
                          style={{ fontSize: '11.5px', padding: '4px 10px' }}
                          onClick={() => setAssigningJob(j)}
                        >
                          Assign Crew
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}

      {/* EDIT TECHNICIAN PROFILE MODAL */}
      {editingTech && (
        <TechEditModal
          tech={editingTech}
          shifts={allShifts}
          canManage={canManage}
          onClose={() => setEditingTech(null)}
          onSaved={() => {
            setEditingTech(null)
            reloadAll()
            toast('Technician profile updated.', 'ok')
          }}
        />
      )}

      {/* NEW SHIFT MODAL */}
      {showShiftModal && (
        <ShiftModal
          onClose={() => setShowShiftModal(false)}
          onSaved={() => {
            setShowShiftModal(false)
            reloadAll()
            toast('Shift created.', 'ok')
          }}
        />
      )}

      {/* SMART CREW DISPATCH MODAL (SCR-035) */}
      {assigningJob && (
        <DispatchModal
          job={assigningJob}
          onClose={() => setAssigningJob(null)}
          onSaved={() => {
            setAssigningJob(null)
            reloadAll()
            toast('Technician assigned & notified.', 'ok')
          }}
        />
      )}
    </div>
  )
}

function TechEditModal({ tech, shifts, canManage, onClose, onSaved }) {
  const [trade, setTrade] = useState(tech.primary_trade || '')
  const [skillsText, setSkillsText] = useState((tech.skills || []).join(', '))
  const [certsText, setCertsText] = useState((tech.certifications || []).join(', '))
  const [shiftId, setShiftId] = useState(tech.shift_id ? String(tech.shift_id) : '')
  const [availability, setAvailability] = useState(tech.availability || 'available')
  const [rate, setRate] = useState(tech.hourly_rate && Number(tech.hourly_rate) > 0 ? String(tech.hourly_rate) : '')
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  const handleSubmit = async (e) => {
    e.preventDefault()
    setSaving(true)
    setErr('')
    try {
      const payload = canManage
        ? {
            primary_trade: trade,
            skills: skillsText.split(',').map((s) => s.trim()).filter(Boolean),
            certifications: certsText.split(',').map((s) => s.trim()).filter(Boolean),
            shift_id: shiftId ? Number(shiftId) : null,
            availability,
            hourly_rate: rate === '' ? 0 : (parseFloat(rate) || 0),
          }
        : { availability }
      await api.put(`/api/technicians/${tech.user_id}`, payload)
      onSaved()
    } catch (ex) {
      setErr(ex.message || 'Failed to update profile')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title={`Technician Profile: ${tech.name}`} onClose={onClose}>
      <form onSubmit={handleSubmit} style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <ErrorNote error={err} />
        <div className="grid2" style={{ gap: '12px' }}>
          <div className="field" style={{ marginBottom: 0 }}>
            <label>Availability Status</label>
            <select value={availability} onChange={(e) => setAvailability(e.target.value)}>
              <option value="available">Available</option>
              <option value="busy">Busy on Job</option>
              <option value="off_shift">Off-Shift</option>
              <option value="on_leave">On Leave</option>
            </select>
          </div>
          {canManage && (
            <div className="field" style={{ marginBottom: 0 }}>
              <label>Assigned Shift</label>
              <select value={shiftId} onChange={(e) => setShiftId(e.target.value)}>
                <option value="">Unassigned</option>
                {shifts.map((s) => (
                  <option key={s.id} value={s.id}>{s.code} — {s.name}</option>
                ))}
              </select>
            </div>
          )}
        </div>

        {canManage && (
          <>
            <div className="grid2" style={{ gap: '12px' }}>
              <div className="field" style={{ marginBottom: 0 }}>
                <label>Primary Trade</label>
                <select value={trade} onChange={(e) => setTrade(e.target.value)}>
                  <option value="">Not set</option>
                  {TRADES.map((tr) => (
                    <option key={tr} value={tr}>{tr}</option>
                  ))}
                </select>
              </div>
              <div className="field" style={{ marginBottom: 0 }}>
                <label>Hourly Labour Rate (₹/h)</label>
                <input type="number" min="0" placeholder="Not set" value={rate} onChange={(e) => setRate(e.target.value)} />
              </div>
            </div>
            <div className="field" style={{ marginBottom: 0 }}>
              <label>Skills</label>
              <input type="text" value={skillsText} onChange={(e) => setSkillsText(e.target.value)} />
            </div>
            <div className="field" style={{ marginBottom: 0 }}>
              <label>Safety Certifications</label>
              <input type="text" value={certsText} onChange={(e) => setCertsText(e.target.value)} />
            </div>
          </>
        )}

        <div className="row" style={{ justifyContent: 'flex-end', marginTop: '4px', gap: '8px' }}>
          <button type="button" className="bt" onClick={onClose}>Cancel</button>
          <button type="submit" className="bt p" disabled={saving}>{saving ? 'Saving…' : 'Save Profile'}</button>
        </div>
      </form>
    </Modal>
  )
}

function ShiftModal({ onClose, onSaved }) {
  const [f, setF] = useState({ code: '', name: '', start_time: '06:00', end_time: '14:00', supervisor_name: '' })
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  const handleSubmit = async (e) => {
    e.preventDefault()
    setSaving(true)
    setErr('')
    try {
      await api.post('/api/shifts', f)
      onSaved()
    } catch (ex) {
      setErr(ex.message || 'Failed to create shift')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title="Create Factory Shift (SCR-036)" onClose={onClose}>
      <form onSubmit={handleSubmit} style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <ErrorNote error={err} />
        <div className="grid2" style={{ gap: '12px' }}>
          <div className="field" style={{ marginBottom: 0 }}>
            <label>Shift Code *</label>
            <input required placeholder="e.g. SHIFT-D" value={f.code} onChange={(e) => setF({ ...f, code: e.target.value })} />
          </div>
          <div className="field" style={{ marginBottom: 0 }}>
            <label>Shift Name *</label>
            <input required placeholder="e.g. Weekend Maintenance Shift" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
          </div>
          <div className="field" style={{ marginBottom: 0 }}>
            <label>Start Time *</label>
            <input required type="time" value={f.start_time} onChange={(e) => setF({ ...f, start_time: e.target.value })} />
          </div>
          <div className="field" style={{ marginBottom: 0 }}>
            <label>End Time *</label>
            <input required type="time" value={f.end_time} onChange={(e) => setF({ ...f, end_time: e.target.value })} />
          </div>
        </div>
        <div className="field" style={{ marginBottom: 0 }}>
          <label>Shift Supervisor</label>
          <input type="text" placeholder="e.g. Anita Manager" value={f.supervisor_name} onChange={(e) => setF({ ...f, supervisor_name: e.target.value })} />
        </div>
        <div className="row" style={{ justifyContent: 'flex-end', marginTop: '4px', gap: '8px' }}>
          <button type="button" className="bt" onClick={onClose}>Cancel</button>
          <button type="submit" className="bt p" disabled={saving}>{saving ? 'Saving…' : 'Create Shift'}</button>
        </div>
      </form>
    </Modal>
  )
}

function DispatchModal({ job, onClose, onSaved }) {
  const { data: candidates, loading } = useLoad(() => api.get(`/api/technicians?job_id=${job.id}`), [job.id])
  const [userId, setUserId] = useState('')
  const [roleInJob, setRoleInJob] = useState('lead')
  const [notes, setNotes] = useState('')
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  useEffect(() => {
    if (candidates?.length && !userId) {
      setUserId(String(candidates[0].user_id))
    }
  }, [candidates, userId])

  const handleSubmit = async (e) => {
    e.preventDefault()
    setSaving(true)
    setErr('')
    try {
      await api.post(`/api/jobs/${job.id}/assignments`, {
        user_id: Number(userId),
        role_in_job: roleInJob,
        notes,
      })
      onSaved()
    } catch (ex) {
      setErr(ex.message || 'Failed to assign technician')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title={`Assign Crew: ${job.wo_number || '#' + job.id}`} onClose={onClose}>
      <form onSubmit={handleSubmit} style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <ErrorNote error={err} />
        <div className="small muted">{job.title} &bull; {job.asset?.name}</div>
        {loading && <Loading />}
        <div className="field" style={{ marginBottom: 0 }}>
          <label>Recommended Technician (Ranked by Skill &amp; Availability)</label>
          <select required value={userId} onChange={(e) => setUserId(e.target.value)}>
            {(candidates || []).map((t) => (
              <option key={t.user_id} value={t.user_id}>
                {t.name} — {t.primary_trade || 'Not set'} ({t.shift_code || 'No shift'} • {t.availability} • {t.open_wo_count} open)
              </option>
            ))}
          </select>
        </div>
        <div className="grid2" style={{ gap: '12px' }}>
          <div className="field" style={{ marginBottom: 0 }}>
            <label>Role on Work Order</label>
            <select value={roleInJob} onChange={(e) => setRoleInJob(e.target.value)}>
              <option value="lead">Lead Technician</option>
              <option value="helper">Helper / Support</option>
              <option value="inspector">Safety / QA Inspector</option>
            </select>
          </div>
          <div className="field" style={{ marginBottom: 0 }}>
            <label>Dispatch Note</label>
            <input type="text" placeholder="e.g. Check hydraulic seal first" value={notes} onChange={(e) => setNotes(e.target.value)} />
          </div>
        </div>
        <div className="row" style={{ justifyContent: 'flex-end', marginTop: '4px', gap: '8px' }}>
          <button type="button" className="bt" onClick={onClose}>Cancel</button>
          <button type="submit" className="bt p" disabled={saving || !userId}>{saving ? 'Assigning…' : 'Assign & Notify'}</button>
        </div>
      </form>
    </Modal>
  )
}
