import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useEffect } from 'react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { AdminLayout } from '../src/admin/AdminLayout'
import { adminRequest } from '../src/admin/api'
import { getAdminToken, saveAdminToken } from '../src/admin/auth'

function response(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 401 ? 'Unauthorized' : 'Not Found',
    json: async () => body,
  } as unknown as Response
}

function renderAdmin(initialEntry = '/admin') {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Routes>
        <Route path="/" element={<div>Главная</div>} />
        <Route path="/admin" element={<AdminLayout />}>
          <Route index element={<div>Обзор контент</div>} />
          <Route path="diagnostics" element={<div>Диагностика контент</div>} />
          <Route path="benchmarks" element={<div>Бенчмарки контент</div>} />
        </Route>
      </Routes>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  sessionStorage.clear()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response(401, {detail: 'Admin access required'})))
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
  sessionStorage.clear()
})

test('shows an explicit disabled message when the backend hides admin', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response(404, {detail: 'Not Found'})))
  renderAdmin('/admin')
  expect(await screen.findByRole('heading', {name: 'Администрирование отключено'})).toBeInTheDocument()
  expect(screen.queryByLabelText('Токен администратора')).not.toBeInTheDocument()
  expect(screen.queryByText('Главная')).not.toBeInTheDocument()
})

test('shows the token form when enabled without a saved token', async () => {
  renderAdmin('/admin')
  expect(await screen.findByRole('heading', {name: 'Вход в администрирование'})).toBeInTheDocument()
  expect(screen.getByLabelText('Токен администратора')).toBeInTheDocument()
  expect(screen.queryByRole('link', {name: 'Обзор'})).not.toBeInTheDocument()
})

test('shows admin navigation when enabled with a saved token', async () => {
  saveAdminToken('secret-token')
  renderAdmin('/admin')
  expect(await screen.findByRole('heading', {name: 'Администрирование'})).toBeInTheDocument()
  expect(screen.getByRole('link', {name: 'Обзор'})).toHaveAttribute('href', '/admin')
  expect(screen.getByRole('link', {name: 'Диагностика'})).toHaveAttribute('href', '/admin/diagnostics')
  expect(screen.getByRole('link', {name: 'Бенчмарки'})).toHaveAttribute('href', '/admin/benchmarks')
  expect(screen.getByText('Обзор контент')).toBeInTheDocument()
})

test('marks only the diagnostics tab active on the diagnostics route', async () => {
  saveAdminToken('secret-token')
  renderAdmin('/admin/diagnostics')
  expect(await screen.findByRole('heading', {name: 'Администрирование'})).toBeInTheDocument()
  expect(screen.getByRole('link', {name: 'Диагностика'})).toHaveClass('active')
  expect(screen.getByRole('link', {name: 'Обзор'})).not.toHaveClass('active')
  expect(screen.getByRole('link', {name: 'Бенчмарки'})).not.toHaveClass('active')
  expect(screen.getByText('Диагностика контент')).toBeInTheDocument()
})

test('logout clears the token and returns to the token form', async () => {
  const user = userEvent.setup()
  saveAdminToken('secret-token')
  renderAdmin('/admin')
  expect(await screen.findByRole('heading', {name: 'Администрирование'})).toBeInTheDocument()
  await user.click(screen.getByRole('button', {name: 'Выйти'}))
  expect(await screen.findByRole('heading', {name: 'Вход в администрирование'})).toBeInTheDocument()
  expect(getAdminToken()).toBe('')
})

function UnauthorizedProbe() {
  useEffect(() => {
    void adminRequest('/admin/health').catch(() => undefined)
  }, [])
  return <div>Защищённый контент</div>
}

test('clears an invalid stored token and returns to the token form on 401', async () => {
  saveAdminToken('stale-token')
  render(
    <MemoryRouter initialEntries={['/admin']}>
      <Routes>
        <Route path="/admin" element={<AdminLayout />}>
          <Route index element={<UnauthorizedProbe />} />
        </Route>
      </Routes>
    </MemoryRouter>,
  )
  expect(await screen.findByRole('heading', {name: 'Вход в администрирование'})).toBeInTheDocument()
  expect(getAdminToken()).toBe('')
  expect(screen.queryByText('Защищённый контент')).not.toBeInTheDocument()
})
