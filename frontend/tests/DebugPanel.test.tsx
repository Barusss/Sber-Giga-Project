import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { DebugPanel } from '../src/debug/DebugPanel'
import { beginDiagnostic, clearDiagnostics } from '../src/debug/diagnostics'

function addEvent(title: string, options: {polling?: boolean; status?: 'success' | 'error'} = {}) {
  const operation = beginDiagnostic(title, '', {polling: options.polling})
  if (options.status === 'error') operation.error('Ошибка сети')
  else operation.success('Готово')
}

beforeEach(() => {
  clearDiagnostics()
  vi.stubEnv('VITE_DEBUG_DIAGNOSTICS', 'false')
})

afterEach(() => {
  vi.unstubAllEnvs()
})

test('is hidden when the diagnostics flag is not enabled', () => {
  render(<DebugPanel />)
  expect(screen.queryByRole('button', {name: 'Открыть журнал диагностики'})).not.toBeInTheDocument()
  expect(screen.queryByText('Диагностика')).not.toBeInTheDocument()
})

test('opens the drawer and closes it with Escape when enabled', async () => {
  const user = userEvent.setup()
  vi.stubEnv('VITE_DEBUG_DIAGNOSTICS', 'true')
  render(<DebugPanel />)
  await user.click(screen.getByRole('button', {name: 'Открыть журнал диагностики'}))
  expect(screen.getByRole('dialog', {name: 'Журнал диагностики'})).toBeInTheDocument()
  fireEvent.keyDown(window, {key: 'Escape'})
  expect(screen.queryByRole('dialog', {name: 'Журнал диагностики'})).not.toBeInTheDocument()
})

test('hides polling events by default and shows them via the checkbox', async () => {
  const user = userEvent.setup()
  vi.stubEnv('VITE_DEBUG_DIAGNOSTICS', 'true')
  addEvent('GET /normal', {polling: false})
  addEvent('GET /poll', {polling: true})
  render(<DebugPanel />)
  await user.click(screen.getByRole('button', {name: 'Открыть журнал диагностики'}))
  expect(screen.getByText('GET /normal')).toBeInTheDocument()
  expect(screen.queryByText('GET /poll')).not.toBeInTheDocument()
  await user.click(screen.getByLabelText('Показывать фоновые запросы'))
  expect(screen.getByText('GET /poll')).toBeInTheDocument()
})

test('groups repeated events into one card with a repeat counter', async () => {
  const user = userEvent.setup()
  vi.stubEnv('VITE_DEBUG_DIAGNOSTICS', 'true')
  addEvent('GET /same')
  addEvent('GET /same')
  addEvent('GET /same')
  addEvent('GET /other')
  render(<DebugPanel />)
  await user.click(screen.getByRole('button', {name: 'Открыть журнал диагностики'}))
  expect(screen.getAllByText('GET /same')).toHaveLength(1)
  expect(screen.getByText('×3')).toBeInTheDocument()
  expect(screen.getByText('GET /other')).toBeInTheDocument()
  expect(screen.queryByText('×1')).not.toBeInTheDocument()
})

test('shows polling errors when errors-only filter is enabled', async () => {
  const user = userEvent.setup()
  vi.stubEnv('VITE_DEBUG_DIAGNOSTICS', 'true')
  addEvent('GET /poll-error', {polling: true, status: 'error'})
  render(<DebugPanel />)
  await user.click(screen.getByRole('button', {name: 'Открыть журнал диагностики'}))
  expect(screen.queryByText('GET /poll-error')).not.toBeInTheDocument()
  await user.click(screen.getByLabelText('Только ошибки'))
  expect(screen.getByText('GET /poll-error')).toBeInTheDocument()
})
