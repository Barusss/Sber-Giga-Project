import { expect, test } from 'vitest'
import { mergeQuery } from '../src/components/queryParams'

test('keeps unrelated query parameters while setting new values', () => {
  const current = new URLSearchParams('status=approved&page=2')
  const next = mergeQuery(current, {q: 'Альфа'})
  expect(next.get('status')).toBe('approved')
  expect(next.get('page')).toBe('2')
  expect(next.get('q')).toBe('Альфа')
  expect(current.toString()).toBe('status=approved&page=2')
})

test('removes parameters set to null, undefined or empty string', () => {
  const current = new URLSearchParams('q=test&status=draft&sort=name_asc')
  const next = mergeQuery(current, {q: null, status: undefined, sort: ''})
  expect(next.toString()).toBe('')
})

test('returns a new URLSearchParams without mutating the input', () => {
  const current = new URLSearchParams('a=1')
  const next = mergeQuery(current, {a: '2'})
  expect(next).not.toBe(current)
  expect(current.get('a')).toBe('1')
  expect(next.get('a')).toBe('2')
})
