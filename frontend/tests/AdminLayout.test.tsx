import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { AdminLayout } from '../src/admin/AdminLayout'
import { saveAdminToken } from '../src/admin/auth'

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
  vi.stubEnv('VITE_ADMIN_ENABLED', 'false')
})

afterEach(() => {
  vi.unstubAllEnvs()
  sessionStorage.clear()
})

test('redirects to the home page when admin is disabled', () => {
  renderAdmin('/admin')
  expect(screen.queryByRole('heading', {name: 'Администрирование'})).not.toBeInTheDocument()
  expect(screen.getByText('Главная')).toBeInTheDocument()
})

test('shows the token form when enabled without a saved token', () => {
  vi.stubEnv('VITE_ADMIN_ENABLED', 'true')
  renderAdmin('/admin')
  expect(screen.getByRole('heading', {name: 'Вход в администрирование'})).toBeInTheDocument()
  expect(screen.getByLabelText('Токен администратора')).toBeInTheDocument()
  expect(screen.queryByRole('link', {name: 'Обзор'})).not.toBeInTheDocument()
})

test('shows admin navigation when enabled with a saved token', () => {
  vi.stubEnv('VITE_ADMIN_ENABLED', 'true')
  saveAdminToken('secret-token')
  renderAdmin('/admin')
  expect(screen.getByRole('heading', {name: 'Администрирование'})).toBeInTheDocument()
  expect(screen.getByRole('link', {name: 'Обзор'})).toHaveAttribute('href', '/admin')
  expect(screen.getByRole('link', {name: 'Диагностика'})).toHaveAttribute('href', '/admin/diagnostics')
  expect(screen.getByRole('link', {name: 'Бенчмарки'})).toHaveAttribute('href', '/admin/benchmarks')
  expect(screen.getByText('Обзор контент')).toBeInTheDocument()
})

test('marks only the diagnostics tab active on the diagnostics route', () => {
  vi.stubEnv('VITE_ADMIN_ENABLED', 'true')
  saveAdminToken('secret-token')
  renderAdmin('/admin/diagnostics')
  expect(screen.getByRole('link', {name: 'Диагностика'})).toHaveClass('active')
  expect(screen.getByRole('link', {name: 'Обзор'})).not.toHaveClass('active')
  expect(screen.getByRole('link', {name: 'Бенчмарки'})).not.toHaveClass('active')
  expect(screen.getByText('Диагностика контент')).toBeInTheDocument()
})
