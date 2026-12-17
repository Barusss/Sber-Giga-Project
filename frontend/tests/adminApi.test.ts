import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { adminRequest } from '../src/admin/api'
import { getAdminToken, saveAdminToken } from '../src/admin/auth'
import { ApiError } from '../src/api/errors'
import { clearDiagnostics, getDiagnostics } from '../src/debug/diagnostics'

function fakeResponse(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 401 ? 'Unauthorized' : 'OK',
    json: async () => body,
  } as unknown as Response
}

beforeEach(() => {
  clearDiagnostics()
  sessionStorage.clear()
})

afterEach(() => {
  vi.unstubAllGlobals()
  sessionStorage.clear()
})

test('adminRequest attaches the stored admin token and preserves custom headers', async () => {
  saveAdminToken('secret-token')
  const fetchMock = vi.fn().mockResolvedValue(fakeResponse(200, {status: 'ok'}))
  vi.stubGlobal('fetch', fetchMock)
  await adminRequest('/admin/health', {headers: {'X-Custom': 'yes'}})
  const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
  expect(String(url)).toContain('/api/v1/admin/health')
  const headers = new Headers(init.headers)
  expect(headers.get('X-Admin-Token')).toBe('secret-token')
  expect(headers.get('X-Custom')).toBe('yes')
  expect(getDiagnostics()[0]?.title).toContain('GET /admin/health')
})

test('adminRequest returns an unauthorized ApiError for HTTP 401', async () => {
  saveAdminToken('wrong')
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(fakeResponse(401, {detail: 'Admin access required'})))
  const error = await adminRequest('/admin/health').catch(e => e) as ApiError
  expect(error).toBeInstanceOf(ApiError)
  expect(error.kind).toBe('unauthorized')
  expect(getAdminToken()).toBe('')
})
