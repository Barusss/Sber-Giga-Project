import { render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { AdminOverviewPage } from '../src/admin/AdminOverviewPage'
import { saveAdminToken } from '../src/admin/auth'
import { clearDiagnostics } from '../src/debug/diagnostics'

function healthPayload() {
  return {
    status: 'ok',
    backend: {status: 'ok', git_sha: 'abc123'},
    database: {status: 'ok', migration: '0015'},
    operations: {active: 0, failed: 0},
  }
}

function okJson(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    statusText: 'OK',
    json: async () => body,
  } as unknown as Response
}

beforeEach(() => {
  clearDiagnostics()
  sessionStorage.clear()
  saveAdminToken('secret-token')
})

afterEach(() => {
  vi.unstubAllGlobals()
  sessionStorage.clear()
})

test('shows a skeleton while loading health and then the health grid', async () => {
  let resolveHealth: (value: Response) => void = () => undefined
  const pending = new Promise<Response>(resolve => { resolveHealth = resolve })
  vi.stubGlobal('fetch', vi.fn().mockReturnValue(pending))
  render(<AdminOverviewPage />)
  expect(screen.getByRole('heading', {name: 'Обзор системы'})).toBeInTheDocument()
  expect(screen.getByRole('status', {name: 'Загружаем состояние системы…'})).toBeInTheDocument()
  resolveHealth(okJson(healthPayload()))
  expect(await screen.findByRole('region', {name: 'Состояние системы'})).toBeInTheDocument()
  expect(screen.queryByRole('status', {name: 'Загружаем состояние системы…'})).not.toBeInTheDocument()
})

test('requests admin health with the stored token', async () => {
  const fetchMock = vi.fn().mockResolvedValue(okJson(healthPayload()))
  vi.stubGlobal('fetch', fetchMock)
  render(<AdminOverviewPage />)
  await screen.findByRole('region', {name: 'Состояние системы'})
  const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
  expect(String(url)).toContain('/api/v1/admin/health')
  expect(new Headers(init.headers).get('X-Admin-Token')).toBe('secret-token')
})
