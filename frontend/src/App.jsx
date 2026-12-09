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
import Utilities from './pages/Utilities.jsx'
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
    case 'readings':
      return (
        <svg {...props}>
          <path d="M12 14l4-4" />
          <path d="M3.34 19a10 10 0 1 1 17.32 0" />
        </svg>
      )
    case 'utilities':
      return (
        <svg {...props}>
          <path d="M12 2v6l4-2-4 8v6l-4-2 4-8V2z" />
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
    title: 'Maintenance Ops',
    items: [
      { to: '/requests', label: 'Operator Requests', icon: 'requests', menuKeys: ['jobs', 'assets'] },
      { to: '/jobs', label: 'Work Orders', icon: 'jobs', menuKey: 'jobs' },
      { to: '/kanban', label: 'Kanban Board', icon: 'kanban', menuKey: 'jobs' },
      { to: '/breakdowns', label: 'Breakdown & RCA', icon: 'breakdowns', menuKeys: ['jobs', 'reports'] },
      { to: '/plans', label: 'PM Plans & Calendar', icon: 'plans', menuKey: 'jobs' },
      { to: '/workforce', label: 'Workforce & Shifts', icon: 'workforce', menuKeys: ['jobs', 'users'] },
      { to: '/scan', label: 'Scan QR', icon: 'scan', menuKeys: ['assets', 'jobs'] },
    ],
  },
  {
    title: 'Assets & Reliability',
    items: [
      { to: '/assets', label: 'Assets', icon: 'assets', menuKey: 'assets' },
      { to: '/transfers', label: 'Plant Transfers', icon: 'transfers', menuKey: 'transfers' },
      { to: '/readings', label: 'Condition Sensors', icon: 'readings', menuKey: 'assets' },
      { to: '/utilities', label: 'Utilities & IoT', icon: 'utilities', menuKeys: ['assets', 'reports'] },
      { to: '/calibration', label: 'Calibration', icon: 'calibration', menuKey: 'calibration' },
      { to: '/documents', label: 'Documents & SOPs', icon: 'documents', menuKeys: ['assets', 'calibration', 'audit'] },
    ],
  },
  {
    title: 'Inventory & Buying',
    items: [
      { to: '/parts', label: 'Spare Parts & Stores', icon: 'parts', menuKey: 'parts' },
      { to: '/procurement', label: 'Procurement', icon: 'procurement', menuKey: 'procurement' },
      { to: '/contracts', label: 'Vendors, AMC & Costing', icon: 'contracts', menuKeys: ['procurement', 'reports', 'assets'] },
    ],
  },
  {
    title: 'Governance & Admin',
    items: [
      { to: '/reports', label: 'Reports & KPIs', icon: 'reports', menuKey: 'reports' },
      { to: '/audit', label: 'Audit Log', icon: 'audit', menuKey: 'audit' },
      { to: '/users', label: 'Users, Roles & Sites', icon: 'users', menuKey: 'users' },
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
        <Route path="utilities" element={<Utilities />} />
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
