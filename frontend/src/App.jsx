import { useEffect, useState, useRef } from 'react'
import { Navigate, NavLink, Outlet, Route, Routes, useLocation, useNavigate, Link } from 'react-router-dom'
import { api } from './api'
import { useAuth } from './auth.jsx'
import { Loading, OfflineBanner, fmtDateTime } from './ui.jsx'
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
import Requests from './pages/Requests.jsx'
import Breakdowns from './pages/Breakdowns.jsx'
import Parts from './pages/Parts.jsx'
import Procurement from './pages/Procurement.jsx'
import Readings from './pages/Readings.jsx'
import Contracts from './pages/Contracts.jsx'
import Transfers from './pages/Transfers.jsx'
import Reports from './pages/Reports.jsx'
import Users from './pages/Users.jsx'
import Audit from './pages/Audit.jsx'
import Scan from './pages/Scan.jsx'
import Calibration from './pages/Calibration.jsx'
import Security from './pages/Security.jsx'
import Workforce from './pages/Workforce.jsx'

const SIDEBAR_GROUPS = [
  {
    title: 'Overview',
    items: [
      { to: '/', label: 'Home', icon: '🏠', end: true, always: true },
      { to: '/dashboard', label: 'Dashboard', icon: '📊', menuKey: 'dashboard' },
    ],
  },
  {
    title: 'Maintenance Ops',
    items: [
      { to: '/requests', label: 'Operator Requests', icon: '⚡', menuKeys: ['jobs', 'assets'] },
      { to: '/jobs', label: 'Work Orders', icon: '🔧', menuKey: 'jobs' },
      { to: '/kanban', label: 'Kanban Board', icon: '📌', menuKey: 'jobs' },
      { to: '/breakdowns', label: 'Breakdown & RCA', icon: '📉', menuKeys: ['jobs', 'reports'] },
      { to: '/plans', label: 'PM Plans & Calendar', icon: '📅', menuKey: 'jobs' },
      { to: '/workforce', label: 'Workforce & Shifts', icon: '👷', menuKeys: ['jobs', 'users'] },
      { to: '/scan', label: 'Scan QR', icon: '📷', menuKeys: ['assets', 'jobs'] },
    ],
  },
  {
    title: 'Assets & Reliability',
    items: [
      { to: '/assets', label: 'Assets', icon: '🏭', menuKey: 'assets' },
      { to: '/transfers', label: 'Plant Transfers', icon: '🔄', menuKey: 'transfers' },
      { to: '/readings', label: 'Condition Sensors', icon: '📡', menuKey: 'assets' },
      { to: '/calibration', label: 'Calibration', icon: '🔬', menuKey: 'calibration' },
    ],
  },
  {
    title: 'Inventory & Buying',
    items: [
      { to: '/parts', label: 'Spare Parts & Stores', icon: '📦', menuKey: 'parts' },
      { to: '/procurement', label: 'Procurement', icon: '🛒', menuKey: 'procurement' },
    ],
  },
  {
    title: 'Governance & Admin',
    items: [
      { to: '/reports', label: 'Reports & KPIs', icon: '📈', menuKey: 'reports' },
      { to: '/audit', label: 'Audit Log', icon: '📋', menuKey: 'audit' },
      { to: '/users', label: 'Users, Roles & Sites', icon: '👥', menuKey: 'users' },
      { to: '/security', label: 'Security', icon: '🔒', menuKey: 'security' },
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

function Bell() {
  const [open, setOpen] = useState(false)
  const [data, setData] = useState({ unread: 0, items: [] })
  const navigate = useNavigate()
  const bellRef = useRef(null)

  const load = () => api.get('/api/notifications').then(setData).catch(() => {})

  useEffect(() => {
    load()
    const t = setInterval(load, 30000)
    return () => clearInterval(t)
  }, [])

  useEffect(() => {
    const handleClickOutside = (e) => {
      if (bellRef.current && !bellRef.current.contains(e.target)) {
        setOpen(false)
      }
    }
    document.addEventListener('mousedown', handleClickOutside)
    return () => document.removeEventListener('mousedown', handleClickOutside)
  }, [])

  const toggle = async () => {
    const next = !open
    setOpen(next)
    if (next && data.unread) {
      await api.post('/api/notifications/read-all').catch(() => {})
      setData((d) => ({ ...d, unread: 0 }))
    }
  }

  return (
    <div className="bell-container" ref={bellRef} style={{ position: 'relative' }}>
      <button
        type="button"
        className="bell-icon-btn"
        onClick={toggle}
        aria-label={`Notifications, ${data.unread} unread`}
        aria-expanded={open}
        title="Notifications"
      >
        <span style={{ fontSize: '15px', color: '#9fb3d1', lineHeight: 1 }}>🔔</span>
        {data.unread > 0 && <span className="bell-badge-count">{data.unread}</span>}
      </button>

      {open && (
        <div className="bell-popover">
          <div className="bell-popover-head">
            <span style={{ fontWeight: 600, fontSize: '13px', color: 'var(--tx)' }}>Notifications</span>
            {data.unread > 0 && <span className="small muted">{data.unread} unread</span>}
          </div>
          <div className="bell-popover-list">
            {data.items.length === 0 && <div className="bell-popover-item muted">No alerts yet.</div>}
            {data.items.map((n) => (
              <a
                key={n.id}
                href={n.link || '#'}
                className={`bell-popover-item ${n.read ? '' : 'unread'}`}
                onClick={(e) => {
                  e.preventDefault()
                  setOpen(false)
                  load()
                  if (n.link) navigate(n.link)
                }}
              >
                <div style={{ color: 'var(--tx)', fontSize: '12px' }}>{n.message}</div>
                <div className="small muted" style={{ marginTop: '2px', fontSize: '11px' }}>{fmtDateTime(n.at)}</div>
              </a>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

function Shell() {
  const { user, ready, logout } = useAuth()
  const loc = useLocation()
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem('cmms_sidebar_collapsed') === '1')
  const [mobileOpen, setMobileOpen] = useState(false)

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

  // Close mobile drawer on route change
  useEffect(() => {
    setMobileOpen(false)
  }, [loc.pathname])

  if (!ready) return <div className="page"><Loading /></div>
  if (!user) return <Navigate to="/login" state={{ from: loc.pathname }} replace />
  if (user.must_reset_password) return <Navigate to="/reset-password" replace />

  const userMenus = new Set(user.menu || [])
  const visibleGroups = SIDEBAR_GROUPS.map((g) => ({
    ...g,
    items: g.items.filter(
      (item) =>
        item.always ||
        (item.menuKey && userMenus.has(item.menuKey)) ||
        (item.menuKeys && item.menuKeys.some((k) => userMenus.has(k)))
    ),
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
            ☰
          </button>
          <Link to="/" className="top-header-left" title="Sumant Cloud CMMS">
            <div className="brand-text-wrap">
              <span className="brand-title">Sumant Cloud CMMS</span>
              <span className="brand-subtitle">Equipment Maintenance Management for Manufacturing</span>
            </div>
          </Link>
        </div>

        <div className="top-header-right">
          <div className="role-badge">
            <span className="role-label">Role: </span>
            <span className="role-name">{roleDisplay}</span>
          </div>

          <Bell />

          <button type="button" className="header-logout-btn" onClick={logout}>
            Log out
          </button>
        </div>
      </header>

      <div className="cmms-body">
        <div className={`sidebar-backdrop ${mobileOpen ? 'open' : ''}`} onClick={() => setMobileOpen(false)} />

        {/* INDUSTRIAL LEFT SIDEBAR */}
        <aside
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
                  className={({ isActive }) => `sidebar-link ${isActive ? 'active' : ''}`}
                >
                  <span className="sidebar-icon" aria-hidden="true">{item.icon}</span>
                  <span className="sidebar-label">{item.label}</span>
                </NavLink>
              ))}
            </div>
          ))}
        </aside>

        {/* MAIN CONTENT AREA */}
        <main className="main-content">
          <OfflineBanner />
          <Outlet />
        </main>
      </div>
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
        <Route path="requests" element={<Requests />} />
        <Route path="breakdowns" element={<Breakdowns />} />
        <Route path="parts" element={<Parts />} />
        <Route path="procurement" element={<Procurement />} />
        <Route path="readings" element={<Readings />} />
        <Route path="contracts" element={<Contracts />} />
        <Route path="transfers" element={<Transfers />} />
        <Route path="reports" element={<Reports />} />
        <Route path="users" element={<Users />} />
        <Route path="audit" element={<Audit />} />
        <Route path="scan" element={<Scan />} />
        <Route path="calibration" element={<Calibration />} />
        <Route path="security" element={<Security />} />
        <Route path="workforce" element={<Workforce />} />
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
