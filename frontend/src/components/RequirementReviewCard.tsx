import type {RequirementCheckItem as Item, RequirementStatus as Status, SourceExcerpt} from '../api/client'
import {AnalysisConfidence} from './AnalysisQuality'
import {requirementProblem,conditionLabel,conditionConfirmed,assessmentReason,needsEngineerDecision,orderedEvidence,selectedEvidenceIds,hasSavedQuotePair,manualCandidateSummary} from './requirementProblem'
import {reasonLabel} from './uiLabels'
import {ManualCandidates} from './ManualCandidates'
import {SourceText,SourceOpen,SourceCompare} from './SourceViewer'
import './requirement-outcomes.css'

export const reviewStatusLabels: Record<Status,string> = {
  fulfilled: 'Соответствует', missing: 'Не соответствует', needs_review: 'Требует решения',
}
const warningLabels: Record<string,string> = {
  context_scope_requires_review: 'Уточнить область действия условия',
  parent_scope_unresolved: 'Не определено родительское условие',
  section_context_unresolved: 'Не определён раздел документа',
  source_role_requires_review: 'Уточнить назначение исходного фрагмента',
  appendix_scope_requires_review: 'Уточнить применимость приложения',
  mixed_table_prose_scope_requires_review: 'Уточнить связь примечания с таблицей',
  table_structure_unverified: 'Проверить структуру таблицы',
  table_column_scope_unknown: 'Проверить принадлежность чисел столбцам',
  engineering_params_unknown: 'Числовые параметры не подтверждены правилами',
  tu_source_mapping_unverified: 'Проверить привязку к источнику ТУ',
  ocr_numeric_operator_unverified: 'Сверить числовой знак с оригиналом',
}
export const warningLabel = (value:string) => warningLabels[value] || 'Нужно уточнить исходные данные (см. технические детали)'
export const relationLabel = (relation:string) => relation === 'supports'
  ? 'Связь: поддерживает условие ТУ' : relation === 'conflicts' ? 'Возможное противоречие' : 'Частичная связь'
type Match = NonNullable<NonNullable<Item['validation_details']>['matches']>[number]
function sourceWarningLabel(value:string, matches:Match[]) {
  if(value !== 'table_structure_unverified') return warningLabel(value)
  const sides = [
    matches.some(match => match.tu_warnings?.includes(value)) ? 'ТУ' : '',
    matches.some(match => match.znp_warnings?.includes(value)) ? 'ЗнП' : '',
  ].filter(Boolean)
  return sides.length
    ? 'Проверить структуру источника или его контекста ('+sides.join(', ')+')'
    : warningLabel(value)
}

function Sources({sources, label, documentId}: {sources?:SourceExcerpt[];label:string;documentId?:string}) {
  if (!sources?.length) return null
  return <details className="workspace-evidence-details">
    <summary>{label} ({sources.length})</summary>
    {sources.map((source,index) => <div key={source.fragment_id+'-'+index} className="pilot-source">
      <small>Фрагмент {source.fragment_id.slice(0,8)}</small>
      <p><SourceText target={{documentId,fragmentId:source.fragment_id,quote:source.text}}/></p>
    </div>)}
  </details>
}

function MatchCard({match,item,tuId,znpId,selected,initialOpen=false}: {match:Match;item:Item;tuId?:string;znpId?:string;selected:boolean;initialOpen?:boolean}) {
  const resolvedConditions = (item.validation_details?.obligation_coverage || []).filter(c =>
    c.status === 'fulfilled' && c.checked !== false && c.evidence_ids?.includes(match.link_id || ''))
  const resolvedScope = resolvedConditions.some(c => c.scope_resolved_by_model === true)
  const warnings = (match.warnings || []).filter(w => !(resolvedScope && w === 'context_scope_requires_review'))
  return <details className="pilot-match" open={initialOpen}>
    <summary className="pilot-line">
      <strong>ЗнП · {match.clause_number}</strong>
      <span className={'workspace-status '+(match.relation === 'supports' ? 'fulfilled' : match.relation === 'conflicts' ? 'missing' : 'needs_review')}>{relationLabel(match.relation)}</span>
      <small className="muted">{selected ? 'Выбрано при проверке условий' : 'Дополнительная связь (не выбрана для условий)'}</small>
    </summary>
    <div className="pilot-quote-grid">
      <div><h4>Требование ТУ · цитата</h4><blockquote>{match.tu_quote?<SourceText target={{documentId:tuId,fragmentId:match.tu_fragment_id,sources:item.requirement.sources,quote:match.tu_quote}}/>:'Цитата не сохранена'}</blockquote></div>
      <div><h4>Что указано в ЗнП · цитата</h4><blockquote>{match.quote?<SourceText target={{documentId:znpId,fragmentId:match.fragment_id,quote:match.quote}}/>:'Цитата не сохранена'}</blockquote></div>
    </div>
    <SourceCompare tu={{documentId:tuId,fragmentId:match.tu_fragment_id,quote:match.tu_quote||''}}
      znp={{documentId:znpId,fragmentId:match.fragment_id,quote:match.quote}}/>
    {match.reasoning && <p><strong>Объяснение ИИ:</strong> {match.reasoning}</p>}
    {resolvedConditions.length > 0 && <p className="muted">Доказательство принято для {resolvedConditions.length} условий ТУ.</p>}
    {!!warnings.length && <p className="pilot-caution">{warnings.map(w => sourceWarningLabel(w,[match])).join(' · ')}</p>}
    {!resolvedConditions.length && !!match.param_check?.mismatches?.length && <p className="pilot-caution">{match.param_check.mismatches.join('; ')}</p>}
    <details className="workspace-evidence-details">
      <summary>Полный текст документов и подробности проверки</summary>
      <div className="pilot-quote-grid">
        <div><h4>ТУ</h4><p><SourceText target={{documentId:tuId,fragmentId:item.requirement.fragment_id,sources:item.requirement.sources,quote:item.requirement.text}}/></p></div>
        <div><h4>ЗнП</h4><p><SourceText target={{documentId:znpId,fragmentId:match.fragment_id,quote:match.atom_text||match.quote}}/></p></div>
      </div>
      <AnalysisConfidence scope="link" method="llm" score={match.model_confidence_available === false ? null : match.confidence}/>
      {match.proposed_relation && <p>Предложение модели: {relationLabel(match.proposed_relation)}.</p>}
      {resolvedScope && <p>Область действия проверена моделью при проверке конкретных условий.</p>}
      {resolvedConditions.length > 0 && !!match.param_check?.mismatches?.length && <p>Диагностика целого пункта ТУ (не результат проверки отдельного условия): {match.param_check.mismatches.join('; ')}</p>}
      {typeof match.search_score === 'number' && <p>Рейтинг поиска: {Math.round(match.search_score*100)}% (не процент соответствия).</p>}
      {match.source_phase && <p>Этап: {match.source_phase === 'targeted' ? 'Дополнительный поиск' : match.source_phase === 'matching' ? 'Основной поиск' : 'Контроль противоречий'}.</p>}
      {match.fragment_id && <small>Источник ЗнП: {match.fragment_id}</small>}
      <Sources sources={match.context_sources} label="Контекст ЗнП" documentId={znpId}/>
    </details>
  </details>
}

export function RequirementReviewCard({item,tuId,znpId,expanded,onToggle,editable,busy,decision,comment,onDecision,onComment,onSave,onNext}:{
  item:Item;tuId?:string;znpId?:string;expanded:boolean;onToggle:()=>void;editable:boolean;busy:boolean;decision:Status;comment:string;
  onDecision:(value:Status)=>void;onComment:(value:string)=>void;onSave:()=>void;onNext?:()=>void
}) {
  const tuTarget={documentId:tuId,fragmentId:item.requirement.fragment_id,sources:item.requirement.sources,quote:item.requirement.text}
  const d = item.validation_details
  const problem = requirementProblem(item)
  const conditions = d?.obligation_coverage || []
  const matches = orderedEvidence(item)
  const local = conditions.filter(conditionConfirmed).length
  const selectedIds = selectedEvidenceIds(item)
  const prioritized = matches.filter(m => m.relation === 'conflicts' || selectedIds.has(m.link_id || ''))
  const primary = prioritized.length ? prioritized : problem.evidence ? [problem.evidence] : []
  const remaining = matches.filter(m => !primary.includes(m))
  const rawTitle = item.requirement.text.replace(/\s+/g,' ').trim()
  const isTableRow = /^\d+\s*\|/.test(rawTitle)
  const title = isTableRow ? rawTitle.replace(/^\d+\s*\|\s*/,'').replace(/\s*\|\s*/g,' · ') : rawTitle
  const section = item.requirement.section_path?.split(' / ').at(-1)
  const caption = isTableRow ? 'ТУ · строка '+item.requirement.clause_number : 'ТУ · '+item.requirement.clause_number
  const pending = needsEngineerDecision(item)
  const candidateCount=manualCandidateSummary(item).shown
  const allCovered = conditions.length > 0 && local === conditions.length
  return <article className={'panel pilot-requirement '+(expanded ? 'expanded' : '')} id={'req-'+item.requirement.id}>
    <button className="pilot-requirement-toggle" type="button" onClick={onToggle} aria-expanded={expanded}>
      <div className="pilot-requirement-title">
        <strong>{caption}{section && <span className="pilot-section-label"> · {section}</span>}</strong>
        <span className="pilot-title-text">{title}</span>
        {problem.tone!=='ok'&&<span className={'outcome-inline '+problem.tone}>{problem.reason}</span>}
      </div>
      <div className="pilot-requirement-meta">
        <span className={'workspace-status '+(problem.human?item.status:'assessment-'+problem.presentation)}>{problem.title}</span>
        {hasSavedQuotePair(item)&&<small>Есть пары цитат ТУ и ЗнП</small>}
        {pending&&candidateCount>0&&<small>Кандидатов для проверки: {candidateCount}</small>}
        {conditions.length > 0 && <small className={allCovered ? 'pilot-coverage-complete' : ''}>{local}/{conditions.length} условий подтверждено автоматически</small>}
        {problem.human ? <small>Решение сохранено</small> : <small>{pending?'Ожидает решения инженера':'Автоматическая оценка'}</small>}
      </div>
      <span className="pilot-chevron" aria-hidden="true">{expanded ? '−' : '+'}</span>
    </button>
    <div className="source-card-action"><SourceOpen target={tuTarget}/>
      {problem.evidence&&<SourceCompare tu={{documentId:tuId,fragmentId:problem.evidence.tu_fragment_id,quote:problem.evidence.tu_quote||''}}
        znp={{documentId:znpId,fragmentId:problem.evidence.fragment_id,quote:problem.evidence.quote}}/>}
    </div>
    {expanded && <div className="pilot-requirement-body">
      {problem.evidence&&<section className="pilot-verdict">
        <strong>{problem.evidence.relation==='conflicts'?'Цитата возможного противоречия':selectedIds.has(problem.evidence.link_id||'')?'Цитата, выбранная для проверки условий':'Дополнительная связь (не выбрана для условий)'}</strong>
        <div className="pilot-quote-grid">
          <div><h4>ТУ</h4><blockquote>{problem.evidence.tu_quote?<SourceText target={{documentId:tuId,fragmentId:problem.evidence.tu_fragment_id,quote:problem.evidence.tu_quote}}/>:'Цитата не сохранена'}</blockquote></div>
          <div><h4>ЗнП · {problem.evidence.clause_number}</h4><blockquote><SourceText target={{documentId:znpId,fragmentId:problem.evidence.fragment_id,quote:problem.evidence.quote}}/></blockquote></div>
        </div>
      </section>}
      <div className="pilot-verdict">
        {item.is_confirmed_by_human && !pending ? <>
          <strong>Решение инженера: {reviewStatusLabels[item.status]}</strong>
          {item.human_comment && <p>{item.human_comment}</p>}
          <details className="workspace-evidence-details">
            <summary>Автоматическая проверка до решения инженера</summary>
            {item.automatic_status && <p>Результат автоматической проверки: {problem.assessmentLabel}.</p>}
            {item.reasoning && <p>{item.reasoning}</p>}
          </details>
        </> : <>
          <strong>{pending ? 'Что нужно проверить инженеру' : 'Автоматический результат'}</strong>
          {hasSavedQuotePair(item)&&<p>Пары исходных цитат найдены. Проверьте их смысл и применимость по оригиналам.</p>}

          {allCovered && pending && <p>Модель и алгоритм подтвердили отдельные условия. Итог по всему требованию ещё не установлен.</p>}
          <p>{problem.reason}</p>
          {pending && problem.reasons.filter(r=>r!==problem.reason).length>0 && <ul>{problem.reasons.filter(r=>r!==problem.reason).map(reason=><li key={reason}>{reason}</li>)}</ul>}
          {item.reasoning && <details className="workspace-evidence-details"><summary>Сохранённое пояснение автоматической проверки</summary><p>{item.reasoning}</p></details>}
          {item.is_confirmed_by_human && item.human_comment && <p>Комментарий инженера: {item.human_comment}</p>}
        </>}
        {editable && <a className="workspace-link pilot-decision-jump" href={'#decision-'+item.requirement.id} onClick={event => {event.preventDefault();document.getElementById('decision-'+item.requirement.id)?.scrollIntoView({block:'start',behavior:'smooth'})}}>Перейти к решению ↓</a>}
      </div>
      <section>
        <h4>1. Что требует ТУ</h4>
        <p className="pilot-full-text"><SourceText target={tuTarget}/></p>
        {item.requirement.section_path && <small className="muted">{item.requirement.section_path}</small>}
        <Sources sources={item.requirement.sources} label="Исходные фрагменты ТУ" documentId={tuId}/>
        <Sources sources={item.requirement.context_sources} label="Дополнительный контекст ТУ" documentId={tuId}/>
      </section>
      {conditions.length > 0 && <section>
        <h4>2. Проверка доказательств — {local} из {conditions.length} условий</h4>
        <p className="muted">Проверьте выбранные цитаты, особенно спорные условия и ограничения итоговой сверки.</p>
        {conditions.map(condition => <div className="pilot-condition" key={condition.obligation_id}>
          <div className="pilot-line"><span className={'workspace-status '+(conditionConfirmed(condition) ? 'fulfilled' : 'needs_review')}>{conditionLabel(condition)}</span>
            <small>{condition.evidence_ids?.length || 0} доказательств</small></div>
          <p><SourceText target={{...tuTarget,quote:condition.text}}/></p>
          {condition.reasoning && <details className="workspace-evidence-details" open={!conditionConfirmed(condition)}><summary>Пояснение модели к условию</summary><p>{condition.reasoning}</p></details>}
          {typeof condition.model_covered === 'boolean' && <small>Модель: {condition.model_covered && condition.model_object_consistent ? 'нашла подтверждение условия' : 'не подтвердила условие или совпадение объекта'}.</small>}
          {!!condition.blocking_reasons?.length && <ul>{Array.from(new Set(condition.blocking_reasons.map(assessmentReason))).map(reason=><li key={reason}>{reason}</li>)}</ul>}
          {!!condition.selected_blocking_warnings?.length && <p className="pilot-caution">{condition.selected_blocking_warnings.map(w => sourceWarningLabel(w, matches.filter(m => condition.evidence_ids?.includes(m.link_id || '')))).join(' · ')}</p>}
          {!!condition.obligation_param_check?.mismatches?.length && <p className="pilot-caution">{condition.obligation_param_check.mismatches.join('; ')}</p>}
          {condition.scope_resolved_by_model && <small>Модель считает применимость условия установленной по контексту.</small>}
          {condition.obligation_scope_uncertain && !condition.selected_blocking_warnings?.length && <p className="pilot-caution">Недостаточно проверенных исходных данных об области действия условия.</p>}
          {!!condition.evidence_ids?.length && <details className="workspace-evidence-details">
            <summary>Цитаты к этому условию</summary>
            {condition.evidence_ids.map(id => {
              const m = matches.find(match => match.link_id === id)
              return m ? <blockquote key={id}>ЗнП {m.clause_number}: <SourceText target={{documentId:znpId,fragmentId:m.fragment_id,quote:m.quote}}/></blockquote> : <p key={id} className="muted">Цитата не найдена в сохранённых результатах проверки.</p>
            })}
          </details>}
        </div>)}
      </section>}
      <section>
        <h4>{conditions.length ? '3' : '2'}. Что найдено в ЗнП</h4>
        {primary.length ? primary.map((match,index) => <MatchCard key={match.atom_id+'-'+index} match={match} item={item} tuId={tuId} znpId={znpId} selected={selectedIds.has(match.link_id || '')} initialOpen={index === 0}/> ) :
          item.znp_quote ? <div><small>Ранее сохранённая цитата; связь с проверенными условиями не установлена.</small><blockquote><SourceText target={{documentId:znpId,fragmentId:item.znp_fragment_id||item.matched_clause?.fragment_id,sources:item.matched_clause?.sources,quote:item.znp_quote}}/></blockquote></div> :
            <p className="muted">Проверенных доказательств: 0. {candidateCount>0 ? `Подобрано положений для ручной проверки: ${candidateCount}.` : "Это не доказательство отсутствия требования в ЗнП."}</p>}
        {remaining.length > 0 && <details className="workspace-evidence-details">
          <summary>Другие найденные доказательства ({remaining.length})</summary>
          {remaining.map((match,index) => <MatchCard key={match.atom_id+'-'+index} match={match} item={item} tuId={tuId} znpId={znpId} selected={false}/>)}
        </details>}
        {!!d?.items?.length && <details className="workspace-evidence-details">
          <summary>Подтверждения по пунктам ({d.items.length})</summary>
          {d.items.map(part => <div key={part.item_id}><p>{part.text} — {part.status==='fulfilled'?'Подтверждено автоматически':'Нужна проверка инженера'}</p>
            {part.evidence?.map((e,index) => <blockquote key={index}>ЗнП {e.clause_number}: <SourceText target={{documentId:e.document_id||znpId,fragmentId:e.fragment_id,quote:e.quote}}/></blockquote>)}</div>)}
        </details>}
      </section>
      {!!d?.review_only_matches?.length&&<section>
        <h4>Кандидаты для ручной проверки ({d.review_only_matches.length})</h4>
        <p className="muted">Цитаты существуют, но не приняты как автоматическое доказательство.</p>
        {d.review_only_matches.map(m=><div key={m.link_id} className="pilot-condition">
          <div className="pilot-quote-grid">
            <div><h4>ТУ</h4><blockquote><SourceText target={{documentId:tuId,fragmentId:m.tu_fragment_id,quote:m.tu_quote}}/></blockquote></div>
            <div><h4>ЗнП {m.clause_number}</h4><blockquote><SourceText target={{documentId:znpId,fragmentId:m.fragment_id,quote:m.quote}}/></blockquote></div>
          </div>
          {m.reasoning&&<p>Предложение модели: {m.reasoning}</p>}
          <small>{m.review_reason==='structural_metadata_not_obligation'?'Автоматическая проверка предполагает служебный контекст.':'Автоматическая проверка сочла доказательства недостаточными.'}</small>
        </div>)}
      </section>}
      <ManualCandidates item={item} tuId={tuId} znpId={znpId} initialOpen={!hasSavedQuotePair(item)}/>
      <section className="workspace-engineer pilot-decision" id={'decision-'+item.requirement.id}>
        <h4>Решение инженера</h4>
        {editable ? <>
          <p className="muted">Выберите итог после проверки источников. «Требует решения» оставляет вопрос открытым.</p>
          <div className="workspace-engineer-fields">
            <label>Результат<select value={decision} disabled={busy} onChange={e => onDecision(e.target.value as Status)}>
              {Object.entries(reviewStatusLabels).map(([key,label]) => <option key={key} value={key}>{label}</option>)}
            </select></label>
            <label>Комментарий<textarea rows={2} placeholder="Что подтверждено или что нужно уточнить" value={comment} disabled={busy} onChange={e => onComment(e.target.value)}/></label>
            <button type="button" disabled={busy} onClick={onSave}>Сохранить решение</button>
          </div>
          {item.is_confirmed_by_human && <small className="workspace-confirmed">Решение сохранено</small>}
          {onNext && <button type="button" className="secondary" disabled={busy} onClick={onNext}>Следующее требование без окончательного решения →</button>}
        </> : <p className="muted">{item.is_confirmed_by_human ? 'Решение сохранено.' : 'Решение не сохранено.'} Этот результат доступен только для чтения.</p>}
      </section>
      <details className="workspace-evidence-details">
        <summary>Техническая диагностика требования</summary>
        <AnalysisConfidence method={item.method} score={item.method === 'llm' && item.automatic_status !== 'fulfilled' ? null : item.confidence_score}/>
        {!!item.requirement.warnings?.length && <p>{item.requirement.warnings.map(warningLabel).join(' · ')}</p>}
        <p>Основной поиск: {d?.primary_candidate_evaluations ?? 'нет данных'} проверок кандидатов. Дополнительный поиск: {d?.targeted_diagnostics?.checked ? 'выполнен' : 'нет завершённой проверки'}.</p>
        {d?.targeted_diagnostics?.skip_reason && <p>Причина: {reasonLabel(d.targeted_diagnostics.skip_reason)}</p>}
        {(d?.targeted_incomplete || d?.targeted_diagnostics?.skip_reason || Boolean(d?.targeted_diagnostics?.unchecked_candidates)) && <p>Дополнительный поиск по этому требованию не завершён.</p>}
        {d?.model_error && <p>{d.model_error}</p>}
        {d?.contradiction_audit && <p>Контроль противоречий: {d.contradiction_audit.skipped_uncovered ? 'не запускался: условия ещё не подтверждены' :
          d.contradiction_audit.complete ? 'завершён' : d.contradiction_audit.uncertain_atom_ids?.length && !d.contradiction_audit.unreviewed_count ? 'выявлены возможные расхождения — требуется решение инженера' : 'часть кандидатов требует дополнительной проверки'}. Кандидатов проверено: {d.contradiction_audit.candidates_checked}; противоречий: {d.contradiction_audit.confirmed.length}; неоднозначных: {d.contradiction_audit.uncertain_atom_ids.length}; не проверено: {d.contradiction_audit.unreviewed_count ?? 'нет данных'}.</p>}
      </details>
    </div>}
  </article>
}
