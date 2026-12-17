import { request } from '../api/client'
import { getAdminToken } from './auth'

export async function adminRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers)
  if (!headers.has('X-Admin-Token')) headers.set('X-Admin-Token', getAdminToken())
  return request<T>(path, {...options, headers})
}
