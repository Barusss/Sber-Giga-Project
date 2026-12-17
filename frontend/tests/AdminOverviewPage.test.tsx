import { fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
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

function serverError(): Response {
  return {
    ok: false,
    status: 503,
    statusText: 'Service Unavailable',
    json: async () => null,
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

test('refreshes health on button click without duplicate requests while refreshing', async () => {
  let resolveSecond: (value: Response) => void = () => undefined
  const second = new Promise<Response>(resolve => { resolveSecond = resolve })
  const fetchMock = vi.fn()
    .mockResolvedValueOnce(okJson(healthPayload()))
    .mockReturnValueOnce(second)
  vi.stubGlobal('fetch', fetchMock)
  render(<AdminOverviewPage />)
  await screen.findByRole('region', {name: 'Состояние системы'})

  const refreshButton = screen.getByRole('button', {name: 'Обновить'})
  fireEvent.click(refreshButton)
  fireEvent.click(refreshButton)
  const busyButton = screen.getByRole('button', {name: 'Обновляем…'})
  expect(busyButton).toBeDisabled()
  expect(fetchMock).toHaveBeenCalledTimes(2)

  resolveSecond(okJson({...healthPayload(), operations: {active: 2, failed: 0}}))
  expect(await screen.findByText('Активные: 2')).toBeInTheDocument()
  expect(screen.getByRole('button', {name: 'Обновить'})).toBeEnabled()
  expect(fetchMock).toHaveBeenCalledTimes(2)
})

test('shows a retryable error after HTTP 503 and recovers on retry', async () => {
  const user = userEvent.setup()
  const fetchMock = vi.fn()
    .mockResolvedValueOnce(serverError())
    .mockResolvedValueOnce(okJson(healthPayload()))
  vi.stubGlobal('fetch', fetchMock)
  render(<AdminOverviewPage />)
  expect(await screen.findByRole('alert')).toHaveTextContent(
    'Сервер не смог выполнить запрос. Повторите попытку позже.',
  )
  await user.click(screen.getByRole('button', {name: 'Повторить'}))
  expect(await screen.findByRole('region', {name: 'Состояние системы'})).toBeInTheDocument()
  expect(fetchMock).toHaveBeenCalledTimes(2)
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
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
