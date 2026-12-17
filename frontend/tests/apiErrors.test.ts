import { expect, test } from 'vitest'
import { ApiError, createHttpError, normalizeApiError } from '../src/api/errors'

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
