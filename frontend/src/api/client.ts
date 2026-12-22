import {beginDiagnostic} from '../debug/diagnostics'
import {createHttpError, normalizeApiError} from './errors'
export const API = import.meta.env.VITE_API_URL ?? 'http://localhost:8000/api/v1'
export type Project = {id:string; name:string; state:'draft'|'approved'; created_at:string}
export type Document = {id:string;project_id:string;kind:'tu'|'znp'|'other';filename:string;created_at:string;pagination_kind?:'physical'|'logical'|'unknown';normative_extraction_completed?:boolean}
export type Fragment = {id:string;document_id:string;page:number;position:number;text:string;block_type?:string;extraction_method?:'ocr'|'text';section_path?:string|null}
export type Evidence = {document_id:string;znp_document_id?:string|null;fragment_id?:string|null;page?:number|null;quote:string;requirement_id?:string|null}
export type Finding = {id:string;project_id:string;module:string;type:string;severity:string;explanation:string;suggested_action:string|null;evidence:Evidence[];review_status:'pending'|'accepted'|'rejected'}
export type Normative = {id:string;code:string;title:string;status:'active'|'obsolete'|'unknown';replacement?:string|null;source_url?:string|null;registry_status?:string|null;checked_at?:string|null;updated_at?:string|null}

export type RequirementStatus = 'fulfilled' | 'missing' | 'needs_review'
export type RequirementStats = Record<RequirementStatus | 'total', number>
export type RequirementCategory =
  | 'power'
  | 'reliability'
  | 'voltage'
  | 'connection_point'
  | 'metering'
  | 'protection'
  | 'equipment'
  | 'other'

export type SourceExcerpt = {fragment_id: string; text: string; page?: number|null; start_offset?: number; end_offset?: number}

export type TURequirement = {
  id: string
  clause_number: string
  category: RequirementCategory
  text: string
  fragment_id?: string | null
  page?: number | null
  fragment_text?: string | null
  section_path?: string|null
  sources?: SourceExcerpt[]
  context_sources?: SourceExcerpt[]
  warnings?: string[]
}

export type ZNPClause = {
  id: string
  clause_number: string
  text: string
  fragment_id?: string | null
  page?: number | null
  fragment_text?: string | null
  section_path?: string|null
  sources?: SourceExcerpt[]
  context_sources?: SourceExcerpt[]
  warnings?: string[]
}

export type AssessmentOutcome = 'substantiated' | 'probable' | 'partial' | 'contradiction' | 'no_evidence' | 'incomplete'
export type RequirementAssessment = {
  outcome: AssessmentOutcome
  reasons: string[]
  covered_conditions: number
  total_conditions: number
  relevant_evidence_count: number
}

export type RequirementCheckItem = {
  id: string
  requirement: TURequirement
  status: RequirementStatus
  automatic_status?: RequirementStatus | null
  assessment?: RequirementAssessment
  confidence_score: number
  matched_clause?: ZNPClause | null
  tu_quote?: string | null
  znp_quote?: string | null
  reasoning?: string | null
  is_confirmed_by_human: boolean
  human_comment?: string | null
  human_override_status?: RequirementStatus | null
  tu_fragment_id?: string | null
  tu_page?: number | null
  tu_fragment_text?: string | null
  znp_fragment_id?: string | null
  znp_page?: number | null
  znp_fragment_text?: string | null
  channels?: string[]
  method?: string | null
  validation_details?: {
    partial_result?: {matching_unreviewed:number;coverage_unreviewed:number}
    matching_pending_atom_ids?: string[]
    condition_review_incomplete?: boolean
    version?: number
    pipeline?: string
    matches?: Array<{
      atom_id: string; clause_number: string; relation: string; quote: string
      link_id?: string; proposed_relation?: string; warnings?: string[]; tu_warnings?: string[]; znp_warnings?: string[]
      scope_consistent?: boolean; model_confidence_available?: boolean
      context_sources?: SourceExcerpt[]
      reasoning?: string; page?: number|null; fragment_id?: string|null; tu_fragment_id?: string|null; tu_page?: number|null
      confidence?: number|null; param_check?: {mismatches?: string[]; supports_safe?: boolean; comparison_status?: string; mismatch_types?: string[]}
      atom_text?: string; tu_quote?: string; source_phase?: string
      search_score?: number|null
    }>
    manual_candidates?: Array<{atom_id:string;clause_number:string;text:string;fragment_id?:string|null;sources?:SourceExcerpt[];search_score:number}>
    manual_candidates_total?: number
    review_only_matches?: Array<{
      link_id:string; atom_id:string; clause_number:string; atom_text:string; quote:string; tu_quote:string
      fragment_id?:string|null; tu_fragment_id?:string|null; proposed_relation:string; reasoning:string; review_reason:string
    }>
    obligations?: Array<{id: string; text: string; context: string}>
    obligation_coverage?: Array<{
      obligation_id: string; text: string; status: string; reasoning: string
      evidence_ids?: string[]; checked?: boolean
      model_covered?: boolean; model_object_consistent?: boolean
      blocking_reasons?: string[]; semantic_diagnostics?: string[];
      selected_blocking_warnings?: string[]; obligation_scope_uncertain?: boolean; scope_resolved_by_model?: boolean
      obligation_param_check?: {supports_safe?: boolean; mismatches?: string[]}
    }>
    contradiction_audit?: {
      candidates_checked: number
      complete?: boolean; skipped_uncovered?: boolean; unreviewed_count?: number
      confirmed: Array<{atom_id: string; clause_number: string; quote: string; fragment_id?:string|null; reasoning?: string}>
      uncertain_atom_ids: string[]
    }
    primary_candidate_evaluations?: number
    ai_model_evaluations?: number
    validated_links?: number
    targeted_diagnostics?: {
      candidates: number; candidates_total?: number; checked: boolean
      skip_reason?: string|null
      checked_candidates?: number; unchecked_candidates?: number
      truncated_responses?: number
      pairs?: Array<{status: string}>
    }
    source_coverage_incomplete?: boolean
    tu_source_coverage_incomplete?: boolean
    local_obligations_covered?: boolean
    candidate_limit_reached?: boolean
    targeted_incomplete?: boolean
    model_error?: string|null
    model_status?: string; model_reasoning?: string; items?: Array<{
    item_id: number; text: string; status: string
    evidence: Array<{document_id?: string; fragment_id?: string; clause_number: string; quote: string; page?: number | null}>
  }>}|null
}

export type RequestOptions = RequestInit & {diagnostics?: {polling?: boolean}}

export async function request<T>(path:string, options:RequestOptions={}):Promise<T> {
  const {diagnostics, ...init} = options
  const method = init.method ?? 'GET'
  const operation = beginDiagnostic(`${method} ${path.split('?')[0]}`, 'Запрос отправлен', {
    polling: diagnostics?.polling,
  })
  try {
    let response: Response
    try {
      response = await fetch(`${API}${path}`, init)
    } catch (error) {
      throw normalizeApiError(error)
    }
    if (!response.ok) {
      let backendDetail: unknown = null
      try {
        const body = await response.json() as {detail?: unknown} | null
        backendDetail = body?.detail ?? null
      } catch { /* non-JSON error */ }
      throw createHttpError(response.status, response.statusText, backendDetail)
    }
    if (response.status === 204) {
      operation.success(`HTTP ${response.status}`)
      return undefined as T
    }
    const result = await response.json() as T
    operation.success(`HTTP ${response.status}`)
    return result
  } catch (error) {
    const apiError = normalizeApiError(error)
    operation.error(apiError.detail || apiError.message)
    throw apiError
  }
}
export const json = (method:string, body:unknown):RequestInit=>({method,headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
