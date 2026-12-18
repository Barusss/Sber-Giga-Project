import type {RequirementCheckItem as Item} from '../api/client'

type Match = NonNullable<NonNullable<Item['validation_details']>['matches']>[number]
type Condition = NonNullable<NonNullable<Item['validation_details']>['obligation_coverage']>[number]

export const conditionConfirmed = (c:Condition) => c.status==='fulfilled' && c.checked!==false
export const conditionLabel = (c:Condition) => c.checked===false ? 'Автоматическая проверка не завершена' :
  c.status==='fulfilled' ? 'Подтверждено моделью и алгоритмом' :
  c.status==='uncovered' ? 'Не найдено подтверждение' : 'Нужна проверка инженера'

export function compact(text?:string|null, max=200) {
  const clean=(text||'').replace(/\s+/g,' ').trim()
  return clean.length>max ? clean.slice(0,max-1).trimEnd()+'…' : clean
}

export function requirementProblem(item:Item) {
  const d=item.validation_details
  const conditions=d?.obligation_coverage || []
  const matches=d?.matches || []
  const gaps=conditions.filter(c=>!conditionConfirmed(c))
  const conflicts=matches.filter(m=>m.relation==='conflicts')
  const suspected=matches.filter(m=>m.relation!=='conflicts' && m.proposed_relation==='conflicts')
  const audit=d?.contradiction_audit
  const auditConflict=audit?.confirmed?.[0]
  const conflict=conflicts[0] || matches.find(m=>m.atom_id===auditConflict?.atom_id)
  const partial=matches.filter(m=>m.relation==='partial')
  const incomplete=Boolean(d?.partial_result?.matching_unreviewed || d?.matching_pending_atom_ids?.length || d?.model_error || d?.candidate_limit_reached ||
    d?.source_coverage_incomplete || d?.tu_source_coverage_incomplete || d?.condition_review_incomplete ||
    (d?.targeted_diagnostics && (d.targeted_diagnostics.unchecked_candidates??0)>0) ||
    audit?.complete===false)
  const human=item.is_confirmed_by_human && item.status!=='needs_review'
  let title:string
  let reason:string
  let evidence:Match|undefined
  let tone:'ok'|'warn'|'danger' = 'warn'
  if(human){
    title=item.status==='fulfilled'?'Подтверждено инженером':'Несоответствие зафиксировано инженером'
    reason=item.human_comment || 'Окончательное решение сохранено.'
    tone=item.status==='fulfilled'?'ok':'danger'
  }else if(item.status==='fulfilled'){
    title=item.method==='deterministic'?'Подтверждено алгоритмом':item.method==='llm'?'Подтверждено моделью и алгоритмом':'Подтверждено автоматически'
    reason=conditions.length ? 'Модель и алгоритм подтвердили все '+conditions.length+' обязательных условий ТУ.' : 'Сохранён положительный результат проверки.'
    tone='ok'
  }else if(conflicts.length || auditConflict){
    title='Возможное противоречие'
    evidence=conflict
    reason=conflict?.param_check?.mismatches?.join('; ') || conflict?.reasoning || auditConflict?.reasoning ||
      'Обнаружено различие в требованиях; проверьте цитаты.'
    tone='danger'
  }else if(suspected.length){
    title='Возможное расхождение'
    evidence=suspected[0]
    reason=evidence.param_check?.mismatches?.join('; ') || evidence.reasoning ||
      'Модель предложила противоречие, но автоматическая проверка его не подтвердила.'
  }else if(item.status==='missing'){
    title='Автоматически выявлено несоответствие'
    reason=item.reasoning || 'В сохранённой проверке зафиксировано несоответствие.'
    tone='danger'
  }else if(d?.review_only_matches?.length){
    title='Нужна проверка цитат инженером'
    reason='Модель нашла исходные цитаты, но автоматические правила не подтвердили их смысловую связь.'
  }else if(d?.condition_review_incomplete){
    title='Не завершена проверка составного положения ЗнП'
    reason='Модель проверила не все части связанного положения. Найденные цитаты сохранены; остальные условия требуют проверки инженера.'
  }else if(gaps.length){
    const checkedGap=gaps.find(c=>c.checked!==false && c.status==='uncovered')
    title=checkedGap ? 'Не найдено подтверждение условия ТУ' : 'Нужна проверка условий инженером'
    const first=checkedGap || gaps[0]
    reason=first.obligation_param_check?.mismatches?.join('; ') ||
      (first.text ? (checkedGap?'Не подтверждено: ':'Нужно проверить: ')+first.text : first.reasoning) ||
      'Не хватает подтверждения отдельного условия.'
    evidence=matches.find(m=>first.evidence_ids?.includes(m.link_id||''))
    // Do not display an unrelated partial match as evidence for this gap.
  }else if(incomplete){
    title='Проверка не завершена'
    reason=(d?.partial_result?.matching_unreviewed || d?.matching_pending_atom_ids?.length) ? 'Не завершена проверка связанных положений ЗнП. Найденные доказательства сохранены; итог требует решения инженера.' : d?.source_coverage_incomplete||d?.tu_source_coverage_incomplete ? 'Не подтверждены связанные исходные фрагменты или происхождение доказательств.' :
      audit?.complete===false ? 'Не завершён контроль возможных противоречий.' :
      d?.model_error ? 'ИИ-проверка прервана; итог требует уточнения.' :
      'Поиск или дополнительная проверка ограничены.'
  }else if(partial.length){
    title='Подтверждена только часть требования'
    evidence=partial[0]
    reason=evidence.reasoning || 'Найдены доказательства только части требования.'
  }else if(!matches.length && !item.znp_quote && d){
    title='Доказательств не найдено'
    reason='В проверенном материале нет достаточного подтверждения. Это не доказывает отсутствие требования.'
  }else{
    title='Требуется решение инженера'
    reason=item.reasoning || 'Сопоставьте исходные условия и примите решение.'
  }
  return {title,reason:compact(reason),tone,evidence,conditions,gaps,conflicts,incomplete,human}
}

export function requirementPriority(item:Item) {
  const problem=requirementProblem(item)
  return problem.tone==='danger'?0:problem.tone==='warn'?1:2
}
