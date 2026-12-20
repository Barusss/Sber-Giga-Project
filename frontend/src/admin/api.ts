import { API, request } from '../api/client'
import { ApiError } from '../api/errors'
import { clearAdminToken, getAdminToken } from './auth'

export type AdminHealth = {
  status: 'ok' | 'degraded'
  backend: {status: 'ok'; git_sha: string}
  database: {status: 'ok' | 'error'; migration: string | null}
  operations: {active: number | null; failed: number | null}
}

export type AdminAvailability = 'enabled' | 'disabled' | 'unreachable'

export async function checkAdminAvailability(): Promise<AdminAvailability> {
  try {
    const response = await fetch(`${API}/admin/health`, {cache: 'no-store'})
    if (response.status === 404) return 'disabled'
    if (response.status === 401 || response.status === 200) return 'enabled'
    return 'unreachable'
  } catch {
    return 'unreachable'
  }
}

export async function adminRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers)
  if (!headers.has('X-Admin-Token')) headers.set('X-Admin-Token', getAdminToken())
  try {
    return await request<T>(path, {...options, headers})
  } catch (error) {
    if (error instanceof ApiError && error.kind === 'unauthorized') clearAdminToken()
    throw error
  }
}

export type BenchmarkSummary = {
  id: string
  created_at: string
  dataset_id: string
  dataset_sha256: string
  mode: 'reference' | 'live'
  split: string
  repeats: number
  git_sha: string
  model_config: {model: string; thinking?: string; max_tokens?: number}
  case_count: number
  task_success: {passed: number; total: number; percent: number | null}
  tool_calling: {requested_calls: number; valid_calls: number; expected_calls: number;
    successful_matching_calls: number; correct_percent: number | null; tool_accuracy_percent: number | null}
  latency: {scope: string; count: number; p50: number | null; p95: number | null; warning: string | null}
}
export type BenchmarkDetail = BenchmarkSummary & {cases: {
  case_id: string; repeat: number; category: string; task_success: boolean; expected_relation: string;
  error: string | null; latency_ms: number
}[]}
export type BenchmarkComparison = {
  baseline: BenchmarkSummary; candidate: BenchmarkSummary; compatible: boolean
  delta: Record<string, number | null>
}

export const benchmarkRuns = (offset = 0, signal?: AbortSignal) =>
  adminRequest<{items: BenchmarkSummary[]; next_offset: number | null}>(`/admin/benchmarks?offset=${offset}`, {signal})
export const benchmarkDetail = (id: string, signal?: AbortSignal) =>
  adminRequest<BenchmarkDetail>(`/admin/benchmarks/${encodeURIComponent(id)}`, {signal})
export const compareBenchmarkRuns = (baseline: string, candidate: string, signal?: AbortSignal) =>
  adminRequest<BenchmarkComparison>(`/admin/benchmarks/compare?baseline=${encodeURIComponent(baseline)}&candidate=${encodeURIComponent(candidate)}`, {signal})
