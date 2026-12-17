import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { App } from '../src/main'
import { saveAdminToken } from '../src/admin/auth'
import { clearDiagnostics } from '../src/debug/diagnostics'

const healthPayload = {
  status: 'ok',
  backend: {status: 'ok', git_sha: 'abc123'},
  database: {status: 'ok', migration: '0015'},
  operations: {active: 0, failed: 0},
}

function response(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 401 ? 'Unauthorized' : 'Not Found',
    json: async () => body,
  } as unknown as Response
}

function renderApp(initialEntry: string) {
  return render(<MemoryRouter initialEntries={[initialEntry]}><App /></MemoryRouter>)
}

beforeEach(() => {
  clearDiagnostics()
  sessionStorage.clear()
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.endsWith('/admin/health')) {
      const token = new Headers(init?.headers).get('X-Admin-Token')
      if (token === 'secret-token') return Promise.resolve(response(200, healthPayload))
      return Promise.resolve(response(401, {detail: 'Admin access required'}))
    }
    if (url.includes('/expertise-logs/')) {
      return Promise.resolve(response(200, {
        items: [], next_offset: null, enabled: true, payloads_enabled: false,
      }))
    }
    if (url.includes('/normatives')) return Promise.resolve(response(200, []))
    if (url.endsWith('/projects')) return Promise.resolve(response(200, []))
    return Promise.resolve(response(200, []))
  }))
})

afterEach(() => {
  vi.unstubAllEnvs()
  vi.unstubAllGlobals()
  sessionStorage.clear()
})

test('shows admin overview when enabled with a saved token', async () => {
  saveAdminToken('secret-token')
  renderApp('/admin')
  expect(await screen.findByRole('heading', {name: 'Администрирование'})).toBeInTheDocument()
  expect(screen.getByRole('heading', {name: 'Обзор системы'})).toBeInTheDocument()
  expect(await screen.findByRole('region', {name: 'Состояние системы'})).toBeInTheDocument()
})

test('renders the existing operations log and debug panel under /admin/diagnostics', async () => {
  saveAdminToken('secret-token')
  renderApp('/admin/diagnostics')
  expect(await screen.findByRole('heading', {name: 'Журнал операций'})).toBeInTheDocument()
  expect(screen.getByRole('button', {name: 'Открыть журнал диагностики'})).toBeInTheDocument()
})

test('renders the benchmarks placeholder under /admin/benchmarks', async () => {
  saveAdminToken('secret-token')
  renderApp('/admin/benchmarks')
  expect(await screen.findByText('Бенчмарки скоро будут доступны')).toBeInTheDocument()
})

test('keeps existing user routes available and hides the debug panel when admin is disabled', async () => {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.endsWith('/admin/health')) return Promise.resolve(response(404, {detail: 'Not Found'}))
    return Promise.resolve(response(200, []))
  }))
  renderApp('/')
  expect(await screen.findByRole('heading', {name: 'Проекты'})).toBeInTheDocument()
  expect(screen.queryByRole('button', {name: 'Открыть журнал диагностики'})).not.toBeInTheDocument()
})

test('keeps the public operations log route without the debug panel', async () => {
  renderApp('/logs')
  expect(await screen.findByRole('heading', {name: 'Журнал операций'})).toBeInTheDocument()
  expect(screen.queryByRole('button', {name: 'Открыть журнал диагностики'})).not.toBeInTheDocument()
})

test('does not show the admin navigation link when admin is disabled', async () => {
  let adminProbes = 0
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.endsWith('/admin/health')) {
      adminProbes++
      return Promise.resolve(response(404, {detail: 'Not Found'}))
    }
    return Promise.resolve(response(200, []))
  }))
  renderApp('/')
  await screen.findByRole('heading', {name: 'Проекты'})
  await waitFor(() => expect(adminProbes).toBeGreaterThanOrEqual(1))
  expect(screen.queryByRole('link', {name: 'Администрирование'})).not.toBeInTheDocument()
})

test('shows the admin navigation link when admin is enabled', async () => {
  renderApp('/')
  await screen.findByRole('heading', {name: 'Проекты'})
  expect(await screen.findByRole('link', {name: 'Администрирование'})).toHaveAttribute('href', '/admin')
})
