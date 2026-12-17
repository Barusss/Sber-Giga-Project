import { expect, test } from 'vitest'
import { normativeStep } from '../src/pages/normativeProgress'

const base = {
  selectedDocId: '',
  extracting: false,
  checking: false,
  references: null,
  report: null,
}

test('returns document step when no document is selected', () => {
  expect(normativeStep(base)).toBe('document')
})

test('returns extract step when a document is selected without references', () => {
  expect(normativeStep({...base, selectedDocId: 'd1'})).toBe('extract')
  expect(normativeStep({...base, selectedDocId: 'd1', references: {codes: []}})).toBe('extract')
})

test('extracting takes priority over existing references', () => {
  expect(normativeStep({
    ...base,
    selectedDocId: 'd1',
    extracting: true,
    references: {codes: ['ГОСТ 1']},
    report: {total: 1},
  })).toBe('extract')
})

test('returns check step when references contain codes', () => {
  expect(normativeStep({
    ...base,
    selectedDocId: 'd1',
    references: {codes: ['ГОСТ 1']},
  })).toBe('check')
})

test('checking takes priority over an existing report', () => {
  expect(normativeStep({
    ...base,
    selectedDocId: 'd1',
    checking: true,
    references: {codes: ['ГОСТ 1']},
    report: {total: 1},
  })).toBe('check')
})

test('returns result step when a report exists and no check is active', () => {
  expect(normativeStep({
    ...base,
    selectedDocId: 'd1',
    references: {codes: ['ГОСТ 1']},
    report: {total: 1},
  })).toBe('result')
})
