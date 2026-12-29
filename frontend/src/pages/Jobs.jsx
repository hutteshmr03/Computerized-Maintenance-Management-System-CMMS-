import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../auth.jsx'
import { Empty, ErrorNote, JobRow, Loading, PaginationBar, useLoad } from '../ui.jsx'

const PAGE_SIZE = 100

const FILTERS = [
  ['open', 'Open'],
  ['approval', 'Needs approval'],
  ['mine', 'Assigned to me'],
  ['repair', 'Repairs'],
  ['scheduled', 'Scheduled service'],
  ['completed', 'Completed'],
  ['all', 'All'],
]

export default function Jobs() {
  const { user, can } = useAuth()
  const [params, setParams] = useSearchParams()
  const filter = params.get('filter') || 'open'
  const [page, setPage] = useState(0)

  useEffect(() => {
    setPage(0)
  }, [filter])

  const queryPath = (() => {
    const p = new URLSearchParams()
    if (filter === 'open') p.set('status', 'open')
    else if (filter === 'approval') p.set('status', 'sent_for_approval')
    else if (filter === 'mine') {
      p.set('status', 'open')
      if (user?.id) p.set('assigned_to', String(user.id))
    } else if (filter === 'repair') p.set('job_type', 'repair')
    else if (filter === 'scheduled') p.set('job_type', 'scheduled')
    else if (filter === 'completed') p.set('status', 'completed')
    else if (filter === 'warranty') p.set('warranty', 'true')
    const qs = p.toString()
    return qs ? `/api/jobs?${qs}` : '/api/jobs'
  })()

  const { data: pageData, error, loading } = useLoad(
    () => api.getPage(queryPath, { limit: PAGE_SIZE, offset: page * PAGE_SIZE }),
    [queryPath, page],
  )
  const reqs = useLoad(() => api.getPage('/api/requests?status=submitted', { limit: 1, offset: 0 }).catch(() => ({ total: 0, items: [] })), [])
  const pendingReqCount = reqs.data?.total ?? 0
  const rows = pageData?.items || []
  const total = pageData?.total ?? rows.length

  return (
    <div>
      <div className="page-head">
        <div><h1>Jobs</h1><p className="lead">Repairs and scheduled servicing.</p></div>
        <div className="row right" style={{ gap: '8px' }}>
          <Link className="btn" to="/workforce">
            Workforce &amp; Shifts
          </Link>
          <Link className="btn" to="/plans">
            PM Plans
          </Link>
          <Link className="btn" to="/breakdowns">
            Breakdown &amp; RCA
          </Link>
          <Link className="btn" to="/breakdowns?tab=requests">
            Operator Requests{pendingReqCount > 0 ? ` (${pendingReqCount})` : ''}
          </Link>
          {can('job.create') && <Link className="btn primary" to="/jobs/new">New job</Link>}
        </div>
      </div>
      <div className="chips" role="group" aria-label="Filter jobs">
        {FILTERS.map(([k, label]) => (
          <button key={k} className="chip" aria-pressed={filter === k} onClick={() => setParams(k === 'open' ? {} : { filter: k })}>{label}</button>
        ))}
        {filter === 'warranty' && <button className="chip" aria-pressed>Repairs under warranty</button>}
      </div>
      <ErrorNote error={error} />
      {loading && !pageData && <Loading />}
      {pageData && rows.length === 0 && <Empty title="No jobs here">Try another filter, or create a new job.</Empty>}
      <div className="tickets">{rows.map((j) => <JobRow key={j.id} job={j} />)}</div>
      <PaginationBar page={page} pageSize={PAGE_SIZE} total={total} onPageChange={setPage} itemLabel="jobs" />
    </div>
  )
}
