import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, test, vi } from 'vitest'
import { CreateProjectDialog } from '../src/pages/CreateProjectDialog'

function response(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 201 ? 'Created' : status === 503 ? 'Service Unavailable' : 'OK',
    json: async () => body,
  } as unknown as Response
}

afterEach(() => {
  vi.unstubAllGlobals()
})

test('disables submit while the project name is empty', () => {
  render(<CreateProjectDialog onClose={vi.fn()} onCreated={vi.fn()} />)
  expect(screen.getByRole('button', {name: 'Создать и открыть'})).toBeDisabled()
})

test('focuses the project name input when opened', () => {
  render(<CreateProjectDialog onClose={vi.fn()} onCreated={vi.fn()} />)
  expect(screen.getByLabelText('Название проекта')).toHaveFocus()
})

test('does not allow closing while project creation is in flight', async () => {
  const user = userEvent.setup()
  let resolveCreate: (value: Response) => void = () => undefined
  const pending = new Promise<Response>(resolve => { resolveCreate = resolve })
  vi.stubGlobal('fetch', vi.fn().mockReturnValue(pending))
  const onClose = vi.fn()
  const onCreated = vi.fn()
  render(<CreateProjectDialog onClose={onClose} onCreated={onCreated} />)
  await user.type(screen.getByLabelText('Название проекта'), 'Проект')
  await user.click(screen.getByRole('button', {name: 'Создать и открыть'}))
  const closeButton = screen.getByRole('button', {name: 'Закрыть окно'})
  expect(closeButton).toBeDisabled()
  fireEvent.click(closeButton)
  fireEvent(screen.getByRole('dialog'), new Event('cancel', {cancelable: true}))
  expect(onClose).not.toHaveBeenCalled()
  resolveCreate(response(201, {
    id: 'p1', name: 'Проект', state: 'draft', created_at: '2026-10-21T10:00:00Z',
  }))
  await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1))
})

test('sends a trimmed project name and calls onCreated', async () => {
  const user = userEvent.setup()
  const onCreated = vi.fn()
  const fetchMock = vi.fn().mockResolvedValue(response(201, {
    id: 'p1', name: 'Новый проект', state: 'draft', created_at: '2026-10-21T10:00:00Z',
  }))
  vi.stubGlobal('fetch', fetchMock)
  render(<CreateProjectDialog onClose={vi.fn()} onCreated={onCreated} />)
  await user.type(screen.getByLabelText('Название проекта'), '  Новый проект  ')
  await user.click(screen.getByRole('button', {name: 'Создать и открыть'}))
  await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1))
  const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
  expect(String(url)).toContain('/projects')
  expect(init.method).toBe('POST')
  expect(JSON.parse(String(init.body))).toEqual({name: 'Новый проект'})
  expect(onCreated.mock.calls[0][0]).toMatchObject({id: 'p1', name: 'Новый проект'})
})

test('shows an HTTP 503 error inside the dialog and keeps it open', async () => {
  const user = userEvent.setup()
  const onCreated = vi.fn()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response(503, {detail: 'База недоступна'})))
  render(<CreateProjectDialog onClose={vi.fn()} onCreated={onCreated} />)
  await user.type(screen.getByLabelText('Название проекта'), 'Проект')
  await user.click(screen.getByRole('button', {name: 'Создать и открыть'}))
  expect(await screen.findByRole('alert')).toHaveTextContent(
    'Сервер не смог выполнить запрос. Повторите попытку позже.',
  )
  expect(screen.getByRole('dialog', {name: 'Новый проект'})).toBeInTheDocument()
  expect(onCreated).not.toHaveBeenCalled()
})

test('does not send a second request while creation is in flight', async () => {
  const user = userEvent.setup()
  let resolveCreate: (value: Response) => void = () => undefined
  const pending = new Promise<Response>(resolve => { resolveCreate = resolve })
  const fetchMock = vi.fn().mockReturnValue(pending)
  vi.stubGlobal('fetch', fetchMock)
  render(<CreateProjectDialog onClose={vi.fn()} onCreated={vi.fn()} />)
  await user.type(screen.getByLabelText('Название проекта'), 'Проект')
  await user.click(screen.getByRole('button', {name: 'Создать и открыть'}))
  const busyButton = screen.getByRole('button', {name: 'Создаём…'})
  expect(busyButton).toBeDisabled()
  await user.click(busyButton)
  expect(fetchMock).toHaveBeenCalledTimes(1)
  resolveCreate(response(201, {id: 'p1', name: 'Проект', state: 'draft', created_at: '2026-10-21T10:00:00Z'}))
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
})
