import { Link } from 'react-router-dom'
import { useAuth } from '../auth.jsx'

const MODULE_CONFIG = {
  dashboard: {
    to: '/dashboard',
    label: 'Dashboard',
    icon: '📊',
    color: '#0b2447',
    bg: 'var(--home-dash-bg)',
    border: 'var(--home-dash-bd)',
    description: 'KPIs, OEE score, MTBF, downtime & recent work orders',
  },
  assets: {
    to: '/assets',
    label: 'Assets',
    icon: '🏭',
    color: '#065f46',
    bg: 'var(--tint-green-bg)',
    border: 'var(--tint-green-border)',
    description: 'Equipment registry, hierarchy, BOM & asset lifecycle',
    requiredPerms: ['asset.view', 'asset.details', 'asset.create', 'asset.edit', 'asset.delete', 'bom.manage'],
  },
  transfers: {
    to: '/transfers',
    label: 'Assets Transfer',
    icon: '🔄',
    color: '#1e40af',
    bg: 'var(--tint-blue-bg)',
    border: 'var(--tint-blue-border)',
    description: 'Request & approve equipment relocation between plants',
    requiredPerms: ['asset.transfer', 'transfer.decide'],
  },
  jobs: {
    to: '/jobs',
    label: 'Work Orders',
    icon: '🔧',
    color: '#92400e',
    bg: 'var(--tint-amber-bg)',
    border: 'var(--tint-amber-border)',
    description: 'Maintenance jobs, repairs, checklists & technician assignments',
    requiredPerms: ['job.view', 'job.create', 'job.plan', 'job.send', 'job.approve', 'job.start', 'job.work', 'job.loto_sign', 'job.review', 'job.close'],
  },
  parts: {
    to: '/parts',
    label: 'Spare Parts',
    icon: '📦',
    color: '#5b21b6',
    bg: 'var(--tint-violet-bg)',
    border: 'var(--tint-violet-border)',
    description: 'Inventory stock, bin locations & replenishment',
    requiredPerms: ['part.view', 'part.manage'],
  },
  procurement: {
    to: '/procurement',
    label: 'Procurement',
    icon: '🛒',
    color: '#be185d',
    bg: 'var(--home-proc-bg)',
    border: 'var(--home-proc-bd)',
    description: 'Purchase requests, approvals & vendor orders',
    requiredPerms: ['procurement.view', 'procurement.manage', 'procurement.approve', 'procurement.order', 'procurement.receive'],
  },
  reports: {
    to: '/reports',
    label: 'Reports & KPIs',
    icon: '📈',
    color: '#0e7490',
    bg: 'var(--tint-cyan-bg)',
    border: 'var(--tint-cyan-border)',
    description: 'EN 13306 maintenance analytics, OEE & performance reports',
    requiredPerms: ['report.view', 'report.export', 'kpi.view', 'oee.view'],
  },
  audit: {
    to: '/audit',
    label: 'Audit Log',
    icon: '📋',
    color: '#374151',
    bg: 'var(--surface-faint)',
    border: 'var(--border-input)',
    description: 'Immutable compliance & activity trail for all system events',
    requiredPerms: ['audit.view'],
  },
  calibration: {
    to: '/calibration',
    label: 'Calibration',
    icon: '🔬',
    color: '#065f46',
    bg: 'var(--tint-green-soft)',
    border: 'var(--home-cal-bd)',
    description: 'ISO 9001 calibration certificates, standards & due dates',
    requiredPerms: ['calibration.view', 'calibration.manage'],
  },
  users: {
    to: '/users',
    label: 'Users & Roles',
    icon: '👥',
    color: '#1e3a5f',
    bg: 'var(--tint-blue-soft)',
    border: 'var(--tint-blue-border)',
    description: 'User accounts, role assignments & privilege management',
    requiredPerms: ['user.manage'],
  },
  security: {
    to: '/security',
    label: 'Security',
    icon: '🔒',
    color: '#7f1d1d',
    bg: 'var(--tint-red-soft)',
    border: 'var(--tint-red-border)',
    description: 'Password policy, session timeout & account lockout settings',
    requiredPerms: ['user.manage'],
  },
}

export default function Home() {
  const { user, can } = useAuth()
  const menu = user?.menu || []
  const canAny = (...perms) => perms.some((p) => can(p))

  const modules = Object.entries(MODULE_CONFIG)
    .filter(([k, cfg]) => {
      if (k === 'security') return menu.includes('security')
      if (cfg.requiredPerms) return canAny(...cfg.requiredPerms)
      return true
    })
    .map(([k, cfg]) => ({ key: k, ...cfg }))

  const shortcuts = [
    can('job.create') && {
      to: '/breakdowns?tab=requests&action=new',
      label: '⚡ Report Breakdown',
      primary: true,
    },
    canAny('job.view', 'job.create', 'job.approve') && {
      to: '/breakdowns?tab=requests',
      label: '📋 Operator Requests',
    },
    canAny('job.view', 'downtime.view', 'downtime.manage') && {
      to: '/breakdowns',
      label: '📉 Breakdown & RCA',
    },
    canAny('plan.view', 'plan.manage') && {
      to: '/plans',
      label: '📅 PM Plans',
    },
    canAny('workforce.manage', 'workforce.dispatch', 'job.work') && {
      to: '/workforce',
      label: '👷 Workforce & Shifts',
    },
    canAny('asset.view', 'asset.details', 'job.view') && {
      to: '/scan',
      label: '📷 Scan QR',
    },
  ].filter(Boolean)

  const firstName = (user?.full_name || user?.name || 'User').split(' ')[0]
  const count = modules.length

  // Decide columns: ≤4 mods → 2 cols, 5–6 → 3, 7–9 → 3, 10+ → 4
  const cols = count <= 4 ? 2 : count <= 6 ? 3 : count <= 9 ? 3 : 4

  return (
    <div
      style={{
        padding: '20px 24px 32px',
        fontFamily: "'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif",
        display: 'flex',
        flexDirection: 'column',
        boxSizing: 'border-box',
      }}
    >
      {/* Welcome header — compact */}
      <div style={{ marginBottom: '18px', flexShrink: 0, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '12px' }}>
        <h1
          style={{
            margin: 0,
            fontSize: '1.4rem',
            fontWeight: 700,
            color: 'var(--tx)',
            letterSpacing: '-0.02em',
          }}
        >
          Welcome back, {firstName} 👋
        </h1>

        {shortcuts.length > 0 && (
          <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
            {shortcuts.map((sc) => (
              <Link
                key={sc.to}
                to={sc.to}
                className={sc.primary ? 'bt p' : 'bt'}
                style={{ textDecoration: 'none', fontWeight: 600, fontSize: '12.5px', padding: '7px 14px' }}
              >
                {sc.label}
              </Link>
            ))}
          </div>
        )}
      </div>

      {/* Module Cards Grid */}
      <div
        className="home-modules-grid"
        style={{
          '--home-cols': cols,
        }}
      >
        {modules.map((mod) => (
          <Link
            key={mod.key}
            to={mod.to}
            style={{ textDecoration: 'none', display: 'flex' }}
          >
            <div
              style={{
                background: 'var(--card)',
                border: '1px solid var(--bd)',
                borderRadius: '12px',
                padding: '16px 18px 14px',
                display: 'flex',
                flexDirection: 'column',
                gap: '10px',
                transition: 'all 0.18s ease',
                cursor: 'pointer',
                width: '100%',
                boxSizing: 'border-box',
                position: 'relative',
                overflow: 'hidden',
              }}
              onMouseEnter={(e) => {
                e.currentTarget.style.borderColor = mod.border
                e.currentTarget.style.boxShadow = `0 4px 16px 0 rgba(0,0,0,0.07), 0 0 0 2px ${mod.border}`
                e.currentTarget.style.transform = 'translateY(-2px)'
              }}
              onMouseLeave={(e) => {
                e.currentTarget.style.borderColor = 'var(--bd)'
                e.currentTarget.style.boxShadow = 'none'
                e.currentTarget.style.transform = 'translateY(0)'
              }}
            >
              {/* Icon */}
              <div
                style={{
                  width: '38px',
                  height: '38px',
                  borderRadius: '9px',
                  background: mod.bg,
                  border: `1px solid ${mod.border}`,
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  fontSize: '19px',
                  flexShrink: 0,
                }}
              >
                {mod.icon}
              </div>

              {/* Label + description */}
              <div>
                <div
                  style={{
                    fontSize: '14px',
                    fontWeight: 700,
                    color: 'var(--tx)',
                    letterSpacing: '-0.01em',
                    marginBottom: '4px',
                  }}
                >
                  {mod.label}
                </div>
                <div
                  style={{
                    fontSize: '12px',
                    color: 'var(--mu)',
                    lineHeight: 1.4,
                  }}
                >
                  {mod.description}
                </div>
              </div>

              {/* Arrow */}
              <div
                style={{
                  position: 'absolute',
                  bottom: '14px',
                  right: '14px',
                  fontSize: '13px',
                  color: mod.color,
                  opacity: 0.55,
                  fontWeight: 700,
                }}
              >
                →
              </div>
            </div>
          </Link>
        ))}
      </div>
    </div>
  )
}
