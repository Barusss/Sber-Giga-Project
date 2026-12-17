import { expect, test } from 'vitest'
import { ApiError, normalizeApiError } from '../src/api/errors'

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
