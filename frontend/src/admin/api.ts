import { request } from '../api/client'
import { ApiError } from '../api/errors'
import { clearAdminToken, getAdminToken } from './auth'

export type AdminHealth = {
  status: 'ok' | 'degraded'
  backend: {status: 'ok'; git_sha: string}
  database: {status: 'ok' | 'error'; migration: string | null}
  operations: {active: number | null; failed: number | null}
}

export async function adminRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers)
  if (!headers.has('X-Admin-Token')) headers.set('X-Admin-Token', getAdminToken())
  try {
    return await request<T>(path, {...options, headers})
  } catch (error) {
    if (error instanceof ApiError && error.kind === 'unauthorized') clearAdminToken()
    throw error
  }
}
