import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, resolveUrl } from '../api'
import { useAuth } from '../auth.jsx'
import Part11SignModal from '../Part11SignModal.jsx'
import {
  Empty,
  ErrorNote,
  Loading,
  Modal,
  PaginationBar,
  fmtDate,
  fmtDateTime,
  useLoad,
  useToast,
} from '../ui.jsx'

const PAGE_SIZE = 100

const DOC_TYPES = {
  manual: { label: 'Manual', bg: 'var(--tint-blue-bg)', color: 'var(--tint-blue-text)' },
  ce_certificate: { label: 'CE Certificate', bg: 'var(--tint-green-bg)', color: 'var(--tint-green-text)' },
  calibration: { label: 'Calibration', bg: 'var(--tint-violet-bg)', color: 'var(--tint-violet-text)' },
  schematic: { label: 'Schematic', bg: 'var(--tint-amber-bg)', color: 'var(--tint-amber-text)' },
  report: { label: 'Report', bg: 'var(--surface-soft)', color: 'var(--mu)' },
}

const SOP_STATUS = {
  approved: { label: 'Approved', bg: 'var(--tint-green-bg)', color: 'var(--tint-green-text)', border: 'var(--tint-green-border)' },
  draft: { label: 'Draft / Review', bg: 'var(--tint-amber-bg)', color: 'var(--tint-amber-text)', border: 'var(--tint-amber-border)' },
  rejected: { label: 'Rejected', bg: 'var(--tint-red-bg, #fee2e2)', color: 'var(--tint-red-text, #b91c1c)', border: 'var(--tint-red-border, #fca5a5)' },
  archived: { label: 'Archived', bg: 'var(--surface-soft)', color: 'var(--mu)', border: 'var(--border-subtle)' },
}

function fmtSize(bytes) {
  const b = Number(bytes || 0)
  if (b >= 1048576) return `${(b / 1048576).toFixed(1)} MB`
  if (b >= 1024) return `${Math.round(b / 1024)} KB`
  return `${b} B`
}

export default function Documents() {
  const { user, can } = useAuth()
  const toast = useToast()
  const canUpload = can('doc.manage')
  const canApproveSop = can('sop.approve')
  const norm = (v) => String(v || '').trim().replace(/\s+/g, ' ').toLowerCase()
  const isSelfAuthored = (s) => {
    if (!s) return false
    if (user?.id != null) {
      if (s.author_id != null && s.author_id === user.id) return true
      if (s.last_edited_by_id != null && s.last_edited_by_id === user.id) return true
      if (Array.isArray(s.contributor_ids) && s.contributor_ids.includes(user.id)) return true
    }
    if (s.author_id == null) {
      const aNorm = norm(s.author_name)
      return Boolean(aNorm && (aNorm === norm(user?.name) || aNorm === norm(user?.full_name)))
    }
    return false
  }

  const [tab, setTab] = useState('docs') // docs | sops
  const [docTypeFilter, setDocTypeFilter] = useState('all')
  const [sopStatusFilter, setSopStatusFilter] = useState('all')
  const [searchTerm, setSearchTerm] = useState('')
  const [docsPageNum, setDocsPageNum] = useState(0)
  const [sopsPageNum, setSopsPageNum] = useState(0)

  const docsQuery = (() => {
    const p = new URLSearchParams()
    if (docTypeFilter && docTypeFilter !== 'all') p.set('doc_type', docTypeFilter)
    if (searchTerm.trim()) p.set('q', searchTerm.trim())
    const qs = p.toString()
    return qs ? `/api/documents?${qs}` : '/api/documents'
  })()

  const sopsQuery = (() => {
    const p = new URLSearchParams()
    if (sopStatusFilter && sopStatusFilter !== 'all') p.set('status', sopStatusFilter)
    if (searchTerm.trim()) p.set('q', searchTerm.trim())
    const qs = p.toString()
    return qs ? `/api/sops?${qs}` : '/api/sops'
  })()

  const { data: docsPageData, error, loading, reload } = useLoad(
    () => api.getPage(docsQuery, { limit: PAGE_SIZE, offset: docsPageNum * PAGE_SIZE }),
    [docsQuery, docsPageNum],
  )
  const docsData = docsPageData?.data
  const totalDocs = docsPageData?.total ?? (docsData?.items?.length || 0)

  const { data: sopsPageData, reload: reloadSops } = useLoad(
    () => api.getPage(sopsQuery, { limit: PAGE_SIZE, offset: sopsPageNum * PAGE_SIZE }),
    [sopsQuery, sopsPageNum],
  )
  const sops = sopsPageData?.items
  const totalSops = sopsPageData?.total ?? (sops?.length || 0)
  const { data: assets } = useLoad(() => api.getAll('/api/assets'), [])

  const [showUploadModal, setShowUploadModal] = useState(false)
  const [showSopModal, setShowSopModal] = useState(false)
  const [viewSopId, setViewSopId] = useState(null)
  const [editSopRef, setEditSopRef] = useState(null)
  const [sopVersions, setSopVersions] = useState([])
  const [approveSopRef, setApproveSopRef] = useState(null)
  const [approvingSop, setApprovingSop] = useState(false)
  const [rejectSopRef, setRejectSopRef] = useState(null)

  const resolveSopRef = (ref) => {
    if (!ref) return null
    const sop = (sops || []).find((s) => s.id === ref.sopId)
    if (!sop) return null
    const rev = ref.revisionId && sop.pending_revision?.id === ref.revisionId ? sop.pending_revision : null
    if (ref.revisionId && !rev) return null
    const activeTarget = rev || sop
    const hasPinned = ref.contentRev !== undefined || ref.version !== undefined
    const isStale = hasPinned && (
      (ref.contentRev !== undefined && activeTarget.content_rev !== ref.contentRev) ||
      (ref.version !== undefined && activeTarget.version !== ref.version)
    )
    return {
      sop,
      revision: rev,
      revisionId: rev?.id || null,
      targetVersion: ref.version !== undefined ? ref.version : activeTarget.version,
      contentRev: 'contentRev' in ref ? ref.contentRev : undefined,
      isStale,
    }
  }

  const viewSop = viewSopId != null ? ((sops || []).find((s) => s.id === viewSopId) || null) : null
  const approveSopTarget = resolveSopRef(approveSopRef)
  const rejectSopTarget = resolveSopRef(rejectSopRef)
  const editSopTarget = resolveSopRef(editSopRef)

  const reloadAll = () => {
    reload()
    reloadSops()
  }

  useEffect(() => {
    const onFocusOrVisible = () => {
      if (document.visibilityState === 'hidden' || tab !== 'sops') return
      reloadSops()
    }
    window.addEventListener('focus', onFocusOrVisible)
    document.addEventListener('visibilitychange', onFocusOrVisible)
    return () => {
      window.removeEventListener('focus', onFocusOrVisible)
      document.removeEventListener('visibilitychange', onFocusOrVisible)
    }
  }, [reloadSops, tab])

  useEffect(() => {
    if (!Array.isArray(sops)) return
    if (viewSopId != null && !sops.some((s) => s.id === viewSopId)) {
      setViewSopId(null)
    }
    const checkPinnedModal = (ref, setter) => {
      if (!ref) return
      const sop = sops.find((s) => s.id === ref.sopId)
      if (!sop) {
        setter(null)
        return
      }
      const rev = ref.revisionId && sop.pending_revision?.id === ref.revisionId ? sop.pending_revision : null
      if (ref.revisionId && !rev) {
        setter(null)
        toast('This SOP was changed since you opened it. Review the latest version and try again.', 'bad')
        reloadAll()
        return
      }
      const activeTarget = rev || sop
      const changed = (
        (ref.contentRev !== undefined && activeTarget.content_rev !== ref.contentRev) ||
        (ref.version !== undefined && activeTarget.version !== ref.version)
      )
      if (changed) {
        setter(null)
        toast('This SOP was changed since you opened it. Review the latest version and try again.', 'bad')
        reloadAll()
      }
    }
    checkPinnedModal(approveSopRef, setApproveSopRef)
    checkPinnedModal(rejectSopRef, setRejectSopRef)
    if (editSopRef) {
      const sop = sops.find((s) => s.id === editSopRef.sopId)
      if (!sop || (editSopRef.revisionId && sop.pending_revision?.id !== editSopRef.revisionId)) {
        setEditSopRef(null)
      }
    }
  }, [sops, viewSopId, approveSopRef, rejectSopRef, editSopRef])

  useEffect(() => {
    if (!viewSop?.id) {
      setSopVersions([])
      return
    }
    api.get(`/api/sops/${viewSop.id}/versions`).then(setSopVersions).catch(() => setSopVersions([]))
  }, [viewSop?.id, viewSop?.updated_at, viewSop?.content_rev, viewSop?.pending_revision?.updated_at, viewSop?.pending_revision?.content_rev])

  const executeSopAction = async (sopId, action, payload = {}) => {
    try {
      const res = await api.post(`/api/sops/${sopId}/action/${action}`, payload)
      toast(`SOP ${res.sop_code} is now ${res.status} (v${res.version}).`, 'ok')
      setApproveSopRef(null)
      setRejectSopRef(null)
      if (viewSopId === sopId) {
        setViewSopId(null)
      }
      reloadAll()
    } catch (e) {
      if (e?.status === 404 || e?.status === 409) {
        toast(
          e?.status === 404 ? 'This SOP is no longer on the server. Refreshing list…' : (e.message || 'Failed to update SOP'),
          'bad',
        )
        setApproveSopRef(null)
        setRejectSopRef(null)
        setViewSopId(null)
        reloadAll()
        return
      } else {
        toast(e.message || 'Failed to update SOP', 'bad')
      }
      throw e
    }
  }

  const handleSopAction = (sopId, action, revision = null, sourceSop = null) => {
    const parentSop = sourceSop || (sops || []).find((s) => s.id === sopId) || viewSop
    const targetRev = revision || (parentSop?.pending_revision?.status === 'draft' ? parentSop.pending_revision : null)
    const targetObj = targetRev || parentSop
    const contentRev = targetObj?.content_rev
    const version = targetObj?.version
    if (action === 'approve' && user?.require_part11_esig !== false) {
      setApproveSopRef({
        sopId,
        revisionId: targetRev?.id || null,
        contentRev: contentRev ?? null,
        version: version ?? null,
      })
      return
    }
    const payload = {}
    if (revision?.id) payload.revision_id = revision.id
    if ((action === 'approve' || action === 'reject') && contentRev != null) payload.content_rev = contentRev
    executeSopAction(sopId, action, payload).catch(() => {})
  }

  const sum = docsData?.summary || {}
  const allDocs = docsData?.items || []
  const allSops = sops || []

  const filteredDocs = allDocs.filter((d) => {
    const q = searchTerm.trim().toLowerCase()
    const matchType = docTypeFilter === 'all' || d.doc_type === docTypeFilter
    const matchQ =
      !q ||
      d.title?.toLowerCase().includes(q) ||
      d.asset_name?.toLowerCase().includes(q) ||
      d.asset_code?.toLowerCase().includes(q) ||
      d.notes?.toLowerCase().includes(q)
    return matchType && matchQ
  })

  const filteredSops = allSops.filter((s) => {
    const q = searchTerm.trim().toLowerCase()
    const rev = s.pending_revision
    const matchSt =
      sopStatusFilter === 'all' ||
      s.status === sopStatusFilter ||
      ((sopStatusFilter === 'draft' || sopStatusFilter === 'rejected') && rev?.status === sopStatusFilter)
    const matchQ =
      !q ||
      s.sop_code?.toLowerCase().includes(q) ||
      s.title?.toLowerCase().includes(q) ||
      rev?.title?.toLowerCase().includes(q) ||
      s.category?.toLowerCase().includes(q)
    return matchSt && matchQ
  })

  return (
    <div className="stack" style={{ maxWidth: '100%' }}>
      {/* Header */}
      <div className="row" style={{ justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '12px' }}>
        <div>
          <h1 style={{ margin: 0, fontSize: '1.5rem', fontWeight: 700 }}>
            Document &amp; SOP Vault
          </h1>
          <p className="muted" style={{ margin: '4px 0 0 0', fontSize: '12.5px' }}>
            Controlled equipment manuals, CE certificates, schematics &amp; Standard Operating Procedures with version control (SCR-053 &amp; SCR-054).
          </p>
        </div>

        <div className="row" style={{ gap: '8px', flexWrap: 'wrap' }}>
          {canUpload && (
            <button type="button" className="bt" onClick={() => setShowUploadModal(true)}>
              + Upload Document
            </button>
          )}
          {canUpload && (
            <button type="button" className="bt p" style={{ fontWeight: 600 }} onClick={() => setShowSopModal(true)}>
              + Author New SOP
            </button>
          )}
        </div>
      </div>

      {/* KPI Strip */}
      <div className="kpi-grid">
        <div className="kp" style={{ borderTopColor: '#2563eb' }}>
          <span>Controlled Documents</span>
          <b>{sum.total_docs ?? allDocs.length}</b>
          <div className="small muted">{sum.manuals_count ?? 0} manuals &amp; schematics</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#059669' }}>
          <span>Approved SOPs</span>
          <b>{sum.approved_sops ?? 0}</b>
          <div className="small muted">{sum.total_sops ?? allSops.length} total standard procedures</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#7c3aed' }}>
          <span>Certificates &amp; Calibration</span>
          <b>{sum.certs_count ?? 0}</b>
          <div className="small muted">CE &amp; ISO 17025 compliance files</div>
        </div>
        <div className="kp" style={{ borderTopColor: '#d97706' }}>
          <span>SOPs Under Review</span>
          <b>{allSops.filter((s) => s.status === 'draft' || s.pending_revision?.status === 'draft').length}</b>
          <div className="small muted">Awaiting QA / Manager sign-off</div>
        </div>
      </div>

      {/* Mode Tabs */}
      <div className="chips" role="tablist" aria-label="Document Vault views" style={{ marginBottom: '2px' }}>
        <button type="button" className="chip" aria-pressed={tab === 'docs'} onClick={() => setTab('docs')}>
          📁 Document Register (SCR-053)
        </button>
        <button type="button" className="chip" aria-pressed={tab === 'sops'} onClick={() => setTab('sops')}>
          📘 SOP Management (SCR-054)
        </button>
      </div>

      <ErrorNote error={error} />

      {/* TAB 1: DOCUMENT REGISTER (SCR-053) */}
      {tab === 'docs' && (
        <>
          <div className="tb" style={{ justifyContent: 'space-between', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
            <select value={docTypeFilter} onChange={(e) => { setDocTypeFilter(e.target.value); setDocsPageNum(0) }} style={{ width: 'auto', minWidth: '185px' }}>
              <option value="all">All Document Types</option>
              <option value="manual">Manuals</option>
              <option value="ce_certificate">CE Certificates</option>
              <option value="calibration">Calibration Reports</option>
              <option value="schematic">Schematics / Drawings</option>
              <option value="report">Other Reports</option>
            </select>
            <input
              type="search"
              placeholder="Search document title, machine..."
              value={searchTerm}
              onChange={(e) => { setSearchTerm(e.target.value); setDocsPageNum(0); setSopsPageNum(0) }}
              style={{ minWidth: '240px', maxWidth: '320px' }}
            />
          </div>

          {loading && !docsData && <Loading />}
          {docsData && filteredDocs.length === 0 && (
            <Empty title="No documents match your filter">Upload a manual, schematic, or certificate to populate the vault.</Empty>
          )}
          {docsData && filteredDocs.length > 0 && (
            <div className="card table-wrap" style={{ padding: 0 }}>
              <table>
                <thead>
                  <tr>
                    <th>Document Title</th>
                    <th>Equipment</th>
                    <th>Type</th>
                    <th>Version</th>
                    <th>Size</th>
                    <th>Uploaded</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {filteredDocs.map((d) => {
                    const tm = DOC_TYPES[d.doc_type] || DOC_TYPES.report
                    return (
                      <tr key={d.id}>
                        <td>
                          <strong>{d.title}</strong>
                          {d.notes && <div className="small muted">{d.notes}</div>}
                        </td>
                        <td>
                          <Link to={`/assets/${d.asset_id}`} style={{ fontWeight: 600 }}>{d.asset_name}</Link>
                          <div className="small muted" style={{ fontFamily: 'monospace' }}>{d.asset_code}</div>
                        </td>
                        <td>
                          <span className="b" style={{ background: tm.bg, color: tm.color, fontSize: '11px' }}>
                            {tm.label}
                          </span>
                        </td>
                        <td style={{ fontFamily: 'monospace', fontWeight: 700 }}>v{d.version}</td>
                        <td style={{ fontSize: '12px' }}>{fmtSize(d.file_size_bytes)}</td>
                        <td style={{ fontSize: '12px' }}>
                          {d.uploaded_by}
                          <div className="muted">{fmtDateTime(d.uploaded_at)}</div>
                        </td>
                        <td style={{ textAlign: 'right' }}>
                          <a href={resolveUrl(d.url)} target="_blank" rel="noreferrer" className="bt" style={{ fontSize: '11.5px', padding: '4px 10px', textDecoration: 'none' }}>
                            Open File
                          </a>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
          <PaginationBar page={docsPageNum} pageSize={PAGE_SIZE} total={totalDocs} onPageChange={setDocsPageNum} itemLabel="documents" />
        </>
      )}

      {/* TAB 2: SOP MANAGEMENT (SCR-054) */}
      {tab === 'sops' && (
        <>
          <div className="tb" style={{ justifyContent: 'space-between', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
            <div className="chips" style={{ marginBottom: 0 }}>
              {[
                ['all', 'All SOPs'],
                ['approved', 'Approved'],
                ['draft', 'Draft / Review'],
                ['rejected', 'Rejected'],
                ['archived', 'Archived'],
              ].map(([k, label]) => (
                <button key={k} type="button" className="chip" aria-pressed={sopStatusFilter === k} onClick={() => { setSopStatusFilter(k); setSopsPageNum(0) }}>
                  {label}
                </button>
              ))}
            </div>
            <input
              type="search"
              placeholder="Search SOP code, title, category..."
              value={searchTerm}
              onChange={(e) => { setSearchTerm(e.target.value); setSopsPageNum(0); setDocsPageNum(0) }}
              style={{ minWidth: '240px', maxWidth: '320px' }}
            />
          </div>

          {filteredSops.length === 0 ? (
            <Empty title="No SOPs match your filter">Click + Author New SOP to create a controlled maintenance procedure.</Empty>
          ) : (
            <div className="card table-wrap" style={{ padding: 0 }}>
              <table>
                <thead>
                  <tr>
                    <th>SOP Code</th>
                    <th>Title &amp; Scope</th>
                    <th>Category</th>
                    <th>Version</th>
                    <th>Review Due</th>
                    <th>Status</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {filteredSops.map((s) => {
                    const sm = SOP_STATUS[s.status] || SOP_STATUS.draft
                    const rev = s.pending_revision
                    const revMeta = rev ? (SOP_STATUS[rev.status] || SOP_STATUS.draft) : null
                    const activeDraft = s.status === 'draft' ? s : (rev?.status === 'draft' ? rev : null)
                    const activeRevId = rev?.status === 'draft' ? rev.id : null
                    const hasActiveDraft = Boolean(activeDraft)
                    return (
                      <tr key={s.id}>
                        <td style={{ fontFamily: 'monospace', fontWeight: 700 }}>{s.sop_code}</td>
                        <td>
                          <strong>{s.title}</strong>
                          <div className="small muted">{s.asset_name} &bull; {(s.procedure_steps || []).length} step(s)</div>
                          {rev && (
                            <div className="small muted" style={{ marginTop: '3px' }}>
                              {rev.status === 'draft' ? 'Draft revision' : 'Rejected revision'} v{rev.version} &bull; Author: {rev.author_name}
                            </div>
                          )}
                        </td>
                        <td>{s.category}</td>
                        <td style={{ fontFamily: 'monospace', fontWeight: 700 }}>
                          v{s.version}
                          {rev && (
                            <div className="small muted" style={{ fontWeight: 500 }}>
                              Rev v{rev.version}
                            </div>
                          )}
                        </td>
                        <td style={{ fontSize: '12px' }}>{s.review_due_date ? fmtDate(s.review_due_date) : '—'}</td>
                        <td>
                          <span className="b" style={{ background: sm.bg, color: sm.color, border: `1px solid ${sm.border}`, fontSize: '11px' }}>
                            {sm.label}
                          </span>
                          {s.status === 'approved' && s.approved_by && (
                            <div className="small muted" style={{ marginTop: '3px' }}>
                              Active • By {s.approved_by}
                            </div>
                          )}
                          {s.status === 'rejected' && (
                            <div className="small" style={{ color: 'var(--tint-red-text, #b91c1c)', marginTop: '3px' }}>
                              {s.rejected_by ? `By ${s.rejected_by}` : 'Rejected'}
                              {s.rejection_reason ? ` — ${s.rejection_reason}` : ''}
                            </div>
                          )}
                          {rev && revMeta && (
                            <div style={{ marginTop: '4px' }}>
                              <span className="b" style={{ background: revMeta.bg, color: revMeta.color, border: `1px solid ${revMeta.border}`, fontSize: '10.5px' }}>
                                v{rev.version} {revMeta.label}
                              </span>
                              {rev.status === 'rejected' && (
                                <div className="small" style={{ color: 'var(--tint-red-text, #b91c1c)', marginTop: '2px' }}>
                                  {rev.rejected_by ? `By ${rev.rejected_by}` : 'Rejected'}
                                  {rev.rejection_reason ? ` — ${rev.rejection_reason}` : ''}
                                </div>
                              )}
                            </div>
                          )}
                        </td>
                        <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                          <button type="button" className="bt" style={{ fontSize: '11.5px', padding: '4px 10px', marginRight: '6px' }} onClick={() => setViewSopId(s.id)}>
                            View Steps
                          </button>
                          {canUpload && activeDraft && (
                            <button
                              type="button"
                              className="bt"
                              style={{ fontSize: '11.5px', padding: '4px 10px', marginRight: '6px' }}
                              onClick={() => setEditSopRef({ sopId: s.id, revisionId: activeRevId || null })}
                            >
                              Edit Draft
                            </button>
                          )}
                          {canApproveSop && activeDraft && !isSelfAuthored(activeDraft) && (
                            <button type="button" className="bt p" style={{ fontSize: '11.5px', padding: '4px 10px', marginRight: '6px' }} onClick={() => handleSopAction(s.id, 'approve', activeRevId ? rev : null, s)}>
                              Approve
                            </button>
                          )}
                          {canApproveSop && activeDraft && isSelfAuthored(activeDraft) && (
                            <span className="small muted" style={{ marginRight: '6px' }} title="Another authorized approver must sign off">
                              Peer approval req.
                            </span>
                          )}
                          {canApproveSop && activeDraft && (
                            <button
                              type="button"
                              className="bt"
                              style={{ fontSize: '11.5px', padding: '4px 10px', marginRight: '6px', background: 'var(--bad, #dc2626)', color: '#fff', borderColor: 'var(--bad, #dc2626)' }}
                              onClick={() => setRejectSopRef({
                                sopId: s.id,
                                revisionId: activeRevId || null,
                                contentRev: activeDraft.content_rev ?? null,
                                version: activeDraft.version ?? null,
                              })}
                            >
                              Reject
                            </button>
                          )}
                          {canUpload && !hasActiveDraft && (s.status === 'approved' || s.status === 'rejected') && (
                            <button type="button" className="bt" style={{ fontSize: '11.5px', padding: '4px 10px' }} onClick={() => handleSopAction(s.id, 'revise')}>
                              New Rev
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
          <PaginationBar page={sopsPageNum} pageSize={PAGE_SIZE} total={totalSops} onPageChange={setSopsPageNum} itemLabel="SOPs" />
        </>
      )}

      {showUploadModal && (
        <UploadDocModal
          assets={assets || []}
          onClose={() => setShowUploadModal(false)}
          onSaved={() => {
            setShowUploadModal(false)
            reloadAll()
            toast('Document uploaded to vault.', 'ok')
          }}
        />
      )}

      {showSopModal && (
        <CreateSopModal
          assets={assets || []}
          onClose={() => setShowSopModal(false)}
          onSaved={() => {
            setShowSopModal(false)
            reloadAll()
            toast('SOP created in Draft status.', 'ok')
          }}
        />
      )}

      {viewSop && (
        <Modal title={`${viewSop.sop_code} (v${viewSop.version}) — ${viewSop.title}`} onClose={() => setViewSopId(null)}>
          <div className="stack" style={{ gap: '12px' }}>
            <div style={{ background: 'var(--subtle)', padding: '10px 12px', borderRadius: '8px', fontSize: '12.5px' }}>
              <div>
                <strong>{viewSop.status === 'approved' ? 'Current Approved Version' : 'Status'}:</strong>{' '}
                v{viewSop.version} ({(SOP_STATUS[viewSop.status] || SOP_STATUS.draft).label})
              </div>
              <div><strong>Category:</strong> {viewSop.category} &bull; <strong>Scope:</strong> {viewSop.asset_name}</div>
              <div>
                <strong>Author:</strong> {viewSop.author_name}{' '}
                {viewSop.approved_by ? `• Approved by ${viewSop.approved_by}` : ''}
                {viewSop.status === 'rejected' && viewSop.rejected_by ? `• Rejected by ${viewSop.rejected_by}` : ''}
              </div>
              {viewSop.status === 'rejected' && viewSop.rejection_reason && (
                <div style={{ marginTop: '4px', color: 'var(--tint-red-text, #b91c1c)' }}>
                  <strong>Rejection Reason:</strong> {viewSop.rejection_reason}
                </div>
              )}
            </div>
            {viewSop.pending_revision && (
              <div style={{ background: 'var(--tint-amber-bg)', border: '1px solid var(--tint-amber-border)', borderRadius: '8px', padding: '10px 12px', fontSize: '12.5px' }}>
                <div>
                  <strong>{viewSop.pending_revision.status === 'draft' ? 'Draft Revision Pending Approval' : 'Rejected Working Revision'}:</strong>{' '}
                  v{viewSop.pending_revision.version} ({(SOP_STATUS[viewSop.pending_revision.status] || SOP_STATUS.draft).label})
                </div>
                <div>
                  <strong>Title:</strong> {viewSop.pending_revision.title} &bull; <strong>Category:</strong> {viewSop.pending_revision.category}
                </div>
                <div><strong>Revision Author:</strong> {viewSop.pending_revision.author_name}</div>
                {viewSop.pending_revision.purpose && (
                  <div style={{ marginTop: '4px' }}><strong>Revision Purpose:</strong> {viewSop.pending_revision.purpose}</div>
                )}
                {viewSop.pending_revision.safety_precautions && (
                  <div style={{ marginTop: '4px' }}><strong>Revision Safety / PPE:</strong> {viewSop.pending_revision.safety_precautions}</div>
                )}
                {(viewSop.pending_revision.procedure_steps || []).length > 0 && (
                  <div style={{ marginTop: '6px' }}>
                    <strong>Proposed Revision Steps:</strong>
                    <ol style={{ margin: '4px 0 0', paddingLeft: '20px', display: 'flex', flexDirection: 'column', gap: '2px' }}>
                      {viewSop.pending_revision.procedure_steps.map((st, idx) => (
                        <li key={idx}>{st}</li>
                      ))}
                    </ol>
                  </div>
                )}
                {viewSop.pending_revision.status === 'rejected' && viewSop.pending_revision.rejection_reason && (
                  <div style={{ marginTop: '4px', color: 'var(--tint-red-text, #b91c1c)' }}>
                    <strong>Rejection Reason:</strong> {viewSop.pending_revision.rejection_reason}
                  </div>
                )}
              </div>
            )}
            {viewSop.purpose && (
              <div>
                <div style={{ fontWeight: 700, fontSize: '12.5px' }}>Purpose &amp; Scope</div>
                <p style={{ margin: '4px 0 0', fontSize: '13px' }}>{viewSop.purpose}</p>
              </div>
            )}
            {viewSop.safety_precautions && (
              <div style={{ background: 'var(--tint-amber-bg)', border: '1px solid var(--tint-amber-border)', borderRadius: '6px', padding: '8px 12px' }}>
                <div style={{ fontWeight: 700, fontSize: '12px', color: 'var(--tint-amber-text)' }}>⚠️ Mandatory Safety / PPE Precautions</div>
                <div style={{ fontSize: '12.5px', marginTop: '3px' }}>{viewSop.safety_precautions}</div>
              </div>
            )}
            <div>
              <div style={{ fontWeight: 700, fontSize: '12.5px', marginBottom: '6px' }}>Standard Procedure Steps</div>
              <ol style={{ margin: 0, paddingLeft: '20px', fontSize: '13px', display: 'flex', flexDirection: 'column', gap: '4px' }}>
                {(viewSop.procedure_steps || []).map((st, idx) => (
                  <li key={idx}>{st}</li>
                ))}
              </ol>
            </div>
            {sopVersions.length > 0 && (
              <div style={{ background: 'var(--subtle)', border: '1px solid var(--bd)', borderRadius: '6px', padding: '10px 12px' }}>
                <div style={{ fontWeight: 700, fontSize: '12px', marginBottom: '6px' }}>Immutable Revision History</div>
                <div className="stack" style={{ gap: '4px', fontSize: '12px' }}>
                  {sopVersions.map((ver) => (
                    <div key={ver.id} className="row" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: '6px' }}>
                      <span>
                        <strong>v{ver.version}</strong> ({ver.status}) {ver.approved_by ? `• Approved by ${ver.approved_by}` : ''}
                        {ver.change_notes ? ` — ${ver.change_notes}` : ''}
                      </span>
                      <span className="muted">{ver.created_at ? fmtDateTime(ver.created_at) : ''}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}
            <div className="row" style={{ justifyContent: 'flex-end', gap: '8px' }}>
              {canUpload && (viewSop.status === 'draft' || viewSop.pending_revision?.status === 'draft') && (
                <button
                  type="button"
                  className="bt"
                  onClick={() => {
                    const rev = viewSop.pending_revision?.status === 'draft' ? viewSop.pending_revision : null
                    setEditSopRef({ sopId: viewSop.id, revisionId: rev?.id || null })
                    setViewSopId(null)
                  }}
                >
                  {viewSop.pending_revision?.status === 'draft'
                    ? `Edit Draft v${viewSop.pending_revision.version}`
                    : `Edit Draft v${viewSop.version}`}
                </button>
              )}
              {(() => {
                const rev = viewSop.pending_revision
                const draftObj = viewSop.status === 'draft' ? viewSop : (rev?.status === 'draft' ? rev : null)
                const revId = rev?.status === 'draft' ? rev.id : null
                if (!canApproveSop || !draftObj) return null
                return (
                  <>
                    {isSelfAuthored(draftObj) ? (
                      <span className="small muted" style={{ alignSelf: 'center' }} title="Another authorized approver must sign off">
                        Peer approval req.
                      </span>
                    ) : (
                      <button type="button" className="bt p" onClick={() => handleSopAction(viewSop.id, 'approve', revId ? rev : null, viewSop)}>
                        {revId ? `Approve Revision v${draftObj.version}` : 'Approve & Publish SOP'}
                      </button>
                    )}
                    <button
                      type="button"
                      className="bt"
                      style={{ background: 'var(--bad, #dc2626)', color: '#fff', borderColor: 'var(--bad, #dc2626)' }}
                      onClick={() => setRejectSopRef({
                        sopId: viewSop.id,
                        revisionId: revId || null,
                        contentRev: draftObj.content_rev ?? null,
                        version: draftObj.version ?? null,
                      })}
                    >
                      {revId ? `Reject Revision v${draftObj.version}` : 'Reject SOP'}
                    </button>
                  </>
                )
              })()}
              <button type="button" className="bt" onClick={() => setViewSopId(null)}>Close</button>
            </div>
          </div>
        </Modal>
      )}
      {approveSopTarget && !approveSopTarget.isStale && (
        <Part11SignModal
          title={`Approve Controlled SOP — ${approveSopTarget.sop.sop_code}`}
          subtitle={`Sign to approve ${approveSopTarget.sop.sop_code} (v${approveSopTarget.targetVersion || approveSopTarget.sop.version || '1.0'}) for plant use.`}
          defaultMeaning={`Approved controlled SOP ${approveSopTarget.sop.sop_code}`}
          submitLabel="Approve & Sign SOP"
          busy={approvingSop}
          onConfirm={async (sigPayload) => {
            if (approveSopTarget.isStale) return
            setApprovingSop(true)
            try {
              const payload = { ...sigPayload }
              if (approveSopTarget.revisionId) payload.revision_id = approveSopTarget.revisionId
              if (approveSopTarget.contentRev != null) payload.content_rev = approveSopTarget.contentRev
              await executeSopAction(approveSopTarget.sop.id, 'approve', payload)
            } finally {
              setApprovingSop(false)
            }
          }}
          onClose={() => setApproveSopRef(null)}
        />
      )}
      {rejectSopTarget && !rejectSopTarget.isStale && (
        <RejectSopModal
          sop={{ ...rejectSopTarget.sop, _targetVersion: rejectSopTarget.targetVersion }}
          onClose={() => setRejectSopRef(null)}
          onConfirm={async (reason) => {
            if (rejectSopTarget.isStale) return
            const payload = { reason }
            if (rejectSopTarget.revisionId) payload.revision_id = rejectSopTarget.revisionId
            if (rejectSopTarget.contentRev != null) payload.content_rev = rejectSopTarget.contentRev
            await executeSopAction(rejectSopTarget.sop.id, 'reject', payload)
            setRejectSopRef(null)
          }}
        />
      )}
      {editSopTarget && (
        <EditSopDraftModal
          sop={editSopTarget.sop}
          revision={editSopTarget.revision}
          assets={assets || []}
          onClose={() => setEditSopRef(null)}
          onSaved={() => {
            const ver = editSopTarget.revision ? editSopTarget.revision.version : editSopTarget.sop.version
            setEditSopRef(null)
            reloadAll()
            toast(`Saved draft SOP v${ver}.`, 'ok')
          }}
        />
      )}
    </div>
  )
}

function EditSopDraftModal({ sop, revision, assets, onClose, onSaved }) {
  const toast = useToast()
  const target = revision || sop
  const [pinnedContentRev] = useState(() => target?.content_rev ?? null)
  const [f, setF] = useState({
    title: target?.title || '',
    category: target?.category || 'Maintenance',
    asset_id: target?.asset_id ? String(target.asset_id) : '',
    purpose: target?.purpose || '',
    safety_precautions: target?.safety_precautions || '',
    stepsText: (target?.procedure_steps || []).join('\n'),
    review_due_date: target?.review_due_date || '',
  })
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  const submit = async (e) => {
    e.preventDefault()
    setSaving(true)
    setErr('')
    try {
      const payload = {
        title: f.title,
        category: f.category,
        asset_id: f.asset_id ? Number(f.asset_id) : null,
        purpose: f.purpose,
        safety_precautions: f.safety_precautions,
        procedure_steps: f.stepsText.split('\n').map((x) => x.trim()).filter(Boolean),
        review_due_date: f.review_due_date || null,
      }
      if (pinnedContentRev != null) {
        payload.content_rev = pinnedContentRev
      }
      if (revision?.id) {
        await api.put(`/api/sops/${sop.id}/revisions/${revision.id}`, payload)
      } else {
        await api.put(`/api/sops/${sop.id}`, payload)
      }
      onSaved()
    } catch (ex) {
      const msg = ex?.message || 'Failed to save draft SOP'
      setErr(msg)
      if (ex?.status === 409) {
        toast(msg, 'bad')
      }
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title={`Edit Draft ${revision ? 'Revision ' : ''}— ${sop.sop_code} (v${target?.version || '1.0'})`} onClose={onClose}>
      <form onSubmit={submit} style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <ErrorNote error={err} />
        {revision && (
          <div className="small muted">
            Current effective approved version v{sop.version} remains active until this revision is approved.
          </div>
        )}
        <div className="field" style={{ marginBottom: 0 }}>
          <label>SOP Title *</label>
          <input required value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} />
        </div>
        <div className="grid2" style={{ gap: '12px' }}>
          <div className="field" style={{ marginBottom: 0 }}>
            <label>Category</label>
            <select value={f.category} onChange={(e) => setF({ ...f, category: e.target.value })}>
              <option value="Maintenance">Maintenance</option>
              <option value="Safety & LOTO">Safety &amp; LOTO</option>
              <option value="Calibration">Calibration</option>
              <option value="Quality / GMP">Quality / GMP</option>
              <option value="Emergency">Emergency</option>
            </select>
          </div>
          <div className="field" style={{ marginBottom: 0 }}>
            <label>Linked Equipment (Optional)</label>
            <select value={f.asset_id} onChange={(e) => setF({ ...f, asset_id: e.target.value })}>
              <option value="">Plant-Wide Standard</option>
              {assets.map((a) => <option key={a.id} value={a.id}>{a.code} — {a.name}</option>)}
            </select>
          </div>
        </div>
        <div className="grid2" style={{ gap: '12px' }}>
          <div className="field" style={{ marginBottom: 0 }}>
            <label>Purpose &amp; Scope</label>
            <input value={f.purpose} onChange={(e) => setF({ ...f, purpose: e.target.value })} placeholder="Revision scope or objective..." />
          </div>
          <div className="field" style={{ marginBottom: 0 }}>
            <label>Review Due Date</label>
            <input type="date" value={f.review_due_date} onChange={(e) => setF({ ...f, review_due_date: e.target.value })} />
          </div>
        </div>
        <div className="field" style={{ marginBottom: 0 }}>
          <label>Safety / PPE Precautions</label>
          <input value={f.safety_precautions} onChange={(e) => setF({ ...f, safety_precautions: e.target.value })} placeholder="e.g. Wear arc-flash PPE & lock out 415V breaker" />
        </div>
        <div className="field" style={{ marginBottom: 0 }}>
          <label>Procedure Steps (One step per line)</label>
          <textarea rows="4" value={f.stepsText} onChange={(e) => setF({ ...f, stepsText: e.target.value })} />
        </div>
        <div className="row" style={{ justifyContent: 'flex-end', marginTop: '4px', gap: '8px' }}>
          <button type="button" className="bt" onClick={onClose}>Cancel</button>
          <button type="submit" className="bt p" disabled={saving}>{saving ? 'Saving…' : 'Save Draft Changes'}</button>
        </div>
      </form>
    </Modal>
  )
}

function RejectSopModal({ sop, onClose, onConfirm }) {
  const [reason, setReason] = useState('')
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  const submit = async (e) => {
    e.preventDefault()
    const trimmed = reason.trim()
    if (!trimmed) {
      setErr('Please provide a reason for rejecting this SOP.')
      return
    }
    setSaving(true)
    setErr('')
    try {
      await onConfirm(trimmed)
    } catch (ex) {
      setErr(ex.message || 'Failed to reject SOP')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title={`Reject SOP — ${sop.sop_code}`} onClose={onClose}>
      <form onSubmit={submit} className="stack" style={{ gap: '12px' }}>
        <ErrorNote error={err} />
        <div className="small muted">
          {sop.title} (v{sop._targetVersion || sop.version || '1.0'})
        </div>
        <div className="field" style={{ marginBottom: 0 }}>
          <label>Rejection Reason *</label>
          <textarea
            rows="3"
            required
            placeholder="e.g. Missing LOTO isolation step, update safety precautions..."
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
        </div>
        <div className="row" style={{ justifyContent: 'flex-end', gap: '8px' }}>
          <button type="button" className="bt" onClick={onClose}>Cancel</button>
          <button type="submit" className="bt" style={{ background: 'var(--bad, #dc2626)', color: '#fff', borderColor: 'var(--bad, #dc2626)' }} disabled={saving}>
            {saving ? 'Rejecting…' : 'Confirm Reject'}
          </button>
        </div>
      </form>
    </Modal>
  )
}

function UploadDocModal({ assets, onClose, onSaved }) {
  const [assetId, setAssetId] = useState(assets[0]?.id ? String(assets[0].id) : '')
  const [title, setTitle] = useState('')
  const [docType, setDocType] = useState('manual')
  const [version, setVersion] = useState('1.0')
  const [notes, setNotes] = useState('')
  const [file, setFile] = useState(null)
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  const submit = async (e) => {
    e.preventDefault()
    if (!file) {
      setErr('Please choose a file to upload.')
      return
    }
    setSaving(true)
    setErr('')
    try {
      const form = new FormData()
      form.append('file', file)
      form.append('asset_id', assetId)
      form.append('title', title)
      form.append('doc_type', docType)
      form.append('version', version)
      form.append('notes', notes)
      await api.upload('/api/documents', form)
      onSaved()
    } catch (ex) {
      setErr(ex.message || 'Upload failed')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title="Upload Controlled Document (SCR-053)" onClose={onClose}>
      <form onSubmit={submit} style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <ErrorNote error={err} />
        <div className="field" style={{ marginBottom: 0 }}>
          <label>Equipment *</label>
          <select required value={assetId} onChange={(e) => setAssetId(e.target.value)}>
            {assets.map((a) => <option key={a.id} value={a.id}>{a.code} — {a.name}</option>)}
          </select>
        </div>
        <div className="grid2" style={{ gap: '12px' }}>
          <div className="field" style={{ marginBottom: 0 }}><label>Document Title *</label><input required placeholder="e.g. Hydraulic Circuit Diagram" value={title} onChange={(e) => setTitle(e.target.value)} /></div>
          <div className="field" style={{ marginBottom: 0 }}>
            <label>Document Type</label>
            <select value={docType} onChange={(e) => setDocType(e.target.value)}>
              <option value="manual">Equipment Manual</option>
              <option value="ce_certificate">CE Certificate</option>
              <option value="calibration">Calibration Report</option>
              <option value="schematic">Electrical / Hydraulic Schematic</option>
              <option value="report">Inspection Report</option>
            </select>
          </div>
          <div className="field" style={{ marginBottom: 0 }}><label>Version</label><input value={version} onChange={(e) => setVersion(e.target.value)} /></div>
          <div className="field" style={{ marginBottom: 0 }}><label>File *</label><input required type="file" onChange={(e) => setFile(e.target.files?.[0] || null)} /></div>
        </div>
        <div className="field" style={{ marginBottom: 0 }}><label>Notes</label><input value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="Revision notes or standard ref..." /></div>
        <div className="row" style={{ justifyContent: 'flex-end', marginTop: '4px', gap: '8px' }}>
          <button type="button" className="bt" onClick={onClose}>Cancel</button>
          <button type="submit" className="bt p" disabled={saving}>{saving ? 'Uploading…' : 'Upload Document'}</button>
        </div>
      </form>
    </Modal>
  )
}

function CreateSopModal({ assets, onClose, onSaved }) {
  const [f, setF] = useState({ sop_code: '', title: '', category: 'Maintenance', asset_id: '', version: '1.0', purpose: '', safety_precautions: '', stepsText: '' })
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  const submit = async (e) => {
    e.preventDefault()
    setSaving(true)
    setErr('')
    try {
      await api.post('/api/sops', {
        sop_code: f.sop_code,
        title: f.title,
        category: f.category,
        asset_id: f.asset_id ? Number(f.asset_id) : null,
        version: f.version,
        purpose: f.purpose,
        safety_precautions: f.safety_precautions,
        procedure_steps: f.stepsText.split('\n').map((x) => x.trim()).filter(Boolean),
      })
      onSaved()
    } catch (ex) {
      setErr(ex.message || 'Failed to save SOP')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title="Author Standard Operating Procedure (SCR-054)" onClose={onClose}>
      <form onSubmit={submit} style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <ErrorNote error={err} />
        <div className="grid2" style={{ gap: '12px' }}>
          <div className="field" style={{ marginBottom: 0 }}><label>SOP Code *</label><input required placeholder="e.g. SOP-HYD-004" value={f.sop_code} onChange={(e) => setF({ ...f, sop_code: e.target.value })} /></div>
          <div className="field" style={{ marginBottom: 0 }}><label>Version</label><input value={f.version} onChange={(e) => setF({ ...f, version: e.target.value })} /></div>
        </div>
        <div className="field" style={{ marginBottom: 0 }}><label>SOP Title *</label><input required placeholder="e.g. Hydraulic Press Seal Replacement SOP" value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} /></div>
        <div className="grid2" style={{ gap: '12px' }}>
          <div className="field" style={{ marginBottom: 0 }}>
            <label>Category</label>
            <select value={f.category} onChange={(e) => setF({ ...f, category: e.target.value })}>
              <option value="Maintenance">Maintenance</option>
              <option value="Safety & LOTO">Safety &amp; LOTO</option>
              <option value="Calibration">Calibration</option>
              <option value="Quality / GMP">Quality / GMP</option>
              <option value="Emergency">Emergency</option>
            </select>
          </div>
          <div className="field" style={{ marginBottom: 0 }}>
            <label>Linked Equipment (Optional)</label>
            <select value={f.asset_id} onChange={(e) => setF({ ...f, asset_id: e.target.value })}>
              <option value="">Plant-Wide Standard</option>
              {assets.map((a) => <option key={a.id} value={a.id}>{a.code} — {a.name}</option>)}
            </select>
          </div>
        </div>
        <div className="field" style={{ marginBottom: 0 }}><label>Safety / PPE Precautions</label><input value={f.safety_precautions} onChange={(e) => setF({ ...f, safety_precautions: e.target.value })} placeholder="e.g. Wear arc-flash PPE & lock out 415V breaker" /></div>
        <div className="field" style={{ marginBottom: 0 }}><label>Procedure Steps (One step per line)</label><textarea rows="4" value={f.stepsText} onChange={(e) => setF({ ...f, stepsText: e.target.value })} placeholder="Step 1: Isolate power&#10;Step 2: Depressurize line&#10;Step 3: Replace seal" /></div>
        <div className="row" style={{ justifyContent: 'flex-end', marginTop: '4px', gap: '8px' }}>
          <button type="button" className="bt" onClick={onClose}>Cancel</button>
          <button type="submit" className="bt p" disabled={saving}>{saving ? 'Saving…' : 'Save Draft SOP'}</button>
        </div>
      </form>
    </Modal>
  )
}
