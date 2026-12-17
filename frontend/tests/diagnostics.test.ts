import { beforeEach, expect, test } from 'vitest'
import {
  beginDiagnostic, clearDiagnostics, getDiagnostics, groupDiagnostics,
  type DiagnosticEntry,
} from '../src/debug/diagnostics'

function entry(id: number, overrides: Partial<DiagnosticEntry> = {}): DiagnosticEntry {
  return {
    id,
    kind: 'operation',
    title: 'GET /projects',
    detail: 'HTTP 200',
    status: 'success',
    history: [{at: 1000 + id, message: 'HTTP 200'}],
    startedAt: 1000 + id,
    updatedAt: 1000 + id,
    ...overrides,
  }
}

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

test('groups consecutive identical diagnostic events and keeps the latest time', () => {
  const groups = groupDiagnostics([entry(3), entry(2), entry(1)])
  expect(groups).toHaveLength(1)
  expect(groups[0].count).toBe(3)
  expect(groups[0].updatedAt).toBe(1003)
  expect(groups[0].history).toEqual(entry(3).history)
})

test('does not group events with different detail or kind', () => {
  const groups = groupDiagnostics([
    entry(3, {detail: 'HTTP 500'}),
    entry(2),
    entry(1, {kind: 'polling'}),
  ])
  expect(groups.map(group => group.count)).toEqual([1, 1, 1])
})

test('splits groups when status changes', () => {
  const groups = groupDiagnostics([
    entry(3, {status: 'error'}),
    entry(2),
    entry(1),
  ])
  expect(groups.map(group => group.count)).toEqual([1, 2])
})

test('keeps single events with count 1 and returns an empty list for no events', () => {
  expect(groupDiagnostics([entry(1)])[0].count).toBe(1)
  expect(groupDiagnostics([])).toEqual([])
})

test('does not mutate the input entries', () => {
  const entries = [entry(3), entry(2), entry(1)]
  const snapshot = JSON.stringify(entries)
  groupDiagnostics(entries)
  expect(JSON.stringify(entries)).toBe(snapshot)
})
