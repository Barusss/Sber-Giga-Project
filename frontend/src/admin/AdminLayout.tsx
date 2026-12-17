import { useEffect, useState } from 'react'
import { Navigate, NavLink, Outlet } from 'react-router-dom'
import { AdminTokenForm } from './AdminTokenForm'
import { hasAdminToken, subscribeAdminAuth } from './auth'

export function AdminLayout() {
  const enabled = import.meta.env.VITE_ADMIN_ENABLED === 'true'
  const [authenticated, setAuthenticated] = useState(hasAdminToken)

  useEffect(() => subscribeAdminAuth(() => setAuthenticated(hasAdminToken())), [])

  if (!enabled) return <Navigate to="/" replace />
  if (!authenticated) {
    return (
      <div className="admin-gate">
        <AdminTokenForm onSaved={() => setAuthenticated(true)} />
      </div>
    )
  }

  const tabClass = ({isActive}: {isActive: boolean}) => 'workspace-tab' + (isActive ? ' active' : '')
  return (
    <div className="admin-layout">
      <div className="workspace-section-heading">
        <div>
          <h1>Администрирование</h1>
          <p>Служебный раздел: состояние системы и диагностика.</p>
        </div>
      </div>
      <nav className="workspace-tabs admin-nav" aria-label="Разделы администрирования">
        <NavLink to="/admin" end className={tabClass}>Обзор</NavLink>
        <NavLink to="/admin/diagnostics" className={tabClass}>Диагностика</NavLink>
        <NavLink to="/admin/benchmarks" className={tabClass}>Бенчмарки</NavLink>
      </nav>
      <Outlet/>
    </div>
  )
}
