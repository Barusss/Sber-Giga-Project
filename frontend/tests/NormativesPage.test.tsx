import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { NormativesPage } from '../src/pages/NormativesPage'
import { clearDiagnostics } from '../src/debug/diagnostics'

function response(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 503 ? 'Service Unavailable' : status === 200 ? 'OK' : '',
    json: async () => body,
  } as unknown as Response
}

function errorResponse(status: number, detail?: unknown): Response {
  const json = detail === undefined
    ? vi.fn().mockRejectedValue(new Error('no body'))
    : vi.fn().mockResolvedValue({detail})
  return {
    ok: false,
    status,
    statusText: status === 503 ? 'Service Unavailable' : 'Error',
    json,
  } as unknown as Response
}

function renderPage() {
  return render(<MemoryRouter><NormativesPage /></MemoryRouter>)
}

function LocationProbe() {
  const location = useLocation()
  return <div data-testid="location-search">{location.search}</div>
}

function currentSearchParams(): URLSearchParams {
  return new URLSearchParams(screen.getByTestId('location-search').textContent ?? '')
}

function renderPageAt(initialEntry: string) {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <NormativesPage />
      <LocationProbe />
    </MemoryRouter>,
  )
}

async function settleRegistry() {
  await waitFor(() => {
    const section = screen.getByRole('heading', {name: 'Сохранённый реестр'}).closest('section')
    expect(section).not.toHaveAttribute('aria-busy', 'true')
  })
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(r => { resolve = r })
  return {promise, resolve}
}

beforeEach(() => {
  clearDiagnostics()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

test('shows document selection as the current normative step before a document is chosen', async () => {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response(200, []))
    if (url.includes('/normatives')) return Promise.resolve(response(200, []))
    return Promise.resolve(response(200, {}))
  }))
  renderPage()
  await screen.findByRole('heading', {name: 'Реестр пока пуст', level: 3})
  const stepper = screen.getByRole('list', {name: 'Этапы проверки нормативов'})
  const current = within(stepper).getAllByRole('listitem')
    .filter(item => item.getAttribute('aria-current') === 'step')
  expect(current).toHaveLength(1)
  expect(current[0]).toHaveTextContent('Выбор документа')
})

test('advances normative stepper to check after selecting a document with extracted references', async () => {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.endsWith('/projects')) return Promise.resolve(response(200, [{id: 'p1', name: 'Проект A'}]))
    if (url.includes('/projects/p1/documents')) {
      return Promise.resolve(response(200, [{
        id: 'd1', project_id: 'p1', kind: 'znp', filename: 'znp.docx', created_at: '2026-10-21T10:00:00Z',
      }]))
    }
    if (url.includes('/documents/d1/normative-references')) {
      return Promise.resolve(response(200, {
        document_id: 'd1', codes: ['ГОСТ 1'], official_codes: ['ГОСТ 1'],
      }))
    }
    if (url.includes('/normatives')) return Promise.resolve(response(200, []))
    return Promise.resolve(response(200, {}))
  }))
  renderPage()
  await screen.findByRole('option', {name: 'Проект A'})
  fireEvent.change(screen.getByLabelText('Проект'), {target: {value: 'p1'}})
  await screen.findByRole('option', {name: 'znp.docx'})
  fireEvent.change(screen.getByLabelText('Документ'), {target: {value: 'd1'}})
  await waitFor(() => {
    const stepper = screen.getByRole('list', {name: 'Этапы проверки нормативов'})
    const current = within(stepper).getAllByRole('listitem')
      .find(item => item.getAttribute('aria-current') === 'step')
    expect(current).toHaveTextContent('Проверка в Росстандарте')
  })
  expect(screen.queryByText(/Шаг 1\./)).not.toBeInTheDocument()
  expect(screen.queryByText(/Шаг 2\./)).not.toBeInTheDocument()
})

test('shows registry load error inside the saved registry card', async () => {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response(200, []))
    if (url.includes('/normatives')) return Promise.reject(new TypeError('Failed to fetch'))
    return Promise.resolve(response(200, {}))
  }))
  renderPage()
  const alert = await screen.findByRole('alert')
  expect(alert).toHaveTextContent(
    'Не удалось связаться с сервером. Проверьте, что backend запущен, и повторите попытку.',
  )
  const registryHeading = screen.getByRole('heading', { name: 'Сохранённый реестр' })
  expect(registryHeading.closest('section')).toContainElement(alert)
  expect(screen.queryByRole('heading', { name: 'Реестр пока пуст' })).not.toBeInTheDocument()
  expect(screen.queryByRole('status', { name: 'Загружаем сохранённый реестр…' })).not.toBeInTheDocument()
  expect(screen.queryByRole('table')).not.toBeInTheDocument()
})

test('retry reloads registry with current filters and keeps them', async () => {
  const user = userEvent.setup()
  const normative = {
    id: 'n1', code: 'ГОСТ 32144-2013', title: 'Нормы качества электроэнергии', status: 'active',
  }
  const calls: string[] = []
  let failCount = 3
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response(200, []))
    if (url.includes('/normatives')) {
      calls.push(url)
      if (failCount > 0) {
        failCount--
        return Promise.reject(new TypeError('Failed to fetch'))
      }
      return Promise.resolve(response(200, [normative]))
    }
    return Promise.resolve(response(200, {}))
  }))
  renderPage()
  await screen.findByRole('alert')

  const searchInput = screen.getByPlaceholderText('Поиск по коду или названию...')
  fireEvent.change(searchInput, {target: {value: 'ГОСТ'}})
  await waitFor(() => expect(calls.length).toBeGreaterThanOrEqual(2))
  await screen.findByRole('alert')

  const statusSelect = screen.getByLabelText('Статус')
  fireEvent.change(statusSelect, {target: {value: 'active'}})
  await waitFor(() => expect(calls.length).toBeGreaterThanOrEqual(3))
  await screen.findByRole('alert')

  await user.click(await screen.findByRole('button', {name: 'Повторить'}))
  expect(await screen.findByText('ГОСТ 32144-2013')).toBeInTheDocument()
  expect(searchInput).toHaveValue('ГОСТ')
  expect(statusSelect).toHaveValue('active')
  const lastUrl = new URL(calls[calls.length - 1])
  expect(lastUrl.searchParams.get('search')).toBe('ГОСТ')
  expect(lastUrl.searchParams.get('status')).toBe('active')
})

test('keeps manual save errors separate from registry load errors', async () => {
  const user = userEvent.setup()
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response(200, []))
    if (url.includes('/normatives') && init?.method === 'POST') {
      return Promise.resolve(errorResponse(503, 'База недоступна'))
    }
    if (url.includes('/normatives')) return Promise.resolve(response(200, []))
    return Promise.resolve(response(200, {}))
  })
  vi.stubGlobal('fetch', fetchMock)
  renderPage()
  await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThanOrEqual(2))

  await user.click(screen.getByText('Добавить норматив вручную'))
  await user.type(screen.getByLabelText('Обозначение'), 'ГОСТ 123')
  await user.type(screen.getByLabelText('Наименование'), 'Тест')
  await user.click(screen.getByRole('button', {name: 'Добавить'}))
  const alert = await screen.findByRole('alert')
  expect(alert).toHaveTextContent('Сервер не смог выполнить запрос. Повторите попытку позже.')
  expect(screen.queryByRole('button', {name: 'Повторить'})).not.toBeInTheDocument()
})

test('shows an empty state when the saved registry is empty', async () => {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/normatives')) return Promise.resolve(response(200, []))
    if (url.includes('/projects')) return Promise.resolve(response(200, []))
    return Promise.resolve(response(200, {}))
  }))
  renderPage()
  expect(await screen.findByRole('heading', {name: 'Реестр пока пуст', level: 3})).toBeInTheDocument()
  expect(screen.getByText('Добавьте норматив вручную или извлеките ссылки из документа.')).toBeInTheDocument()
  expect(screen.queryByText('Реестр пуст.')).not.toBeInTheDocument()
  expect(screen.queryByRole('table')).not.toBeInTheDocument()
  expect(screen.getAllByRole('button', {name: /Извлечь/})).toHaveLength(1)
})

test('shows registry skeleton during first load and hides empty state', async () => {
  const pending = deferred<Response>()
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response(200, []))
    if (url.includes('/normatives')) return pending.promise
    return Promise.resolve(response(200, {}))
  }))
  renderPage()
  expect(screen.getByRole('status', {name: 'Загружаем сохранённый реестр…'})).toBeInTheDocument()
  expect(screen.queryByRole('heading', {name: 'Реестр пока пуст'})).not.toBeInTheDocument()
  expect(screen.queryByRole('table')).not.toBeInTheDocument()
  pending.resolve(response(200, [{
    id: 'n1', code: 'ГОСТ 32144-2013', title: 'Нормы качества электроэнергии', status: 'active',
  }]))
  expect(await screen.findByText('ГОСТ 32144-2013')).toBeInTheDocument()
  expect(screen.queryByRole('status', {name: 'Загружаем сохранённый реестр…'})).not.toBeInTheDocument()
})

test('keeps existing registry rows while refiltering and marks the registry busy', async () => {
  const second = deferred<Response>()
  let normativesCalls = 0
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response(200, []))
    if (url.includes('/normatives')) {
      normativesCalls++
      if (normativesCalls === 1) {
        return Promise.resolve(response(200, [{
          id: 'n1', code: 'ГОСТ 32144-2013', title: 'Нормы качества электроэнергии', status: 'active',
        }]))
      }
      return second.promise
    }
    return Promise.resolve(response(200, {}))
  }))
  renderPage()
  expect(await screen.findByText('ГОСТ 32144-2013')).toBeInTheDocument()
  const registry = screen.getByRole('heading', {name: 'Сохранённый реестр'}).closest('section') as HTMLElement

  fireEvent.change(screen.getByPlaceholderText('Поиск по коду или названию...'), {target: {value: 'ГОСТ'}})
  await waitFor(() => expect(normativesCalls).toBe(2))
  expect(screen.getByText('ГОСТ 32144-2013')).toBeInTheDocument()
  expect(screen.queryByRole('status', {name: 'Загружаем сохранённый реестр…'})).not.toBeInTheDocument()
  expect(registry).toHaveAttribute('aria-busy', 'true')

  second.resolve(response(200, []))
  expect(await screen.findByRole('heading', {name: 'Нормативы по текущему фильтру не найдены', level: 3})).toBeInTheDocument()
  expect(screen.queryByText('ГОСТ 32144-2013')).not.toBeInTheDocument()
  expect(registry).not.toHaveAttribute('aria-busy', 'true')
})

test('keeps old registry rows and shows the error above them when refresh fails', async () => {
  let normativesCalls = 0
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response(200, []))
    if (url.includes('/normatives')) {
      normativesCalls++
      if (normativesCalls === 1) {
        return Promise.resolve(response(200, [{
          id: 'n1', code: 'ГОСТ 32144-2013', title: 'Нормы качества электроэнергии', status: 'active',
        }]))
      }
      return Promise.reject(new TypeError('Failed to fetch'))
    }
    return Promise.resolve(response(200, {}))
  }))
  renderPage()
  expect(await screen.findByText('ГОСТ 32144-2013')).toBeInTheDocument()
  fireEvent.change(screen.getByPlaceholderText('Поиск по коду или названию...'), {target: {value: 'ГОСТ'}})
  const alert = await screen.findByRole('alert')
  expect(screen.getByText('ГОСТ 32144-2013')).toBeInTheDocument()
  const table = screen.getByRole('table')
  expect(alert.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
})

test('manual normative editor is collapsed by default and opens on summary click', async () => {
  const user = userEvent.setup()
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response(200, []))
    if (url.includes('/normatives')) return Promise.resolve(response(200, []))
    return Promise.resolve(response(200, {}))
  }))
  renderPage()
  await screen.findByRole('heading', {name: 'Реестр пока пуст', level: 3})
  const editor = document.getElementById('normative-editor') as HTMLDetailsElement
  expect(editor.tagName).toBe('DETAILS')
  expect(editor).not.toHaveAttribute('open')
  await user.click(screen.getByText('Добавить норматив вручную'))
  expect(editor).toHaveAttribute('open')
  expect(screen.getByLabelText('Обозначение')).toBeInTheDocument()
})

test('starting edit from a registry row opens the manual form with the selected normative', async () => {
  const user = userEvent.setup()
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response(200, []))
    if (url.includes('/normatives')) {
      return Promise.resolve(response(200, [{
        id: 'n1', code: 'ГОСТ 32144-2013', title: 'Нормы качества электроэнергии', status: 'active',
      }]))
    }
    return Promise.resolve(response(200, {}))
  }))
  renderPage()
  expect(await screen.findByText('ГОСТ 32144-2013')).toBeInTheDocument()
  await user.click(screen.getByRole('button', {name: 'Изменить'}))
  const editor = document.getElementById('normative-editor') as HTMLDetailsElement
  expect(editor).toHaveAttribute('open')
  expect(screen.getByText('Редактирование норматива')).toBeInTheDocument()
  expect(screen.getByLabelText('Обозначение')).toHaveValue('ГОСТ 32144-2013')
})

test('shows a dash for a normative without replacement', async () => {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response(200, []))
    if (url.includes('/normatives')) {
      return Promise.resolve(response(200, [{
        id: 'n1', code: 'ГОСТ 1', title: 'Тест', status: 'active', replacement: null,
      }]))
    }
    return Promise.resolve(response(200, {}))
  }))
  renderPage()
  const row = (await screen.findByText('ГОСТ 1')).closest('tr') as HTMLElement
  const cells = within(row).getAllByRole('cell')
  expect(cells[3]).toHaveTextContent('—')
})

test('restores registry search from URL and sends it to the API', async () => {
  const calls: string[] = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response(200, []))
    if (url.includes('/normatives')) {
      calls.push(url)
      return Promise.resolve(response(200, []))
    }
    return Promise.resolve(response(200, {}))
  }))
  renderPageAt('/?q=ГОСТ')
  expect(screen.getByPlaceholderText('Поиск по коду или названию...')).toHaveValue('ГОСТ')
  await waitFor(() => expect(calls.length).toBeGreaterThanOrEqual(1))
  await settleRegistry()
  expect(new URL(calls[0]).searchParams.get('search')).toBe('ГОСТ')
})

test('updates URL query when typing in registry search and clears it when emptied', async () => {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response(200, []))
    if (url.includes('/normatives')) return Promise.resolve(response(200, []))
    return Promise.resolve(response(200, {}))
  }))
  renderPageAt('/')
  await screen.findByRole('heading', {name: 'Реестр пока пуст', level: 3})
  const searchInput = screen.getByPlaceholderText('Поиск по коду или названию...')

  fireEvent.change(searchInput, {target: {value: 'ГОСТ'}})
  expect(currentSearchParams().get('q')).toBe('ГОСТ')
  await settleRegistry()

  fireEvent.change(searchInput, {target: {value: ''}})
  expect(currentSearchParams().has('q')).toBe(false)
  await settleRegistry()
})

test('restores registry status filter from URL and updates the query on change', async () => {
  const calls: string[] = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response(200, []))
    if (url.includes('/normatives')) {
      calls.push(url)
      return Promise.resolve(response(200, []))
    }
    return Promise.resolve(response(200, {}))
  }))
  renderPageAt('/?status=active')
  const statusSelect = screen.getByLabelText('Статус')
  expect(statusSelect).toHaveValue('active')
  await waitFor(() => expect(calls.length).toBeGreaterThanOrEqual(1))
  await settleRegistry()
  expect(new URL(calls[0]).searchParams.get('status')).toBe('active')

  fireEvent.change(statusSelect, {target: {value: 'obsolete'}})
  expect(currentSearchParams().get('status')).toBe('obsolete')
  await settleRegistry()

  fireEvent.change(statusSelect, {target: {value: ''}})
  expect(currentSearchParams().has('status')).toBe(false)
  await settleRegistry()
})

test('treats unknown registry status query as an empty filter', async () => {
  const calls: string[] = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response(200, []))
    if (url.includes('/normatives')) {
      calls.push(url)
      return Promise.resolve(response(200, []))
    }
    return Promise.resolve(response(200, {}))
  }))
  renderPageAt('/?status=garbage')
  expect(screen.getByLabelText('Статус')).toHaveValue('')
  await waitFor(() => expect(calls.length).toBeGreaterThanOrEqual(1))
  await settleRegistry()
  expect(new URL(calls[0]).searchParams.get('status')).toBeNull()
})

test('resets both registry filters in URL and requests the unfiltered list', async () => {
  const user = userEvent.setup()
  const normative = {
    id: 'n1', code: 'ГОСТ 32144-2013', title: 'Нормы качества электроэнергии', status: 'active',
  }
  const calls: string[] = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response(200, []))
    if (url.includes('/normatives')) {
      calls.push(url)
      const filtered = new URL(url).searchParams.toString().length > 0
      return Promise.resolve(response(200, filtered ? [] : [normative]))
    }
    return Promise.resolve(response(200, {}))
  }))
  renderPageAt('/?q=ГОСТ&status=obsolete')
  expect(screen.getByPlaceholderText('Поиск по коду или названию...')).toHaveValue('ГОСТ')
  expect(screen.getByLabelText('Статус')).toHaveValue('obsolete')
  expect(await screen.findByRole('heading', {
    name: 'Нормативы по текущему фильтру не найдены', level: 3,
  })).toBeInTheDocument()

  await user.click(screen.getByRole('button', {name: 'Сбросить фильтры'}))
  expect(await screen.findByText('ГОСТ 32144-2013')).toBeInTheDocument()
  expect(screen.getByPlaceholderText('Поиск по коду или названию...')).toHaveValue('')
  expect(screen.getByLabelText('Статус')).toHaveValue('')
  expect(currentSearchParams().toString()).toBe('')
  expect(new URL(calls[calls.length - 1]).searchParams.toString()).toBe('')
})

test('shows filter empty state and resets registry filters', async () => {
  const user = userEvent.setup()
  const normative = {
    id: 'n1', code: 'ГОСТ 32144-2013', title: 'Нормы качества электроэнергии', status: 'active',
  }
  const calls: string[] = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/projects')) return Promise.resolve(response(200, []))
    if (url.includes('/normatives')) {
      calls.push(url)
      const hasFilters = new URL(url).searchParams.toString().length > 0
      return Promise.resolve(response(200, hasFilters ? [] : [normative]))
    }
    return Promise.resolve(response(200, {}))
  }))
  renderPage()
  expect(await screen.findByText('ГОСТ 32144-2013')).toBeInTheDocument()

  const searchInput = screen.getByPlaceholderText('Поиск по коду или названию...')
  const statusSelect = screen.getByLabelText('Статус')
  fireEvent.change(searchInput, {target: {value: 'ГОСТ'}})
  await waitFor(() => expect(calls.length).toBeGreaterThanOrEqual(2))
  expect(await screen.findByRole('heading', {
    name: 'Нормативы по текущему фильтру не найдены', level: 3,
  })).toBeInTheDocument()
  expect(screen.getByText('Измените поисковый запрос или выберите другой статус.')).toBeInTheDocument()

  fireEvent.change(statusSelect, {target: {value: 'obsolete'}})
  await waitFor(() => {
    const params = new URL(calls[calls.length - 1]).searchParams
    expect(params.get('status')).toBe('obsolete')
  })
  await screen.findByRole('heading', {name: 'Нормативы по текущему фильтру не найдены', level: 3})

  await user.click(screen.getByRole('button', {name: 'Сбросить фильтры'}))
  expect(await screen.findByText('ГОСТ 32144-2013')).toBeInTheDocument()
  expect(searchInput).toHaveValue('')
  expect(statusSelect).toHaveValue('')
  const lastParams = new URL(calls[calls.length - 1]).searchParams
  expect(lastParams.toString()).toBe('')
})
