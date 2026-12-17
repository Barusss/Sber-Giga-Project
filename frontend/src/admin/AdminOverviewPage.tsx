import { useCallback, useEffect, useRef, useState } from 'react'
import { ErrorMessage } from '../components/ErrorMessage'
import { Skeleton } from '../components/Skeleton'
import { adminRequest, type AdminHealth } from './api'

export function AdminOverviewPage() {
  const [health, setHealth] = useState<AdminHealth | null>(null)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const inFlight = useRef(false)

  const loadHealth = useCallback(async (isRefresh = false) => {
    if (inFlight.current) return
    inFlight.current = true
    if (isRefresh) setRefreshing(true)
    else setLoading(true)
    setError(null)
    try {
      setHealth(await adminRequest<AdminHealth>('/admin/health'))
    } catch (e) {
      setError(e)
    } finally {
      inFlight.current = false
      if (isRefresh) setRefreshing(false)
      else setLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadHealth()
  }, [loadHealth])

  return (
    <section className="panel admin-overview">
      <div className="panel-heading">
        <h2>Обзор системы</h2>
        <button type="button" className="secondary" disabled={refreshing || loading}
          onClick={() => { void loadHealth(true) }}>
          {refreshing ? 'Обновляем…' : 'Обновить'}
        </button>
      </div>
      {error != null && <ErrorMessage error={error} onRetry={() => { void loadHealth() }}/>}
      {loading ? (
        <Skeleton rows={3} columns={3} label="Загружаем состояние системы…" />
      ) : health ? (
        <div className="admin-health-grid" role="region" aria-label="Состояние системы">
          <article className="admin-health-card">
            <h3>Backend</h3>
            <p className="admin-health-value">
              <span className={'admin-health-status ' + (health.backend.status === 'ok' ? 'ok' : 'error')}>
                {health.backend.status === 'ok' ? 'Работает' : 'Недоступен'}
              </span>
            </p>
            <p className="muted">Git SHA: <code>{health.backend.git_sha}</code></p>
          </article>
          <article className="admin-health-card">
            <h3>База данных</h3>
            <p className="admin-health-value">
              <span className={'admin-health-status ' + (health.database.status === 'ok' ? 'ok' : 'error')}>
                {health.database.status === 'ok' ? 'Работает' : 'Ошибка'}
              </span>
            </p>
            <p className="muted">Миграция: <span>{health.database.migration ?? '—'}</span></p>
          </article>
          <article className="admin-health-card">
            <h3>Операции</h3>
            <p className="admin-health-value">{`Активные: ${health.operations.active ?? '—'}`}</p>
            <p className="muted">{`С ошибками: ${health.operations.failed ?? '—'}`}</p>
          </article>
        </div>
      ) : null}
    </section>
  )
}
