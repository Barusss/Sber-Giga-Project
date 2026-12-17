import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { request } from '../src/api/client'
import { clearDiagnostics, getDiagnostics } from '../src/debug/diagnostics'

function okResponse(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    statusText: 'OK',
    json: async () => body,
  } as unknown as Response
}

beforeEach(() => {
  clearDiagnostics()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

test('request marks polling events and does not forward the diagnostics option to fetch', async () => {
  const fetchMock = vi.fn().mockResolvedValue(okResponse({ok: true}))
  vi.stubGlobal('fetch', fetchMock)
  await request('/jobs', {diagnostics: {polling: true}})
  expect(getDiagnostics()[0]?.kind).toBe('polling')
  const [, init] = fetchMock.mock.calls[0] as [string, RequestInit]
  expect(init).not.toHaveProperty('diagnostics')
})

test('ordinary request creates an operation event', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(okResponse({ok: true})))
  await request('/projects')
  expect(getDiagnostics()[0]?.kind).toBe('operation')
})
