import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { ExpertiseLogsPage } from '../src/pages/ExpertiseLogsPage'
import { clearDiagnostics } from '../src/debug/diagnostics'

function response(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    statusText: 'OK',
    json: async () => body,
  } as unknown as Response
}

function renderPage() {
  return render(<MemoryRouter><ExpertiseLogsPage /></MemoryRouter>)
}

beforeEach(() => {
  clearDiagnostics()
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
})

test('shows a friendly message and retry action when the log fails to load', async () => {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response([]))
    return Promise.reject(new TypeError('Failed to fetch'))
  }))
  renderPage()
  const alert = await screen.findByRole('alert')
  expect(alert).toHaveTextContent(
    'Не удалось связаться с сервером. Проверьте, что backend запущен, и повторите попытку.',
  )
  expect(screen.getByRole('button', {name: 'Повторить'})).toBeInTheDocument()
  expect(screen.queryByRole('heading', {name: 'Операций пока нет'})).not.toBeInTheDocument()
  expect(screen.queryByRole('status', {name: 'Загружаем операции…'})).not.toBeInTheDocument()
})

test('retry recovers when the initial project list request failed', async () => {
  const user = userEvent.setup()
  let projectCalls = 0
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) {
      projectCalls++
      if (projectCalls === 1) return Promise.reject(new TypeError('Failed to fetch'))
      return Promise.resolve(response([{id: 'p1', name: 'Проект A'}]))
    }
    if (url.includes('/expertise-logs/')) {
      return Promise.resolve(response({items: [], next_offset: null, enabled: true, payloads_enabled: false}))
    }
    return Promise.resolve(response({}))
  }))
  renderPage()
  await screen.findByRole('alert')
  expect(projectCalls).toBe(1)
  await user.click(screen.getByRole('button', {name: 'Повторить'}))
  await waitFor(() => expect(projectCalls).toBe(2))
  expect(await screen.findByRole('option', {name: 'Проект A'})).toBeInTheDocument()
  expect(await screen.findByRole('heading', {name: 'Операций пока нет', level: 3})).toBeInTheDocument()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

test('shows skeleton while operations load and hides it when loaded', async () => {
  let resolveRuns: (value: Response) => void = () => undefined
  const pendingRuns = new Promise<Response>(resolve => { resolveRuns = resolve })
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response([]))
    if (url.includes('/expertise-logs/')) return pendingRuns
    return Promise.resolve(response({}))
  }))
  renderPage()
  expect(await screen.findByRole('status', {name: 'Загружаем операции…'})).toBeInTheDocument()
  expect(screen.queryByRole('heading', {name: 'Операций пока нет'})).not.toBeInTheDocument()
  resolveRuns(response({items: [], next_offset: null, enabled: true, payloads_enabled: false}))
  expect(await screen.findByRole('heading', {name: 'Операций пока нет', level: 3})).toBeInTheDocument()
  expect(screen.queryByRole('status', {name: 'Загружаем операции…'})).not.toBeInTheDocument()
})

test('retry repeats the log request when the user asks', async () => {
  const user = userEvent.setup()
  let logRequests = 0
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response([]))
    logRequests++
    return Promise.reject(new TypeError('Failed to fetch'))
  }))
  renderPage()
  await screen.findByRole('alert')
  expect(logRequests).toBe(1)
  await user.click(screen.getByRole('button', {name: 'Повторить'}))
  await waitFor(() => expect(logRequests).toBeGreaterThanOrEqual(2))
  expect(await screen.findByRole('alert')).toHaveTextContent('Не удалось связаться с сервером.')
})

test('shows empty state when there are no operations', async () => {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response([]))
    if (url.includes('/expertise-logs/')) {
      return Promise.resolve(response({items: [], next_offset: null, enabled: true, payloads_enabled: false}))
    }
    return Promise.resolve(response({}))
  }))
  renderPage()
  expect(await screen.findByRole('heading', {name: 'Операций пока нет', level: 3})).toBeInTheDocument()
  expect(screen.getByText('Журнал наполнится после загрузки документов, извлечения нормативов или запуска сверки.')).toBeInTheDocument()
  expect(screen.getByRole('button', {name: 'Назад'})).toBeDisabled()
  expect(screen.getByRole('button', {name: 'Далее'})).toBeDisabled()
})

test('shows admin diagnostics link only when admin is enabled', async () => {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response([]))
    if (url.includes('/expertise-logs/')) {
      return Promise.resolve(response({items: [], next_offset: null, enabled: true, payloads_enabled: false}))
    }
    return Promise.resolve(response({}))
  }))
  vi.stubEnv('VITE_ADMIN_ENABLED', 'false')
  const first = renderPage()
  await screen.findByRole('heading', {name: 'Операций пока нет', level: 3})
  expect(screen.queryByRole('link', {name: 'Диагностика администратора'})).not.toBeInTheDocument()
  first.unmount()
  vi.stubEnv('VITE_ADMIN_ENABLED', 'true')
  renderPage()
  expect(await screen.findByRole('link', {name: 'Диагностика администратора'}))
    .toHaveAttribute('href', '/admin/diagnostics')
})

test('call detail failure stays separate from the list error', async () => {
  const user = userEvent.setup()
  const run = {
    run_id: 'run1', timestamp: '2026-12-17T10:00:00Z', operation_kind: 'comparison', capture_payloads: false,
  }
  const call = {
    call_id: 'c1', timestamp: '2026-12-17T10:00:01Z', phase: 'matching', service: 'DeepSeek',
    status: 'success', elapsed_ms: 100, prompt_tokens: 10, completion_tokens: 5, total_tokens: 15, events: 2,
  }
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response([]))
    if (url.includes('/calls/c1')) return Promise.reject(new TypeError('Failed to fetch'))
    if (url.includes('/calls?')) return Promise.resolve(response({items: [call], next_offset: null}))
    if (url.includes('/expertise-logs/')) {
      return Promise.resolve(response({items: [run], next_offset: null, enabled: true, payloads_enabled: false}))
    }
    return Promise.resolve(response({}))
  }))
  renderPage()
  const openButton = await screen.findByRole('button', {name: 'Открыть'})
  await user.click(openButton)
  expect(await screen.findByText('Запрос и ответ')).toBeInTheDocument()
  expect(await screen.findByText(
    'Не удалось связаться с сервером. Проверьте, что backend запущен, и повторите попытку.',
  )).toBeInTheDocument()
  expect(screen.getByRole('table')).toBeInTheDocument()
  expect(screen.queryByRole('button', {name: 'Повторить'})).not.toBeInTheDocument()
})
