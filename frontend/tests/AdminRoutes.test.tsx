import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { App } from '../src/main'
import { saveAdminToken } from '../src/admin/auth'
import { clearDiagnostics } from '../src/debug/diagnostics'

function okJson(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    statusText: 'OK',
    json: async () => body,
  } as unknown as Response
}

function renderApp(initialEntry: string) {
  return render(<MemoryRouter initialEntries={[initialEntry]}><App /></MemoryRouter>)
}

beforeEach(() => {
  clearDiagnostics()
  sessionStorage.clear()
  vi.stubEnv('VITE_ADMIN_ENABLED', 'false')
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.endsWith('/admin/health')) {
      return Promise.resolve(okJson({
        status: 'ok',
        backend: {status: 'ok', git_sha: 'abc123'},
        database: {status: 'ok', migration: '0015'},
        operations: {active: 0, failed: 0},
      }))
    }
    if (url.includes('/expertise-logs/')) {
      return Promise.resolve(okJson({
        items: [], next_offset: null, enabled: true, payloads_enabled: false,
      }))
    }
    if (url.includes('/normatives')) return Promise.resolve(okJson([]))
    if (url.endsWith('/projects')) return Promise.resolve(okJson([]))
    return Promise.resolve(okJson([]))
  }))
})

afterEach(() => {
  vi.unstubAllEnvs()
  vi.unstubAllGlobals()
  sessionStorage.clear()
})

test('shows admin overview when enabled with a saved token', async () => {
  vi.stubEnv('VITE_ADMIN_ENABLED', 'true')
  saveAdminToken('secret-token')
  renderApp('/admin')
  expect(screen.getByRole('heading', {name: 'Администрирование'})).toBeInTheDocument()
  expect(screen.getByRole('heading', {name: 'Обзор системы'})).toBeInTheDocument()
  expect(await screen.findByRole('region', {name: 'Состояние системы'})).toBeInTheDocument()
})

test('renders the existing operations log under /admin/diagnostics', async () => {
  vi.stubEnv('VITE_ADMIN_ENABLED', 'true')
  saveAdminToken('secret-token')
  renderApp('/admin/diagnostics')
  expect(await screen.findByRole('heading', {name: 'Журнал операций'})).toBeInTheDocument()
})

test('renders the benchmarks placeholder under /admin/benchmarks', async () => {
  vi.stubEnv('VITE_ADMIN_ENABLED', 'true')
  saveAdminToken('secret-token')
  renderApp('/admin/benchmarks')
  expect(await screen.findByText('Бенчмарки скоро будут доступны')).toBeInTheDocument()
})

test('keeps existing user routes available when admin is disabled', async () => {
  renderApp('/')
  expect(await screen.findByRole('heading', {name: 'Проекты'})).toBeInTheDocument()
  expect(screen.queryByRole('heading', {name: 'Администрирование'})).not.toBeInTheDocument()
})

test('keeps the public operations log route', async () => {
  renderApp('/logs')
  expect(await screen.findByRole('heading', {name: 'Журнал операций'})).toBeInTheDocument()
})

test('does not show the admin navigation link when admin is disabled', async () => {
  renderApp('/')
  await screen.findByRole('heading', {name: 'Проекты'})
  expect(screen.queryByRole('link', {name: 'Администрирование'})).not.toBeInTheDocument()
})

test('shows the admin navigation link when admin is enabled', async () => {
  vi.stubEnv('VITE_ADMIN_ENABLED', 'true')
  saveAdminToken('secret-token')
  renderApp('/')
  await screen.findByRole('heading', {name: 'Проекты'})
  expect(screen.getByRole('link', {name: 'Администрирование'})).toHaveAttribute('href', '/admin')
})
