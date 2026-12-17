import { afterEach, expect, test } from 'vitest'
import { clearAdminToken, getAdminToken, hasAdminToken, saveAdminToken } from '../src/admin/auth'

afterEach(() => {
  sessionStorage.clear()
})

test('saveAdminToken stores the trimmed token in sessionStorage and not localStorage', () => {
  saveAdminToken('  secret-token  ')
  expect(getAdminToken()).toBe('secret-token')
  expect(sessionStorage.getItem('expertise.admin.token')).toBe('secret-token')
  expect(localStorage.length).toBe(0)
})

test('hasAdminToken is false for an empty token', () => {
  expect(hasAdminToken()).toBe(false)
  saveAdminToken('   ')
  expect(getAdminToken()).toBe('')
  expect(hasAdminToken()).toBe(false)
})

test('clearAdminToken removes the stored token', () => {
  saveAdminToken('secret')
  expect(hasAdminToken()).toBe(true)
  clearAdminToken()
  expect(getAdminToken()).toBe('')
  expect(hasAdminToken()).toBe(false)
})
