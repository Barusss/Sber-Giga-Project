import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { DebugPanel } from '../src/debug/DebugPanel'
import { clearDiagnostics } from '../src/debug/diagnostics'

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
