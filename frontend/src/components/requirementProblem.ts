import type {RequirementCheckItem as Item, AssessmentOutcome} from '../api/client'

type Match = NonNullable<NonNullable<Item['validation_details']>['matches']>[number]
type Condition = NonNullable<NonNullable<Item['validation_details']>['obligation_coverage']>[number]

export const assessmentLabels: Record<AssessmentOutcome,string> = {
  substantiated:'Соответствие обосновано', probable:'Вероятное соответствие',
  partial:'Частичное соответствие', contradiction:'Выявлено противоречие',
  no_evidence:'Нужно найти подтверждение', incomplete:'Нужна дополнительная проверка',
}
export const assessmentOutcomes = Object.keys(assessmentLabels) as AssessmentOutcome[]
export const assessmentOutcome = (item:Item):AssessmentOutcome => item.assessment?.outcome || 'incomplete'
export const humanDecided = (item:Item) => item.is_confirmed_by_human && item.status !== 'needs_review'
// Preserve the existing automatic acceptance policy. Non-positive and questionable
// results always stay in the review queue, even for older stored fulfilled rows.
export const needsEngineerDecision = (item:Item) => !humanDecided(item) &&
  (item.status !== 'fulfilled' || assessmentOutcome(item) !== 'substantiated')
// Counts describe the presence of stored source pairs, independently of status.
export const hasQuotePair = (match:{tu_quote?:string|null;quote?:string|null}) =>
  Boolean(match.tu_quote?.trim() && match.quote?.trim())
export const selectedEvidenceIds = (item:Item) =>
  new Set((item.validation_details?.obligation_coverage || []).flatMap(c=>c.evidence_ids || []))
export function hasSavedQuotePair(item:Item) {
  const d=item.validation_details
  return [...(d?.matches || []),...(d?.review_only_matches || [])].some(hasQuotePair)
}
// These are lexical/semantic search suggestions, not validated evidence pairs.
export function savedManualCandidates(item:Item) {
  return (item.validation_details?.manual_candidates || []).filter(c=>c.text?.trim())
}
export function manualCandidateSummary(item:Item) {
  const shown=savedManualCandidates(item).length
  return {shown,total:Math.max(shown,item.validation_details?.manual_candidates_total ?? shown)}
}
// UI-only review categories. Do not change the stored assessment or approval policy.
export type ReviewOutcome = AssessmentOutcome | 'related' | 'possible_conflict' | 'candidates'
export const reviewLabels:Record<ReviewOutcome,string> = {
  ...assessmentLabels,
  related:'Найдены связанные положения',
  candidates:'Найдены потенциально связанные положения',
  possible_conflict:'Возможное расхождение — проверить',
}
export const reviewOutcomes:ReviewOutcome[] = ['substantiated','probable','partial','related','candidates','possible_conflict','contradiction','no_evidence','incomplete']
export function hasUnfinishedChecks(item:Item) {
  const d=item.validation_details
  const target=d?.targeted_diagnostics
  const audit=d?.contradiction_audit
  return Boolean(d?.model_error || d?.matching_pending_atom_ids?.length || d?.condition_review_incomplete ||
    d?.obligation_coverage?.some(c=>c.checked!==true) || d?.partial_result ||
    d?.targeted_incomplete || target?.skip_reason || target?.unchecked_candidates ||
    target?.pairs?.some(pair=>['failed','invalid_response','deferred','budget_deferred','pending'].includes(pair.status)) ||
    (audit?.unreviewed_count ?? 0)>0 || (audit?.complete===false && !audit.uncertain_atom_ids?.length))
}
export function reviewOutcome(item:Item):ReviewOutcome {
  const raw=assessmentOutcome(item)
  if(raw==='substantiated' || raw==='contradiction')return raw
  if(raw==='incomplete') {
    if(hasUnfinishedChecks(item))return 'incomplete'
    if(item.assessment?.reasons?.includes('possible_conflict') || item.validation_details?.contradiction_audit?.uncertain_atom_ids?.length)
      return 'possible_conflict'
    if(hasSavedQuotePair(item))return 'related'
  }
  if(raw==='no_evidence') {
    if(hasSavedQuotePair(item))return 'related'
    if(savedManualCandidates(item).length)return 'candidates'
  }
  return raw
}
export function reviewSummary(items:Item[]) {
  return {
    total:items.length,
    withQuotes:items.filter(hasSavedQuotePair).length,
    withSelected:items.filter(item=>{
      const ids=selectedEvidenceIds(item)
      return item.validation_details?.matches?.some(m=>m.link_id && ids.has(m.link_id) && hasQuotePair(m))
    }).length,
    substantiated:items.filter(item=>assessmentOutcome(item)==='substantiated').length,
    pending:items.filter(needsEngineerDecision).length,
    decided:items.filter(humanDecided).length,
  }
}
export const conditionConfirmed = (c:Condition) => c.status==='fulfilled' && c.checked===true &&
  !(c.blocking_reasons?.length) && !c.semantic_diagnostics?.includes('approval_party_mismatch')
export const conditionLabel = (c:Condition) => c.checked!==true ? 'Автоматическая проверка не завершена' :
  conditionConfirmed(c) ? 'Подтверждено автоматически' :
  c.status==='uncovered' ? 'Не найдено подтверждение' :
  c.model_covered && c.model_object_consistent ? 'Модель нашла соответствие — требуется проверка' : 'Нужна проверка условия'

const reasons:Record<string,string> = {
  approval_party_mismatch:'Различаются согласующие организации — сравните требование ТУ и цитату ЗнП.',
  approval_not_obtained:'Требуемое согласование не получено.',
  conflict_detected:'Обнаружено расхождение — сравните исходные цитаты.',
  possible_conflict:'Сопоставьте цитаты и уточните, есть ли действительное расхождение.',
  analysis_incomplete:'Часть автоматических проверок не выполнена; проверьте оставшиеся условия по документам.',
  insufficient_diagnostics:'Недостаточно сохранённых данных для достоверной оценки.',
  semantic_review_required:'Релевантные цитаты найдены. Проверьте применимость и смысл оставшихся условий.',
  insufficient_coverage:'Доказательства покрывают часть требования. Проверьте оставшиеся условия.',
  no_grounded_evidence:'В проверенном материале не найдено достаточных доказательств. Это не доказывает нарушение.',
  object_mismatch:'Сверьте объект требования ТУ с объектом в найденной цитате ЗнП.',
  scope_unresolved:'Уточните область действия условия по исходному разделу.',
  evidence_incomplete:'Уточните, достаточно ли найденных цитат для подтверждения условия.',
  model_rejected:'Модель не подтвердила полное выполнение условия.',
  link_scope_or_relation_invalid:'Цитата не подтверждает область действия или смысл требования.',
  invalid_evidence_ids:'Не удалось подтвердить принадлежность доказательств.',
  semantic_scope_uncertain:'Уточните контекст и область действия.',
  different_technical_subject:'Технический предмет или его применимость требуют уточнения.',
  technical_action_target_mismatch:'Проверьте назначение технического мероприятия.',
}
export function assessmentReason(code:string):string {
  if(code==='parameter:mismatch') return 'Обнаружено расхождение параметров — сравните значения и единицы в оригиналах.'
  if(code==='parameter:missing') return 'В выбранных цитатах недостаточно данных о требуемом параметре.'
  if(code.startsWith('parameter:')) return 'Уточните числовой параметр, единицу измерения или условия сравнения.'
  if(code.startsWith('missing_required_facet:')) return 'Не подтверждена одна из обязательных частей условия.'
  return reasons[code] || 'Уточните исходные данные и сохранённую диагностику.'
}

export function compact(text?:string|null, max=200) {
  const clean=(text||'').replace(/\s+/g,' ').trim()
  return clean.length>max ? clean.slice(0,max-1).trimEnd()+'…' : clean
}

// Presentation order only — preserve all matches and their original relations.
export function orderedEvidence(item:Item):Match[] {
  const ids=selectedEvidenceIds(item)
  const rank=(m:Match)=>{
    if(m.relation==='conflicts')return 0
    if(m.link_id && ids.has(m.link_id))return 1
    return 2
  }
  return [...(item.validation_details?.matches || [])].sort((a,b)=>rank(a)-rank(b))
}
export function reviewNotes(item:Item):string[] {
  const d=item.validation_details
  const notes:string[]=[]
  if(d?.source_coverage_incomplete || d?.tu_source_coverage_incomplete)
    notes.push('Уточните полноту или происхождение связанных исходных фрагментов.')
  if(d?.matching_pending_atom_ids?.length)
    notes.push('Часть положений ЗнП ещё не проверена на соответствие.')
  if(d?.condition_review_incomplete || d?.obligation_coverage?.some(c=>c.checked!==true))
    notes.push('Проверка отдельных обязательных условий не завершена.')
  if(d?.targeted_incomplete || d?.targeted_diagnostics?.skip_reason || d?.targeted_diagnostics?.unchecked_candidates)
    notes.push('Дополнительный поиск по этому требованию не завершён.')
  if(d?.model_error)
    notes.push('Один из этапов проверки завершился ошибкой модели.')
  if(d?.contradiction_audit?.uncertain_atom_ids?.length)
    notes.push('Аудит выявил возможные расхождения, которые требуют уточнения.')
  if(d?.contradiction_audit?.complete===false && (!d.contradiction_audit.uncertain_atom_ids?.length || (d.contradiction_audit.unreviewed_count ?? 0)>0))
    notes.push('Часть кандидатов на противоречие осталась без автоматической проверки.')
  for(const c of d?.obligation_coverage || []) {
    if(!conditionConfirmed(c)) {
      notes.push(...(c.obligation_param_check?.mismatches || []))
      notes.push(...(c.blocking_reasons || []).map(assessmentReason))
    }
  }
  const presentation=reviewOutcome(item)
  for(const code of item.assessment?.reasons || []) {
    if(code==='no_grounded_evidence' && (presentation==='related' || presentation==='candidates'))continue
    if(code==='analysis_incomplete' && presentation!=='incomplete')continue
    notes.push(assessmentReason(code))
  }
  return [...new Set(notes.filter(Boolean))]
}
export function requirementProblem(item:Item) {
  const d=item.validation_details
  const conditions=d?.obligation_coverage || []
  const matches=orderedEvidence(item)
  const gaps=conditions.filter(c=>!conditionConfirmed(c))
  const conflicts=matches.filter(m=>m.relation==='conflicts')
  const outcome=assessmentOutcome(item)
  const human=humanDecided(item)
  const presentation=reviewOutcome(item)
  const incomplete=presentation==='incomplete'
  const notes=reviewNotes(item)
  const evidence:Match|undefined = matches.find(m=>m.quote?.trim())
  const reason = human ? item.human_comment || 'Окончательное решение сохранено.' :
    outcome==='substantiated' ? 'Все обязательные условия обоснованы автоматически. Это аналитический результат.' :
    presentation==='related' ? (conditions.some(c=>c.model_covered===true && c.model_object_consistent===true && c.evidence_ids?.some(id=>matches.some(m=>m.link_id===id && hasQuotePair(m))))
      ? 'Модель нашла соответствие. Сверьте выбранные цитаты, чтобы подтвердить его применимость.'
      : 'Цитаты из ТУ и ЗнП найдены. Проверьте, достаточно ли их для подтверждения требования.') :
    presentation==='candidates' ? 'Поиск подобрал возможные положения ЗнП. Сравните их с ТУ: подтверждённых доказательств пока нет.' :
    presentation==='possible_conflict' ? 'Выделено возможное расхождение. Сравните исходные положения и примите решение.' :
    (notes[0] || assessmentReason('insufficient_diagnostics'))
  const title = human ? (item.status==='fulfilled'?'Подтверждено инженером':'Несоответствие зафиксировано инженером') : reviewLabels[presentation]
  const tone:'ok'|'warn'|'danger' = human ? (item.status==='fulfilled'?'ok':'danger') :
    outcome==='substantiated'?'ok':outcome==='contradiction'?'danger':'warn'
  return {title,reason:compact(reason),tone,evidence,conditions,gaps,conflicts,incomplete,human,outcome,
    presentation, assessmentLabel:reviewLabels[presentation], reasons: notes}
}

export function requirementPriority(item:Item) {
  return ({contradiction:0, possible_conflict:1, related:2, partial:3, probable:4, candidates:5, incomplete:6, no_evidence:7, substantiated:8})[reviewOutcome(item)]
}
