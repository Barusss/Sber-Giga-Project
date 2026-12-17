import { useCallback, useEffect, useState } from 'react'
import { Skeleton } from '../components/Skeleton'
import { adminRequest, type AdminHealth } from './api'

export function AdminOverviewPage() {
  const [health, setHealth] = useState<AdminHealth | null>(null)
  const [loading, setLoading] = useState(true)

  const loadHealth = useCallback(async () => {
    setLoading(true)
    try {
      setHealth(await adminRequest<AdminHealth>('/admin/health'))
    } catch {
      // Error UI is added in the next task.
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadHealth()
  }, [loadHealth])

  return (
    <section className="panel admin-overview">
      <div className="panel-heading">
        <h2>Обзор системы</h2>
      </div>
      {loading ? (
        <Skeleton rows={3} columns={3} label="Загружаем состояние системы…" />
      ) : health ? (
        <div className="admin-health-grid" role="region" aria-label="Состояние системы" />
      ) : null}
    </section>
  )
}
