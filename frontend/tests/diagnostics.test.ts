import { beforeEach, expect, test } from 'vitest'
import { beginDiagnostic, clearDiagnostics, getDiagnostics } from '../src/debug/diagnostics'

beforeEach(() => {
  clearDiagnostics()
})

test('beginDiagnostic creates an operation event by default', () => {
  beginDiagnostic('GET /projects')
  expect(getDiagnostics()[0]?.kind).toBe('operation')
})

test('beginDiagnostic marks polling events when requested', () => {
  beginDiagnostic('GET /operations', '', {polling: true})
  expect(getDiagnostics()[0]?.kind).toBe('polling')
})
