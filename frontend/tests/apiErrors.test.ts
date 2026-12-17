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
