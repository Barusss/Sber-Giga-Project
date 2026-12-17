import { useCallback, useEffect, useState } from 'react'
import { NavLink, Outlet } from 'react-router-dom'
import { EmptyState } from '../components/EmptyState'
import { ErrorMessage } from '../components/ErrorMessage'
import { Skeleton } from '../components/Skeleton'
import { AdminTokenForm } from './AdminTokenForm'
import { checkAdminAvailability, type AdminAvailability } from './api'
import { clearAdminToken, hasAdminToken, subscribeAdminAuth } from './auth'

export function AdminLayout() {
  const [availability, setAvailability] = useState<'checking' | AdminAvailability>('checking')
  const [authenticated, setAuthenticated] = useState(hasAdminToken)

  const probe = useCallback(async () => {
    setAvailability('checking')
    setAvailability(await checkAdminAvailability())
  }, [])

  useEffect(() => {
    void probe()
  }, [probe])

  useEffect(() => subscribeAdminAuth(() => setAuthenticated(hasAdminToken())), [])

  if (availability === 'checking') {
    return (
      <div className="admin-gate">
        <Skeleton rows={2} columns={1} label="Проверяем доступ к администрированию…" />
      </div>
    )
  }

  if (availability === 'disabled') {
    return (
      <div className="admin-gate">
        <EmptyState
          title="Администрирование отключено"
          description="Раздел выключен на сервере. Включите ADMIN_ENABLED и задайте ADMIN_TOKEN в .env."
        />
      </div>
    )
  }

  if (availability === 'unreachable') {
    return (
      <div className="admin-gate">
        <ErrorMessage error={new TypeError('Failed to fetch')} onRetry={() => { void probe() }}/>
      </div>
    )
  }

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
        <button type="button" className="secondary"
          onClick={() => { clearAdminToken(); setAuthenticated(false) }}>
          Выйти
        </button>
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
