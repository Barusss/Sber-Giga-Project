import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { AdminTokenForm } from '../src/admin/AdminTokenForm'
import { getAdminToken } from '../src/admin/auth'
import { clearDiagnostics } from '../src/debug/diagnostics'

function fakeResponse(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 401 ? 'Unauthorized' : 'OK',
    json: async () => body,
  } as unknown as Response
}

beforeEach(() => {
  clearDiagnostics()
  sessionStorage.clear()
})

afterEach(() => {
  vi.unstubAllGlobals()
  sessionStorage.clear()
})

test('empty token does not send a request', async () => {
  const user = userEvent.setup()
  const fetchMock = vi.fn()
  vi.stubGlobal('fetch', fetchMock)
  render(<AdminTokenForm onSaved={vi.fn()} />)
  expect(screen.getByLabelText('Токен администратора')).toHaveAttribute('type', 'password')
  await user.click(screen.getByRole('button', {name: 'Войти'}))
  expect(fetchMock).not.toHaveBeenCalled()
})

test('successful check saves the token and calls onSaved', async () => {
  const user = userEvent.setup()
  const onSaved = vi.fn()
  const fetchMock = vi.fn().mockResolvedValue(fakeResponse(200, {status: 'ok'}))
  vi.stubGlobal('fetch', fetchMock)
  render(<AdminTokenForm onSaved={onSaved} />)
  await user.type(screen.getByLabelText('Токен администратора'), '  secret-token  ')
  await user.click(screen.getByRole('button', {name: 'Войти'}))
  await waitFor(() => expect(onSaved).toHaveBeenCalledWith('secret-token'))
  expect(getAdminToken()).toBe('secret-token')
  const [, init] = fetchMock.mock.calls[0] as [string, RequestInit]
  const headers = new Headers(init.headers)
  expect(headers.get('X-Admin-Token')).toBe('secret-token')
})

test('401 does not save the token and shows an access error', async () => {
  const user = userEvent.setup()
  const onSaved = vi.fn()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(fakeResponse(401, {detail: 'Admin access required'})))
  render(<AdminTokenForm onSaved={onSaved} />)
  await user.type(screen.getByLabelText('Токен администратора'), 'wrong-token')
  await user.click(screen.getByRole('button', {name: 'Войти'}))
  expect(await screen.findByRole('alert')).toHaveTextContent(
    'Токен не принят. Проверьте и введите снова.',
  )
  expect(getAdminToken()).toBe('')
  expect(onSaved).not.toHaveBeenCalled()
})

test('network failure shows a friendly error without saving the token', async () => {
  const user = userEvent.setup()
  const onSaved = vi.fn()
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))
  render(<AdminTokenForm onSaved={onSaved} />)
  await user.type(screen.getByLabelText('Токен администратора'), 'secret-token')
  await user.click(screen.getByRole('button', {name: 'Войти'}))
  expect(await screen.findByRole('alert')).toHaveTextContent(
    'Не удалось связаться с сервером. Проверьте, что backend запущен, и повторите попытку.',
  )
  expect(getAdminToken()).toBe('')
  expect(onSaved).not.toHaveBeenCalled()
})
