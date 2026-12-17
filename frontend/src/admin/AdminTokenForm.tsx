import { useRef, useState } from 'react'
import { ApiError } from '../api/errors'
import { ErrorMessage } from '../components/ErrorMessage'
import { adminRequest } from './api'
import { saveAdminToken } from './auth'

type AdminTokenFormProps = {onSaved: (token: string) => void}

export function AdminTokenForm({onSaved}: AdminTokenFormProps) {
  const [token, setToken] = useState('')
  const [error, setError] = useState<unknown>(null)
  const [unauthorized, setUnauthorized] = useState(false)
  const [checking, setChecking] = useState(false)
  const inFlight = useRef(false)

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const trimmed = token.trim()
    if (!trimmed || inFlight.current) return
    inFlight.current = true
    setChecking(true)
    setError(null)
    setUnauthorized(false)
    try {
      await adminRequest('/admin/health', {headers: {'X-Admin-Token': trimmed}})
      saveAdminToken(trimmed)
      onSaved(trimmed)
    } catch (e) {
      if (e instanceof ApiError && e.kind === 'unauthorized') setUnauthorized(true)
      else setError(e)
    } finally {
      inFlight.current = false
      setChecking(false)
    }
  }

  return (
    <section className="panel admin-token-form">
      <h2>Вход в администрирование</h2>
      <p className="muted">Введите токен администратора. Он хранится только в этой вкладке браузера.</p>
      {unauthorized && <p className="error" role="alert">Токен не принят. Проверьте и введите снова.</p>}
      {error != null && <ErrorMessage error={error} />}
      <form onSubmit={submit} className="stack">
        <label>Токен администратора
          <input type="password" value={token} onChange={e => setToken(e.target.value)}
            autoComplete="off" placeholder="Введите токен" />
        </label>
        <div>
          <button type="submit" disabled={checking || !token.trim()}>
            {checking ? 'Проверяем…' : 'Войти'}
          </button>
        </div>
      </form>
    </section>
  )
}
