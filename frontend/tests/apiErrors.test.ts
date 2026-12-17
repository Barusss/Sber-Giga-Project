import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { ApiError, createHttpError, normalizeApiError } from '../src/api/errors'
import { request } from '../src/api/client'
import { clearDiagnostics, getDiagnostics } from '../src/debug/diagnostics'

function fakeResponse(status: number, body: unknown, statusText = ''): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText,
    json: async () => body,
  } as Response
}

beforeEach(() => {
  clearDiagnostics()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

test('unknown error becomes ApiError with friendly message and detail', () => {
  const result = normalizeApiError(new Error('boom'))
  expect(result).toBeInstanceOf(ApiError)
  expect(result.kind).toBe('unknown')
  expect(result.detail).toBe('boom')
  expect(result.retryable).toBe(false)
  expect(result.message).toBe('Не удалось выполнить запрос. Повторите попытку.')
})

test('network failure is retryable and actionable', () => {
  const error = normalizeApiError(new TypeError('Failed to fetch'))
  expect(error.kind).toBe('network')
  expect(error.retryable).toBe(true)
  expect(error.detail).toBe('Failed to fetch')
  expect(error.message).toBe('Не удалось связаться с сервером. Проверьте, что backend запущен, и повторите попытку.')
})

test('normalization does not rewrap an existing ApiError', () => {
  const original = new ApiError('network', 'msg', 'detail', {retryable: true})
  expect(normalizeApiError(original)).toBe(original)
})

test('timeout error is retryable', () => {
  const error = normalizeApiError(new DOMException('signal timed out', 'TimeoutError'))
  expect(error.kind).toBe('timeout')
  expect(error.retryable).toBe(true)
  expect(error.message).toBe('Сервер не ответил вовремя. Повторите попытку.')
})

test('abort error is not retryable and is not treated as timeout', () => {
  const error = normalizeApiError(new DOMException('aborted', 'AbortError'))
  expect(error.kind).toBe('aborted')
  expect(error.retryable).toBe(false)
  expect(error.message).toBe('Запрос отменён.')
})

test('HTTP 401 is not retryable and asks to sign in again', () => {
  const error = createHttpError(401, 'Unauthorized', null)
  expect(error.kind).toBe('unauthorized')
  expect(error.status).toBe(401)
  expect(error.retryable).toBe(false)
  expect(error.message).toBe('Сессия недействительна. Войдите в систему повторно.')
})

test('HTTP 403 explains missing permissions', () => {
  const error = createHttpError(403, 'Forbidden', null)
  expect(error.kind).toBe('forbidden')
  expect(error.status).toBe(403)
  expect(error.retryable).toBe(false)
  expect(error.message).toBe('Недостаточно прав для этого действия.')
})

test('HTTP 404 reports missing data and keeps backend detail', () => {
  const error = createHttpError(404, 'Not Found', 'Проект не найден')
  expect(error.kind).toBe('not_found')
  expect(error.status).toBe(404)
  expect(error.message).toBe('Запрошенные данные не найдены. Обновите страницу и повторите попытку.')
  expect(error.detail).toBe('Проект не найден')
})

test.each([500, 502, 503, 504])('HTTP %i is a retryable server error', (status) => {
  const error = createHttpError(status, 'Server Error', null)
  expect(error.kind).toBe('server')
  expect(error.status).toBe(status)
  expect(error.retryable).toBe(true)
  expect(error.message).toBe('Сервер не смог выполнить запрос. Повторите попытку позже.')
})

test('HTTP 400 is not classified as a server error', () => {
  expect(createHttpError(400, 'Bad Request', null).kind).not.toBe('server')
})

test('HTTP 400 keeps a non-empty string backend detail as message', () => {
  const error = createHttpError(400, 'Bad Request', '  Поле обязательно  ')
  expect(error.kind).toBe('http')
  expect(error.message).toBe('Поле обязательно')
  expect(error.detail).toBe('Поле обязательно')
})

test('HTTP 400 without detail gives a friendly fallback', () => {
  const error = createHttpError(400, 'Bad Request', null)
  expect(error.message).toBe('Не удалось выполнить запрос. Проверьте введённые данные и повторите попытку.')
  expect(error.detail).toBe('400 Bad Request')
})

test('HTTP 400 with object detail serializes it instead of [object Object]', () => {
  const payload = {field: 'name', reason: 'required'}
  const error = createHttpError(400, 'Bad Request', payload)
  expect(error.detail).toBe(JSON.stringify(payload))
  expect(error.message).not.toContain('[object Object]')
})

test('HTTP 422 with array detail keeps technical JSON', () => {
  const payload = [{loc: ['body', 'name'], msg: 'required'}]
  const error = createHttpError(422, 'Unprocessable Entity', payload)
  expect(error.detail).toBe(JSON.stringify(payload))
  expect(error.message).toBe('Не удалось выполнить запрос. Проверьте введённые данные и повторите попытку.')
})

test('request throws a retryable server ApiError for HTTP 503', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(fakeResponse(503, {detail: 'Service unavailable'}, 'Service Unavailable')))
  const error = await request('/projects').catch(e => e) as ApiError
  expect(error).toBeInstanceOf(ApiError)
  expect(error.kind).toBe('server')
  expect(error.retryable).toBe(true)
})

test('request throws a network ApiError when fetch rejects', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))
  const error = await request('/projects').catch(e => e) as ApiError
  expect(error).toBeInstanceOf(ApiError)
  expect(error.kind).toBe('network')
})

test('request returns successful JSON unchanged', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(fakeResponse(200, {id: 'p1', name: 'Проект'})))
  await expect(request('/projects/p1')).resolves.toEqual({id: 'p1', name: 'Проект'})
})

test('request returns undefined for HTTP 204 without parsing JSON', async () => {
  const json = vi.fn()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ok: true, status: 204, json} as unknown as Response))
  await expect(request('/projects/p1', {method: 'DELETE'})).resolves.toBeUndefined()
  expect(json).not.toHaveBeenCalled()
})

test('diagnostics receives the technical error detail, not only the friendly text', async () => {
  const json = vi.fn().mockRejectedValue(new Error('no body'))
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
    ok: false, status: 503, statusText: 'Service Unavailable', json,
  } as unknown as Response))
  await request('/projects').catch(() => undefined)
  const latest = getDiagnostics()[0]
  expect(latest.status).toBe('error')
  expect(latest.detail).toBe('503 Service Unavailable')
})
