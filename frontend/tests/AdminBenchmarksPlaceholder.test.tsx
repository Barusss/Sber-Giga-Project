import { render, screen } from '@testing-library/react'
import { expect, test, vi, afterEach } from 'vitest'
import { AdminBenchmarksPlaceholder } from '../src/admin/AdminBenchmarksPlaceholder'

afterEach(() => vi.unstubAllGlobals())

test('renders empty state after fetching saved results', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({items: [], next_offset: null}), {status: 200})))
  render(<AdminBenchmarksPlaceholder />)
  expect(await screen.findByText('Нет сохранённых прогонов.')).toBeInTheDocument()
})

test('renders metrics, counts, reference label and details from API', async () => {
  const run = {id: 'run1', created_at: '2026-01-01T00:00:00Z', dataset_id: 'targeted-v2', dataset_sha256: 'a'.repeat(64),
    mode: 'reference', split: 'evaluation', repeats: 1, git_sha: 'b'.repeat(40), model_config: {model: 'scripted-reference'},
    case_count: 32, task_success: {passed: 24, total: 32, percent: 75},
    tool_calling: {requested_calls: 0, expected_calls: 32, successful_matching_calls: 0, correct_percent: null, tool_accuracy_percent: 0},
    latency: {scope: 'local_reference', count: 32, p50: 10, p95: 20, warning: null}}
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) =>
    new Response(JSON.stringify(String(input).includes('/run1') ? {...run, cases: [{case_id:'tc-01', repeat:1, category:'search',task_success:true,latency_ms:10}]} : {items:[run], next_offset:null}), {status:200})))
  render(<AdminBenchmarksPlaceholder/>)
  expect(await screen.findByText('24 / 32 задач')).toBeInTheDocument()
  expect(screen.getByText('0 / 0 вызовов')).toBeInTheDocument()
  expect(screen.getByText('Эталон (без модели)', {exact:true})).toBeInTheDocument()
  expect(await screen.findByText('tc-01')).toBeInTheDocument()
})
