import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { afterEach, expect, test, vi } from 'vitest'
import { ProjectsPage } from '../src/pages/ProjectsPage'

function renderProjects() {
  return render(<MemoryRouter><ProjectsPage /></MemoryRouter>)
}

function SearchProbe() {
  const location = useLocation()
  return <div data-testid="location-search">{location.search}</div>
}

function currentSearchParams(): URLSearchParams {
  return new URLSearchParams(screen.getByTestId('location-search').textContent ?? '')
}

function renderProjectsAt(initialEntry: string) {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <ProjectsPage />
      <SearchProbe />
    </MemoryRouter>,
  )
}

function okProjects(): Response {
  return {
    ok: true,
    status: 200,
    statusText: 'OK',
    json: async () => [{id: 'p1', name: 'Проект A', state: 'draft', created_at: '2026-10-21T10:00:00Z'}],
  } as unknown as Response
}

function responseWith(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    statusText: 'OK',
    json: async () => body,
  } as unknown as Response
}

function projectNames(): (string | null | undefined)[] {
  return within(screen.getByRole('table')).getAllByRole('row').slice(1)
    .map(row => row.querySelector('td')?.textContent)
}

afterEach(() => {
  vi.unstubAllGlobals()
})

test('shows actionable error when projects fail to load', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValueOnce(new TypeError('Failed to fetch')))
  renderProjects()
  expect(await screen.findByRole('alert')).toHaveTextContent(
    'Не удалось связаться с сервером. Проверьте, что backend запущен, и повторите попытку.',
  )
  expect(screen.getByRole('button', { name: 'Повторить' })).toBeInTheDocument()
  expect(screen.queryByRole('heading', { name: 'Проектов пока нет' })).not.toBeInTheDocument()
})

test('retry reloads projects and clears the error', async () => {
  const user = userEvent.setup()
  let projectCalls = 0
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.endsWith('/projects')) {
      projectCalls++
      if (projectCalls === 1) return Promise.reject(new TypeError('Failed to fetch'))
      return Promise.resolve(okProjects())
    }
    return Promise.resolve(responseWith([]))
  })
  vi.stubGlobal('fetch', fetchMock)
  renderProjects()
  await screen.findByRole('alert')
  await user.click(screen.getByRole('button', { name: 'Повторить' }))
  expect(await screen.findByText('Проект A')).toBeInTheDocument()
  expect(projectCalls).toBe(2)
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

test('does not issue another request while retry is in flight', async () => {
  const user = userEvent.setup()
  let resolveSecond: (value: Response) => void = () => undefined
  const second = new Promise<Response>(resolve => { resolveSecond = resolve })
  let projectCalls = 0
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.endsWith('/projects')) {
      projectCalls++
      if (projectCalls === 1) return Promise.reject(new TypeError('Failed to fetch'))
      return second
    }
    return Promise.resolve(responseWith([]))
  })
  vi.stubGlobal('fetch', fetchMock)
  renderProjects()
  await screen.findByRole('alert')
  await user.click(screen.getByRole('button', { name: 'Повторить' }))
  expect(screen.getByRole('status', { name: 'Загружаем проекты…' })).toBeInTheDocument()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Повторить' })).not.toBeInTheDocument()
  expect(projectCalls).toBe(2)
  resolveSecond(okProjects())
  expect(await screen.findByText('Проект A')).toBeInTheDocument()
  expect(projectCalls).toBe(2)
  expect(screen.queryByRole('status', { name: 'Загружаем проекты…' })).not.toBeInTheDocument()
})

test('shows skeleton and keeps toolbar while projects are loading', async () => {
  let resolveFetch: (value: Response) => void = () => undefined
  const pending = new Promise<Response>(resolve => { resolveFetch = resolve })
  vi.stubGlobal('fetch', vi.fn().mockReturnValue(pending))
  renderProjects()
  expect(screen.getByRole('heading', { name: 'Проекты' })).toBeInTheDocument()
  expect(screen.getByRole('searchbox', { name: 'Поиск по проектам' })).toBeInTheDocument()
  expect(screen.getByRole('status', { name: 'Загружаем проекты…' })).toBeInTheDocument()
  expect(screen.queryByRole('heading', { name: 'Проектов пока нет' })).not.toBeInTheDocument()
  expect(screen.queryByRole('table')).not.toBeInTheDocument()
  resolveFetch({
    ok: true, status: 200, statusText: 'OK', json: async () => [],
  } as unknown as Response)
  expect(await screen.findByRole('heading', { name: 'Проектов пока нет' })).toBeInTheDocument()
  expect(screen.queryByRole('status', { name: 'Загружаем проекты…' })).not.toBeInTheDocument()
})

test('project row has one native project link and no duplicate open link', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(okProjects()))
  renderProjects()
  expect(await screen.findByRole('link', { name: 'Проект A' })).toHaveAttribute('href', '/projects/p1')
  expect(screen.queryByRole('link', { name: 'Открыть' })).not.toBeInTheDocument()
  const table = screen.getByRole('table')
  expect(within(table).getAllByRole('link')).toHaveLength(1)
})

test('opens a project from the keyboard using the native link', async () => {
  const user = userEvent.setup()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(okProjects()))
  render(
    <MemoryRouter initialEntries={['/']}>
      <Routes>
        <Route path="/" element={<ProjectsPage />} />
        <Route path="/projects/:projectId" element={<div>Страница проекта</div>} />
      </Routes>
    </MemoryRouter>,
  )
  const link = await screen.findByRole('link', { name: 'Проект A' })
  link.focus()
  await user.keyboard('{Enter}')
  expect(await screen.findByText('Страница проекта')).toBeInTheDocument()
})

test('sorts projects by creation date', async () => {
  const user = userEvent.setup()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(responseWith([
    {id: 'p2', name: 'Средний', state: 'draft', created_at: '2026-10-21T10:00:00Z'},
    {id: 'p3', name: 'Новый', state: 'draft', created_at: '2026-10-25T10:00:00Z'},
    {id: 'p1', name: 'Старый', state: 'draft', created_at: '2026-10-15T10:00:00Z'},
  ])))
  renderProjects()
  await screen.findByText('Средний')
  expect(projectNames()).toEqual(['Новый', 'Средний', 'Старый'])

  const sortSelect = screen.getByRole('combobox', {name: 'Сортировка проектов'})
  await user.selectOptions(sortSelect, 'created_asc')
  expect(projectNames()).toEqual(['Старый', 'Средний', 'Новый'])
})

test('sorts projects by name', async () => {
  const user = userEvent.setup()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(responseWith([
    {id: 'p2', name: 'Бета', state: 'draft', created_at: '2026-10-21T10:00:00Z'},
    {id: 'p1', name: 'Альфа', state: 'draft', created_at: '2026-10-22T10:00:00Z'},
    {id: 'p3', name: 'Гамма', state: 'draft', created_at: '2026-10-20T10:00:00Z'},
  ])))
  renderProjects()
  await screen.findByText('Бета')
  const sortSelect = screen.getByRole('combobox', {name: 'Сортировка проектов'})
  await user.selectOptions(sortSelect, 'name_asc')
  expect(projectNames()).toEqual(['Альфа', 'Бета', 'Гамма'])
  await user.selectOptions(sortSelect, 'name_desc')
  expect(projectNames()).toEqual(['Гамма', 'Бета', 'Альфа'])
})

test('restores project search from URL and filters projects', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(responseWith([
    {id: 'p1', name: 'Альфа', state: 'draft', created_at: '2026-10-21T10:00:00Z'},
    {id: 'p2', name: 'Бета', state: 'draft', created_at: '2026-10-21T10:00:00Z'},
  ])))
  renderProjectsAt('/?q=Альфа')
  expect(screen.getByRole('searchbox', {name: 'Поиск по проектам'})).toHaveValue('Альфа')
  expect(await screen.findByText('Альфа')).toBeInTheDocument()
  expect(screen.queryByText('Бета')).not.toBeInTheDocument()
})

test('updates URL query when typing in project search and clears it when emptied', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(okProjects()))
  renderProjectsAt('/')
  const search = screen.getByRole('searchbox', {name: 'Поиск по проектам'})
  await screen.findByText('Проект A')

  fireEvent.change(search, {target: {value: 'Проект'}})
  expect(currentSearchParams().get('q')).toBe('Проект')

  fireEvent.change(search, {target: {value: ''}})
  expect(currentSearchParams().has('q')).toBe(false)
})

test('restores project status filter from URL', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(responseWith([
    {id: 'p1', name: 'Черновик', state: 'draft', created_at: '2026-10-21T10:00:00Z'},
    {id: 'p2', name: 'Утверждённый', state: 'approved', created_at: '2026-10-22T10:00:00Z'},
  ])))
  renderProjectsAt('/?status=approved')
  expect(screen.getByLabelText('Статус проекта')).toHaveValue('approved')
  expect(await screen.findByText('Утверждённый')).toBeInTheDocument()
  expect(screen.queryByText('Черновик')).not.toBeInTheDocument()
})

test('updates URL when project status changes and removes it for all', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(okProjects()))
  renderProjectsAt('/')
  await screen.findByText('Проект A')
  const statusSelect = screen.getByLabelText('Статус проекта')

  fireEvent.change(statusSelect, {target: {value: 'approved'}})
  expect(currentSearchParams().get('status')).toBe('approved')

  fireEvent.change(statusSelect, {target: {value: 'all'}})
  expect(currentSearchParams().has('status')).toBe(false)
})

test('treats unknown project status query as all', async () => {
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.endsWith('/projects')) return Promise.resolve(okProjects())
    return Promise.resolve(responseWith([]))
  })
  vi.stubGlobal('fetch', fetchMock)
  renderProjectsAt('/?status=garbage')
  expect(screen.getByLabelText('Статус проекта')).toHaveValue('all')
  expect(screen.getByRole('searchbox', {name: 'Поиск по проектам'})).toBeInTheDocument()
  expect(await screen.findByText('Проект A')).toBeInTheDocument()
  await waitFor(() => expect(fetchMock.mock.calls.some(([u]) => String(u).includes('/comparisons'))).toBe(true))
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
})

test('restores project sort from URL', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(responseWith([
    {id: 'p2', name: 'Бета', state: 'draft', created_at: '2026-10-21T10:00:00Z'},
    {id: 'p1', name: 'Альфа', state: 'draft', created_at: '2026-10-22T10:00:00Z'},
    {id: 'p3', name: 'Гамма', state: 'draft', created_at: '2026-10-20T10:00:00Z'},
  ])))
  renderProjectsAt('/?sort=name_asc')
  expect(screen.getByRole('combobox', {name: 'Сортировка проектов'})).toHaveValue('name_asc')
  expect(await screen.findByText('Альфа')).toBeInTheDocument()
  expect(projectNames()).toEqual(['Альфа', 'Бета', 'Гамма'])
})

test('updates URL when project sort changes and removes default value', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(okProjects()))
  renderProjectsAt('/')
  await screen.findByText('Проект A')
  const sortSelect = screen.getByRole('combobox', {name: 'Сортировка проектов'})

  fireEvent.change(sortSelect, {target: {value: 'created_asc'}})
  expect(currentSearchParams().get('sort')).toBe('created_asc')

  fireEvent.change(sortSelect, {target: {value: 'created_desc'}})
  expect(currentSearchParams().has('sort')).toBe(false)
})

test('restores combined project filters from URL without overwriting each other', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(responseWith([
    {id: 'p2', name: 'Альфа новый', state: 'draft', created_at: '2026-10-22T10:00:00Z'},
    {id: 'p1', name: 'Альфа старый', state: 'draft', created_at: '2026-10-20T10:00:00Z'},
    {id: 'p3', name: 'Бета', state: 'draft', created_at: '2026-10-21T10:00:00Z'},
  ])))
  renderProjectsAt('/?q=Альфа&status=draft&sort=created_asc')
  expect(screen.getByRole('searchbox', {name: 'Поиск по проектам'})).toHaveValue('Альфа')
  expect(screen.getByLabelText('Статус проекта')).toHaveValue('draft')
  expect(screen.getByRole('combobox', {name: 'Сортировка проектов'})).toHaveValue('created_asc')
  expect(await screen.findByText('Альфа старый')).toBeInTheDocument()
  expect(projectNames()).toEqual(['Альфа старый', 'Альфа новый'])

  fireEvent.change(screen.getByRole('combobox', {name: 'Сортировка проектов'}), {target: {value: 'name_desc'}})
  expect(currentSearchParams().get('q')).toBe('Альфа')
  expect(currentSearchParams().get('status')).toBe('draft')
  expect(currentSearchParams().get('sort')).toBe('name_desc')
})

test('opens the project creation dialog, closes it on cancel and returns focus', async () => {
  const user = userEvent.setup()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(okProjects()))
  renderProjectsAt('/')
  await screen.findByText('Проект A')
  const openButton = screen.getByRole('button', {name: 'Создать проект'})
  await user.click(openButton)
  const dialog = await screen.findByRole('dialog', {name: 'Новый проект'})
  expect(dialog).toHaveAttribute('open')
  fireEvent(dialog, new Event('cancel', {cancelable: true}))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(openButton).toHaveFocus()
})

test('navigates to the created project from the creation dialog', async () => {
  const user = userEvent.setup()
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (init?.method === 'POST') {
      return Promise.resolve(responseWith({
        id: 'p1', name: 'Новый проект', state: 'draft', created_at: '2026-10-21T10:00:00Z',
      }))
    }
    if (url.includes('/projects')) return Promise.resolve(responseWith([]))
    return Promise.resolve(responseWith([]))
  })
  vi.stubGlobal('fetch', fetchMock)
  render(
    <MemoryRouter initialEntries={['/']}>
      <Routes>
        <Route path="/" element={<ProjectsPage />} />
        <Route path="/projects/:projectId" element={<div>Страница проекта</div>} />
      </Routes>
    </MemoryRouter>,
  )
  await screen.findByRole('heading', {name: 'Проектов пока нет'})
  await user.click(screen.getByRole('button', {name: 'Создать первый проект'}))
  expect(screen.getByRole('dialog', {name: 'Новый проект'})).toBeInTheDocument()
  await user.type(screen.getByLabelText('Название проекта'), 'Новый проект')
  await user.click(screen.getByRole('button', {name: 'Создать и открыть'}))
  expect(await screen.findByText('Страница проекта')).toBeInTheDocument()
})

test('shows onboarding steps on the projects page', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(okProjects()))
  renderProjects()
  expect(await screen.findByText('Проект A')).toBeInTheDocument()
  expect(screen.getByRole('region', {name: 'Как начать работу'})).toBeInTheDocument()
})

test('shows onboarding when there are no projects', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(responseWith([])))
  renderProjects()
  expect(await screen.findByRole('heading', {name: 'Проектов пока нет'})).toBeInTheDocument()
  expect(screen.getByRole('region', {name: 'Как начать работу'})).toBeInTheDocument()
})

test('keeps onboarding visible when projects have no comparison results yet', async () => {
  let resolveComparisons: (value: Response) => void = () => undefined
  const pendingComparisons = new Promise<Response>(resolve => { resolveComparisons = resolve })
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.endsWith('/projects')) return Promise.resolve(okProjects())
    if (url.includes('/comparisons')) return pendingComparisons
    return Promise.resolve(responseWith([]))
  })
  vi.stubGlobal('fetch', fetchMock)
  renderProjects()
  expect(await screen.findByText('Проект A')).toBeInTheDocument()
  await waitFor(() => expect(fetchMock.mock.calls.some(([u]) => String(u).includes('/comparisons'))).toBe(true))
  expect(screen.getByRole('region', {name: 'Как начать работу'})).toBeInTheDocument()
  await act(async () => {
    resolveComparisons(responseWith([{id: 'pair1', latest: null, run_count: 0}]))
  })
  expect(screen.getByRole('region', {name: 'Как начать работу'})).toBeInTheDocument()
})

test('hides onboarding after the first comparison result appears', async () => {
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.endsWith('/projects')) return Promise.resolve(okProjects())
    if (url.includes('/comparisons')) {
      return Promise.resolve(responseWith([{id: 'pair1', latest: {id: 'r1'}, run_count: 1}]))
    }
    return Promise.resolve(responseWith([]))
  })
  vi.stubGlobal('fetch', fetchMock)
  renderProjects()
  expect(await screen.findByText('Проект A')).toBeInTheDocument()
  await waitFor(() => expect(
    screen.queryByRole('region', {name: 'Как начать работу'}),
  ).not.toBeInTheDocument())
})

test('keeps onboarding visible when comparison results cannot be loaded', async () => {
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.endsWith('/projects')) return Promise.resolve(okProjects())
    if (url.includes('/comparisons')) return Promise.reject(new TypeError('Failed to fetch'))
    return Promise.resolve(responseWith([]))
  })
  vi.stubGlobal('fetch', fetchMock)
  renderProjects()
  expect(await screen.findByText('Проект A')).toBeInTheDocument()
  await waitFor(() => expect(fetchMock.mock.calls.some(([u]) => String(u).includes('/comparisons'))).toBe(true))
  await act(async () => { await Promise.resolve() })
  expect(screen.getByRole('region', {name: 'Как начать работу'})).toBeInTheDocument()
})

test('shows onboarding empty state when there are no projects', async () => {
  const user = userEvent.setup()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
    ok: true, status: 200, statusText: 'OK', json: async () => [],
  } as unknown as Response))
  renderProjects()
  expect(await screen.findByRole('heading', {name: 'Проектов пока нет'})).toBeInTheDocument()
  expect(screen.getByText('Создайте первый проект, чтобы загрузить документы и начать проверку.')).toBeInTheDocument()
  expect(screen.queryByRole('table')).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', {name: 'Создать первый проект'}))
  expect(screen.getByRole('heading', {name: 'Новый проект'})).toBeInTheDocument()
  expect(screen.getByLabelText('Название проекта')).toBeInTheDocument()
})

test('offers to reset filters when no projects match the current filter', async () => {
  const user = userEvent.setup()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(okProjects()))
  renderProjects()
  expect(await screen.findByText('Проект A')).toBeInTheDocument()

  const search = screen.getByRole('searchbox', {name: 'Поиск по проектам'})
  await user.type(search, 'нет такого')
  expect(screen.getByRole('heading', {name: 'По вашему запросу ничего не найдено'})).toBeInTheDocument()
  expect(screen.getByText('Измените поиск или сбросьте фильтр статуса.')).toBeInTheDocument()
  expect(screen.queryByRole('table')).not.toBeInTheDocument()

  await user.click(screen.getByRole('button', {name: 'Сбросить фильтры'}))
  expect(search).toHaveValue('')
  expect(screen.getByLabelText('Статус проекта')).toHaveValue('all')
  expect(await screen.findByText('Проект A')).toBeInTheDocument()
})
