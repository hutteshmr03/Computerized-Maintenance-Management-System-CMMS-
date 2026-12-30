import { useEffect, useState, useRef } from 'react'
import { Navigate, NavLink, Outlet, Route, Routes, useLocation, useNavigate, Link } from 'react-router-dom'
import { api, flushOfflineQueue, getOfflineQueue, isOfflineFlushInProgress, setSessionExpiredMessage } from './api'
import { useAuth } from './auth.jsx'
import { Loading, OfflineBanner, PasswordInput, useToast } from './ui.jsx'
import Login from './pages/Login.jsx'
import ResetPassword from './pages/ResetPassword.jsx'
import Home from './pages/Home.jsx'
import Dashboard from './pages/Dashboard.jsx'
import Hierarchy from './pages/Hierarchy.jsx'
import Assets from './pages/Assets.jsx'
import AssetDetail from './pages/AssetDetail.jsx'
import Kanban from './pages/Kanban.jsx'
import Gantt from './pages/Gantt.jsx'
import Plans from './pages/Plans.jsx'
import Jobs from './pages/Jobs.jsx'
import JobNew from './pages/JobNew.jsx'
import JobDetail from './pages/JobDetail.jsx'
import Breakdowns from './pages/Breakdowns.jsx'
import Parts from './pages/Parts.jsx'
import Procurement from './pages/Procurement.jsx'
import Contracts from './pages/Contracts.jsx'
import Transfers from './pages/Transfers.jsx'
import Reports from './pages/Reports.jsx'
import Users from './pages/Users.jsx'
import Audit from './pages/Audit.jsx'
import Scan from './pages/Scan.jsx'
import Calibration from './pages/Calibration.jsx'
import Security from './pages/Security.jsx'
import Workforce from './pages/Workforce.jsx'
import Documents from './pages/Documents.jsx'

function NavIcon({ name }) {
  const props = {
    width: 17,
    height: 17,
    viewBox: '0 0 24 24',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 1.85,
    strokeLinecap: 'round',
    strokeLinejoin: 'round',
    'aria-hidden': true,
  }
  switch (name) {
    case 'home':
      return (
        <svg {...props}>
          <path d="M3 10.5 12 3l9 7.5" />
          <path d="M5 9.5V20a1 1 0 0 0 1 1h4v-6h4v6h4a1 1 0 0 0 1-1V9.5" />
        </svg>
      )
    case 'dashboard':
      return (
        <svg {...props}>
          <rect x="3" y="3" width="7" height="9" rx="1.5" />
          <rect x="14" y="3" width="7" height="5" rx="1.5" />
          <rect x="14" y="12" width="7" height="9" rx="1.5" />
          <rect x="3" y="16" width="7" height="5" rx="1.5" />
        </svg>
      )
    case 'requests':
      return (
        <svg {...props}>
          <path d="M13 2 4 14h7l-1 8 9-12h-7l1-8z" />
        </svg>
      )
    case 'jobs':
      return (
        <svg {...props}>
          <path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z" />
        </svg>
      )
    case 'kanban':
      return (
        <svg {...props}>
          <rect x="3" y="4" width="5" height="16" rx="1" />
          <rect x="10" y="4" width="5" height="11" rx="1" />
          <rect x="17" y="4" width="4" height="14" rx="1" />
        </svg>
      )
    case 'breakdowns':
      return (
        <svg {...props}>
          <path d="M22 12h-4l-3 9L9 3l-3 9H2" />
        </svg>
      )
    case 'plans':
      return (
        <svg {...props}>
          <rect x="3" y="4" width="18" height="18" rx="2" />
          <path d="M16 2v4M8 2v4M3 10h18" />
          <path d="M9 16l2 2 4-4" />
        </svg>
      )
    case 'workforce':
      return (
        <svg {...props}>
          <path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" />
          <circle cx="9" cy="7" r="4" />
          <path d="M22 21v-2a4 4 0 0 0-3-3.87" />
          <path d="M16 3.13a4 4 0 0 1 0 7.75" />
        </svg>
      )
    case 'scan':
      return (
        <svg {...props}>
          <path d="M3 7V5a2 2 0 0 1 2-2h2M17 3h2a2 2 0 0 1 2 2v2M21 17v2a2 2 0 0 1-2 2h-2M7 21H5a2 2 0 0 1-2-2v-2" />
          <path d="M7 12h10" />
        </svg>
      )
    case 'assets':
      return (
        <svg {...props}>
          <rect x="4" y="4" width="16" height="16" rx="2" />
          <rect x="9" y="9" width="6" height="6" />
          <path d="M9 1v3M15 1v3M9 20v3M15 20v3M20 9h3M20 14h3M1 9h3M1 14h3" />
        </svg>
      )
    case 'transfers':
      return (
        <svg {...props}>
          <path d="M17 3l4 4-4 4" />
          <path d="M3 7h18" />
          <path d="M7 21l-4-4 4-4" />
          <path d="M21 17H3" />
        </svg>
      )
    case 'calibration':
      return (
        <svg {...props}>
          <path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6" />
        </svg>
      )
    case 'documents':
      return (
        <svg {...props}>
          <path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1 0-5H20" />
          <path d="M8 7h8M8 11h6" />
        </svg>
      )
    case 'parts':
      return (
        <svg {...props}>
          <path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z" />
          <path d="M3.3 7l8.7 5 8.7-5M12 22V12" />
        </svg>
      )
    case 'procurement':
      return (
        <svg {...props}>
          <circle cx="8" cy="21" r="1" />
          <circle cx="19" cy="21" r="1" />
          <path d="M2.05 2.05h2l2.66 12.42a2 2 0 0 0 2 1.58h9.78a2 2 0 0 0 1.95-1.57l1.65-7.43H5.12" />
        </svg>
      )
    case 'contracts':
      return (
        <svg {...props}>
          <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
          <path d="M14 2v6h6M16 13H8M16 17H8M10 9H8" />
        </svg>
      )
    case 'reports':
      return (
        <svg {...props}>
          <path d="M3 3v18h18" />
          <path d="M18 17V9M13 17V5M8 17v-3" />
        </svg>
      )
    case 'audit':
      return (
        <svg {...props}>
          <rect x="8" y="2" width="8" height="4" rx="1" />
          <path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2" />
          <path d="M9 14l2 2 4-4" />
        </svg>
      )
    case 'users':
      return (
        <svg {...props}>
          <circle cx="12" cy="8" r="4" />
          <path d="M4 21a8 8 0 0 1 16 0" />
        </svg>
      )
    case 'security':
      return (
        <svg {...props}>
          <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
          <path d="M9 12l2 2 4-4" />
        </svg>
      )
    default:
      return null
  }
}

const SIDEBAR_GROUPS = [
  {
    title: 'Overview',
    items: [
      { to: '/', label: 'Home', icon: 'home', end: true, always: true },
      { to: '/dashboard', label: 'Dashboard', icon: 'dashboard', menuKey: 'dashboard' },
    ],
  },
  {
    title: 'Assets & Reliability',
    items: [
      { to: '/assets', label: 'Assets', icon: 'assets', requiredPerms: ['asset.view', 'asset.details', 'asset.create', 'asset.edit', 'asset.delete', 'bom.manage'], matchPrefixes: ['/assets', '/hierarchy'] },
      { to: '/transfers', label: 'Assets Transfer', icon: 'transfers', requiredPerms: ['asset.transfer', 'transfer.decide'] },
      { to: '/calibration', label: 'Calibration', icon: 'calibration', requiredPerms: ['calibration.view', 'calibration.manage'] },
      { to: '/documents', label: 'Documents & SOPs', icon: 'documents', requiredPerms: ['doc.view', 'doc.manage', 'sop.approve'] },
    ],
  },
  {
    title: 'Maintenance Ops',
    items: [
      { to: '/jobs', label: 'Work Orders', icon: 'jobs', requiredPerms: ['job.view', 'job.create', 'job.plan', 'job.send', 'job.approve', 'job.start', 'job.work', 'job.loto_sign', 'job.review', 'job.close'] },
      { to: '/kanban', label: 'Kanban Board', icon: 'kanban', requiredPerms: ['job.view', 'job.create', 'job.plan', 'job.work'], matchPrefixes: ['/kanban', '/gantt'] },
      { to: '/breakdowns', label: 'Breakdowns & Requests', icon: 'breakdowns', requiredPerms: ['job.view', 'job.create', 'job.approve', 'downtime.view', 'downtime.manage'], matchPrefixes: ['/breakdowns', '/requests'] },
      { to: '/plans', label: 'PM Plans & Calendar', icon: 'plans', requiredPerms: ['plan.view', 'plan.manage'] },
      { to: '/workforce', label: 'Workforce & Shifts', icon: 'workforce', requiredPerms: ['workforce.manage', 'workforce.dispatch', 'job.work'] },
    ],
  },
  {
    title: 'Inventory & Buying',
    items: [
      { to: '/parts', label: 'Spare Parts & Stores', icon: 'parts', requiredPerms: ['part.view', 'part.manage'] },
      { to: '/procurement', label: 'Procurement', icon: 'procurement', requiredPerms: ['procurement.view', 'procurement.manage', 'procurement.approve', 'procurement.order', 'procurement.receive'] },
      { to: '/contracts', label: 'Vendors, AMC & Costing', icon: 'contracts', requiredPerms: ['contract.view', 'report.view', 'kpi.view', 'contract.manage'] },
    ],
  },
  {
    title: 'Governance & Admin',
    items: [
      { to: '/reports', label: 'Reports & KPIs', icon: 'reports', requiredPerms: ['report.view', 'report.export', 'kpi.view', 'oee.view'] },
      { to: '/audit', label: 'Audit Log', icon: 'audit', requiredPerms: ['audit.view'] },
      { to: '/users', label: 'Users, Roles & Sites', icon: 'users', requiredPerms: ['user.manage'] },
      { to: '/security', label: 'Security', icon: 'security', menuKey: 'security' },
    ],
  },
]

const ROLE_LABELS = {
  admin: 'Admin',
  super_admin: 'Admin',
  plant_head: 'Plant Head',
  maintenance_manager: 'Maintenance Manager',
  maintenance_engineer: 'Maintenance Engineer',
  technician: 'Technician',
  store_manager: 'Store Manager',
  production_manager: 'Production Manager',
  purchase_manager: 'Purchase Manager',
  quality_manager: 'Quality Manager',
  auditor: 'Auditor',
}

function Shell() {
  const { user, ready, logout, expireSession, can, setUser } = useAuth()
  const loc = useLocation()
  const navigate = useNavigate()
  const toast = useToast()
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem('cmms_sidebar_collapsed') === '1')
  const [mobileOpen, setMobileOpen] = useState(false)
  const [userMenuOpen, setUserMenuOpen] = useState(false)
  const [changePwOpen, setChangePwOpen] = useState(false)
  const [curPw, setCurPw] = useState('')
  const [newPw, setNewPw] = useState('')
  const [confirmPw, setConfirmPw] = useState('')
  const [pwErr, setPwErr] = useState('')
  const [pwSaving, setPwSaving] = useState(false)
  const [expiryBannerDismissed, setExpiryBannerDismissed] = useState(false)
  const [idleWarnOpen, setIdleWarnOpen] = useState(false)
  const [idleSecondsLeft, setIdleSecondsLeft] = useState(60)
  const [logoutConfirmCount, setLogoutConfirmCount] = useState(0)
  const [logoutChecking, setLogoutChecking] = useState(false)
  const userMenuRef = useRef(null)
  const sidebarRef = useRef(null)
  const lastActivityMsRef = useRef(Date.now())
  const lastApiSyncMsRef = useRef(Date.now())
  const lastThrottleMsRef = useRef(0)
  const idleWarnOpenRef = useRef(false)
  idleWarnOpenRef.current = idleWarnOpen

  // Keep-alive heartbeat: pings backend /api/health every 3 minutes to prevent Render free instance sleep
  useEffect(() => {
    const pingBackend = () => {
      if (navigator.onLine) {
        api.get('/api/health').catch(() => {})
      }
    }
    const initialTimer = setTimeout(pingBackend, 15000)
    const interval = setInterval(pingBackend, 180000) // 3 minutes
    return () => {
      clearTimeout(initialTimer)
      clearInterval(interval)
    }
  }, [])

  // Close mobile drawer & user menu on route change, and keep active sidebar item visible
  useEffect(() => {
    setMobileOpen(false)
    setUserMenuOpen(false)
    const raf = requestAnimationFrame(() => {
      sidebarRef.current?.querySelector('.sidebar-link.active')?.scrollIntoView({ block: 'nearest' })
    })
    return () => cancelAnimationFrame(raf)
  }, [loc.pathname])

  // Close user menu on outside click
  useEffect(() => {
    const onDocClick = (e) => {
      if (userMenuRef.current && !userMenuRef.current.contains(e.target)) {
        setUserMenuOpen(false)
      }
    }
    document.addEventListener('mousedown', onDocClick)
    return () => document.removeEventListener('mousedown', onDocClick)
  }, [])

  // Idle session timer, 2-minute UI keep-alive ping, and 60s expiry warning (never logs out while offline)
  useEffect(() => {
    if (!user || user.must_reset_password) return undefined
    lastActivityMsRef.current = Date.now()
    lastApiSyncMsRef.current = Date.now()

    const onActivity = () => {
      if (idleWarnOpenRef.current) return
      const now = Date.now()
      if (now - lastThrottleMsRef.current >= 1000) {
        lastThrottleMsRef.current = now
        lastActivityMsRef.current = now
      }
    }
    const onApiActivity = () => {
      const now = Date.now()
      lastApiSyncMsRef.current = now
      if (!idleWarnOpenRef.current) {
        lastActivityMsRef.current = now
      }
    }

    const events = ['mousemove', 'keydown', 'touchstart', 'scroll']
    events.forEach((ev) => window.addEventListener(ev, onActivity, { passive: true }))
    window.addEventListener('cmms_api_activity', onApiActivity)

    const timer = setInterval(() => {
      if (!navigator.onLine) {
        if (idleWarnOpenRef.current) setIdleWarnOpen(false)
        return
      }
      const timeoutMins = Number(user.session_timeout_minutes) || 30
      const timeoutMs = timeoutMins * 60 * 1000
      const now = Date.now()
      const idleMs = now - lastActivityMsRef.current
      const remainingMs = timeoutMs - idleMs

      if (remainingMs <= 0) {
        setIdleWarnOpen(false)
        setSessionExpiredMessage(`Your session expired after ${timeoutMins} minutes of inactivity. Please log in again.`)
        expireSession()
        navigate('/login', { replace: true })
        return
      }
      if (remainingMs <= 60_000) {
        setIdleSecondsLeft(Math.max(1, Math.min(60, Math.ceil(remainingMs / 1000))))
        setIdleWarnOpen(true)
        return
      }
      if (idleWarnOpenRef.current) {
        setIdleWarnOpen(false)
      }
      if (lastActivityMsRef.current > lastApiSyncMsRef.current && now - lastApiSyncMsRef.current >= 120_000) {
        lastApiSyncMsRef.current = now
        api.post('/api/session/ping').catch(() => {})
      }
    }, 5000)

    return () => {
      events.forEach((ev) => window.removeEventListener(ev, onActivity))
      window.removeEventListener('cmms_api_activity', onApiActivity)
      clearInterval(timer)
    }
  }, [user, expireSession, navigate])

  const handleStayLoggedIn = async () => {
    try {
      await api.post('/api/session/ping')
    } catch { /* 401 handler redirects if already expired */ }
    const now = Date.now()
    lastActivityMsRef.current = now
    lastApiSyncMsRef.current = now
    setIdleWarnOpen(false)
  }

  const handleLogoutRequest = async () => {
    if (logoutChecking) return
    const pending = getOfflineQueue()
    if (!pending.length) {
      logout()
      return
    }
    if (typeof navigator !== 'undefined' && navigator.onLine && !isOfflineFlushInProgress()) {
      setLogoutChecking(true)
      try {
        await flushOfflineQueue()
      } catch { /* remaining items handled by confirmation below */ }
      finally {
        setLogoutChecking(false)
      }
      const remaining = getOfflineQueue()
      if (!remaining.length) {
        logout()
        return
      }
      setLogoutConfirmCount(remaining.length)
      return
    }
    setLogoutConfirmCount(pending.length)
  }

  const handleChangePassword = async (e) => {
    e.preventDefault()
    setPwErr('')
    const pw = newPw.trim()
    if (!curPw.trim()) {
      setPwErr('Current password is required.')
      return
    }
    if (pw.length < 10 || !/[A-Za-z]/.test(pw) || !/\d/.test(pw)) {
      setPwErr('New password must be at least 10 characters and include at least one letter and one digit.')
      return
    }
    if (pw !== confirmPw.trim()) {
      setPwErr('New password and confirmation do not match.')
      return
    }
    setPwSaving(true)
    try {
      const res = await api.post('/api/auth/reset-password', {
        current_password: curPw,
        new_password: pw,
      })
      if (res?.user) setUser(res.user)
      setChangePwOpen(false)
      setCurPw('')
      setNewPw('')
      setConfirmPw('')
      setExpiryBannerDismissed(true)
      toast('Password updated successfully.', 'ok')
    } catch (err) {
      setPwErr(err.message || 'Failed to update password.')
    } finally {
      setPwSaving(false)
    }
  }

  if (!ready) return <div className="page"><Loading /></div>
  if (!user) return <Navigate to="/login" state={{ from: loc.pathname }} replace />
  if (user.must_reset_password) return <Navigate to="/reset-password" replace />

  const userMenus = new Set(user.menu || [])
  const visibleGroups = SIDEBAR_GROUPS.map((g) => ({
    ...g,
    items: g.items.filter((item) => {
      if (item.requiredPerms) {
        return item.requiredPerms.some((p) => can(p))
      }
      return (
        item.always ||
        (item.menuKey && userMenus.has(item.menuKey)) ||
        (item.menuKeys && item.menuKeys.some((k) => userMenus.has(k)))
      )
    }),
  })).filter((g) => g.items.length > 0)

  const handleToggleSidebar = () => {
    if (window.innerWidth <= 900) {
      setMobileOpen((v) => !v)
    } else {
      setCollapsed((v) => {
        const next = !v
        localStorage.setItem('cmms_sidebar_collapsed', next ? '1' : '0')
        return next
      })
    }
  }

  const roleDisplay = ROLE_LABELS[user.role] || user.role.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase())

  return (
    <div className="cmms-layout">
      {/* TOP HEADER (fixed, full width) */}
      <header className="top-header">
        <div style={{ display: 'flex', alignItems: 'center', minWidth: 0 }}>
          <button
            type="button"
            className="sidebar-toggle-btn"
            onClick={handleToggleSidebar}
            aria-label="Toggle navigation sidebar"
            title="Toggle navigation sidebar"
          >
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <line x1="4" y1="7" x2="20" y2="7" />
              <line x1="4" y1="12" x2="20" y2="12" />
              <line x1="4" y1="17" x2="20" y2="17" />
            </svg>
          </button>
          <Link to="/" className="top-header-left" title="Sumant Cloud CMMS">
            <div className="brand-text-wrap">
              <span className="brand-title">Sumant Cloud CMMS</span>
              <span className="brand-subtitle">Equipment Maintenance Management for Manufacturing</span>
            </div>
          </Link>
        </div>

        <div className="top-header-right">
          <div ref={userMenuRef} style={{ position: 'relative' }}>
            <button
              type="button"
              className="role-badge"
              onClick={() => setUserMenuOpen((v) => !v)}
              aria-expanded={userMenuOpen}
              style={{ background: 'transparent', border: 'none', cursor: 'pointer', padding: '4px 6px', borderRadius: '6px' }}
              title={`${user.full_name || user.name} (${roleDisplay}) — Account & password settings`}
            >
              <span className="role-name" style={{ marginLeft: 0 }}>{user.full_name || user.name || roleDisplay} ▾</span>
            </button>
            {userMenuOpen && (
              <div className="bell-popover" style={{ width: '240px' }}>
                <div className="bell-popover-head" style={{ flexDirection: 'column', alignItems: 'flex-start', gap: '2px' }}>
                  <span style={{ fontWeight: 600, fontSize: '13px', color: 'var(--tx)' }}>{user.full_name || user.name}</span>
                  <span className="small muted" style={{ fontSize: '11px' }}>{roleDisplay} · {user.email}</span>
                </div>
                <button
                  type="button"
                  className="bell-popover-item"
                  style={{ width: '100%', textAlign: 'left', background: 'none', border: 'none', cursor: 'pointer', color: 'var(--tx)', fontSize: '13px', fontFamily: 'inherit' }}
                  onClick={() => {
                    setUserMenuOpen(false)
                    setPwErr('')
                    setChangePwOpen(true)
                  }}
                >
                  Change Password
                </button>
                <button
                  type="button"
                  className="bell-popover-item"
                  style={{ width: '100%', textAlign: 'left', background: 'none', border: 'none', borderBottom: 'none', cursor: 'pointer', color: 'var(--red)', fontSize: '13px', fontFamily: 'inherit' }}
                  onClick={handleLogoutRequest}
                >
                  Log out
                </button>
              </div>
            )}
          </div>

          <button type="button" className="header-logout-btn" onClick={handleLogoutRequest} disabled={logoutChecking}>
            Log out
          </button>
        </div>
      </header>

      <div className="cmms-body">
        <div className={`sidebar-backdrop ${mobileOpen ? 'open' : ''}`} onClick={() => setMobileOpen(false)} />

        {/* INDUSTRIAL LEFT SIDEBAR */}
        <aside
          ref={sidebarRef}
          className={`cmms-sidebar ${collapsed ? 'collapsed' : ''} ${mobileOpen ? 'mobile-open' : ''}`}
          aria-label="Main navigation"
        >
          {visibleGroups.map((group) => (
            <div key={group.title} className="sidebar-group">
              <div className="sidebar-group-title">{group.title}</div>
              {group.items.map((item) => (
                <NavLink
                  key={item.to}
                  to={item.to}
                  end={item.end}
                  title={collapsed ? item.label : undefined}
                  className={({ isActive }) => {
                    const matched =
                      isActive ||
                      (item.matchPrefixes || []).some(
                        (p) => loc.pathname === p || loc.pathname.startsWith(`${p}/`)
                      )
                    return `sidebar-link ${matched ? 'active' : ''}`
                  }}
                >
                  <span className="sidebar-icon" aria-hidden="true"><NavIcon name={item.icon} /></span>
                  <span className="sidebar-label">{item.label}</span>
                </NavLink>
              ))}
            </div>
          ))}
        </aside>

        {/* MAIN CONTENT AREA */}
        <main className="main-content">
          <OfflineBanner />
          {user.password_expiry_warning && !expiryBannerDismissed && (
            <div
              className="al w"
              role="alert"
              style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '12px', marginBottom: '12px' }}
            >
              <span>
                Caution: your password expires in {user.password_days_left ?? 0} {user.password_days_left === 1 ? 'day' : 'days'}. Change it in your profile.
              </span>
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: '8px', flexShrink: 0 }}>
                <button
                  type="button"
                  className="bt sm"
                  onClick={() => { setPwErr(''); setChangePwOpen(true) }}
                >
                  Change Password
                </button>
                <button
                  type="button"
                  className="bt sm"
                  aria-label="Dismiss password expiry warning"
                  onClick={() => setExpiryBannerDismissed(true)}
                >
                  ✕
                </button>
              </span>
            </div>
          )}
          <Outlet />
        </main>
      </div>

      {idleWarnOpen && (
        <div className="modal-overlay" role="dialog" aria-modal="true" aria-labelledby="idle-warn-title">
          <div className="modal">
            <div className="modal-header">
              <h3 id="idle-warn-title" style={{ margin: 0 }}>Session Timeout Warning</h3>
              <button
                type="button"
                onClick={handleStayLoggedIn}
                aria-label="Close"
                title="Close"
                style={{ background: 'none', border: 'none', fontSize: '16px', cursor: 'pointer', color: 'var(--mu)', padding: '4px', lineHeight: 1 }}
              >
                ✕
              </button>
            </div>
            <div className="modal-body">
              <p style={{ margin: '0 0 12px', fontSize: '14px', color: 'var(--tx)' }}>
                You will be logged out in {idleSecondsLeft} s due to inactivity
              </p>
              <div className="modal-footer">
                <button type="button" className="bt" onClick={handleLogoutRequest}>
                  Log out
                </button>
                <button type="button" className="bt p" onClick={handleStayLoggedIn}>
                  Stay logged in
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {logoutConfirmCount > 0 && (
        <div
          className="modal-overlay scrim"
          role="dialog"
          aria-modal="true"
          aria-labelledby="logout-confirm-title"
          onClick={() => setLogoutConfirmCount(0)}
        >
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <h3 id="logout-confirm-title" style={{ margin: 0 }}>Confirm Log Out</h3>
              <button
                type="button"
                onClick={() => setLogoutConfirmCount(0)}
                aria-label="Close"
                title="Close"
                style={{ background: 'none', border: 'none', fontSize: '16px', cursor: 'pointer', color: 'var(--mu)', padding: '4px', lineHeight: 1 }}
              >
                ✕
              </button>
            </div>
            <div className="modal-body">
              <p style={{ margin: '0 0 12px', fontSize: '14px', color: 'var(--tx)' }}>
                You have {logoutConfirmCount} unsynced changes that will be discarded if you log out. Log out anyway?
              </p>
              <div className="modal-footer">
                <button type="button" className="bt" onClick={() => setLogoutConfirmCount(0)}>
                  Cancel
                </button>
                <button
                  type="button"
                  className="bt p"
                  onClick={() => {
                    setLogoutConfirmCount(0)
                    logout()
                  }}
                >
                  Log out
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {changePwOpen && (
        <div className="modal-overlay" role="dialog" aria-modal="true" aria-labelledby="change-pw-title" onClick={() => !pwSaving && setChangePwOpen(false)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <h3 id="change-pw-title" style={{ margin: 0 }}>Change Password</h3>
              <button
                type="button"
                onClick={() => !pwSaving && setChangePwOpen(false)}
                aria-label="Close"
                title="Close"
                style={{ background: 'none', border: 'none', fontSize: '16px', cursor: 'pointer', color: 'var(--mu)', padding: '4px', lineHeight: 1 }}
              >
                ✕
              </button>
            </div>
            <div className="modal-body">
            <form onSubmit={handleChangePassword}>
              <label htmlFor="prof-cur-pw">Current Password *</label>
              <PasswordInput
                id="prof-cur-pw"
                autoComplete="current-password"
                value={curPw}
                onChange={(e) => setCurPw(e.target.value)}
                required
                autoFocus
              />
              <label htmlFor="prof-new-pw">New Password *</label>
              <PasswordInput
                id="prof-new-pw"
                autoComplete="new-password"
                minLength={10}
                placeholder="Min 10 characters, letters + digits"
                value={newPw}
                onChange={(e) => setNewPw(e.target.value)}
                required
              />
              <label htmlFor="prof-confirm-pw">Confirm New Password *</label>
              <PasswordInput
                id="prof-confirm-pw"
                autoComplete="new-password"
                minLength={10}
                value={confirmPw}
                onChange={(e) => setConfirmPw(e.target.value)}
                required
              />
              {pwErr && (
                <div className="al r" style={{ marginTop: '10px', fontSize: '12px' }}>
                  {pwErr}
                </div>
              )}
              <div className="modal-footer">
                <button type="button" className="bt" onClick={() => setChangePwOpen(false)} disabled={pwSaving}>
                  Cancel
                </button>
                <button type="submit" className="bt p" disabled={pwSaving}>
                  {pwSaving ? 'Saving…' : 'Update Password'}
                </button>
              </div>
            </form>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route path="/reset-password" element={<ResetPassword />} />
      <Route element={<Shell />}>
        <Route index element={<Home />} />
        <Route path="dashboard" element={<Dashboard />} />
        <Route path="hierarchy" element={<Hierarchy />} />
        <Route path="assets" element={<Assets />} />
        <Route path="assets/:id" element={<AssetDetail />} />
        <Route path="kanban" element={<Kanban />} />
        <Route path="gantt" element={<Gantt />} />
        <Route path="plans" element={<Plans />} />
        <Route path="jobs" element={<Jobs />} />
        <Route path="jobs/new" element={<JobNew />} />
        <Route path="jobs/:id" element={<JobDetail />} />
        <Route path="requests" element={<Breakdowns initialTab="requests" />} />
        <Route path="breakdowns" element={<Breakdowns />} />
        <Route path="parts" element={<Parts />} />
        <Route path="procurement" element={<Procurement />} />
        <Route path="contracts" element={<Contracts />} />
        <Route path="transfers" element={<Transfers />} />
        <Route path="reports" element={<Reports />} />
        <Route path="users" element={<Users />} />
        <Route path="audit" element={<Audit />} />
        <Route path="scan" element={<Scan />} />
        <Route path="calibration" element={<Calibration />} />
        <Route path="security" element={<Security />} />
        <Route path="workforce" element={<Workforce />} />
        <Route path="documents" element={<Documents />} />
        <Route path="scan/:code" element={<Scan />} />
        <Route
          path="*"
          element={
            <div className="card" style={{ padding: '32px', textAlign: 'center' }}>
              <h2 style={{ margin: '0 0 8px 0' }}>Page not found</h2>
              <p className="muted" style={{ margin: '0 0 16px 0' }}>The requested page could not be located.</p>
              <Link to="/" className="btn primary">Return to Home</Link>
            </div>
          }
        />
      </Route>
    </Routes>
  )
}
