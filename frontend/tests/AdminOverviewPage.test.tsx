import { render, screen, within } from '@testing-library/react'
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

test('shows backend and database health cards', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(okJson(healthPayload())))
  render(<AdminOverviewPage />)
  await screen.findByRole('region', {name: 'Состояние системы'})

  const backendCard = screen.getByRole('heading', {name: 'Backend'}).closest('article') as HTMLElement
  expect(within(backendCard).getByText('Работает')).toBeInTheDocument()
  expect(within(backendCard).getByText('abc123')).toBeInTheDocument()

  const databaseCard = screen.getByRole('heading', {name: 'База данных'}).closest('article') as HTMLElement
  expect(within(databaseCard).getByText('Работает')).toBeInTheDocument()
  expect(within(databaseCard).getByText('0015')).toBeInTheDocument()
})

test('shows active and failed operations counts', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(okJson({
    ...healthPayload(),
    operations: {active: 3, failed: 1},
  })))
  render(<AdminOverviewPage />)
  await screen.findByRole('region', {name: 'Состояние системы'})
  const operationsCard = screen.getByRole('heading', {name: 'Операции'}).closest('article') as HTMLElement
  expect(within(operationsCard).getByText('Активные: 3')).toBeInTheDocument()
  expect(within(operationsCard).getByText('С ошибками: 1')).toBeInTheDocument()
})

test('shows dashes when operation counts are unavailable', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(okJson({
    ...healthPayload(),
    status: 'degraded',
    operations: {active: null, failed: null},
  })))
  render(<AdminOverviewPage />)
  await screen.findByRole('region', {name: 'Состояние системы'})
  const operationsCard = screen.getByRole('heading', {name: 'Операции'}).closest('article') as HTMLElement
  expect(within(operationsCard).getByText('Активные: —')).toBeInTheDocument()
  expect(within(operationsCard).getByText('С ошибками: —')).toBeInTheDocument()
})

test('shows database error and a dash for a missing migration', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(okJson({
    ...healthPayload(),
    status: 'degraded',
    database: {status: 'error', migration: null},
  })))
  render(<AdminOverviewPage />)
  await screen.findByRole('region', {name: 'Состояние системы'})

  expect(within(
    screen.getByRole('heading', {name: 'Backend'}).closest('article') as HTMLElement,
  ).getByText('Работает')).toBeInTheDocument()
  const databaseCard = screen.getByRole('heading', {name: 'База данных'}).closest('article') as HTMLElement
  expect(within(databaseCard).getByText('Ошибка')).toBeInTheDocument()
  expect(within(databaseCard).getByText('—')).toBeInTheDocument()
  expect(within(databaseCard).queryByText('Работает')).not.toBeInTheDocument()
})
