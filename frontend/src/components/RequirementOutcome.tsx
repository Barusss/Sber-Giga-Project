import type {RequirementCheckItem as Item} from '../api/client'
import {compact,conditionConfirmed,conditionLabel,requirementProblem,assessmentReason,orderedEvidence,selectedEvidenceIds,hasSavedQuotePair,manualCandidateSummary} from './requirementProblem'
import {warningLabel} from './RequirementReviewCard'
import {ManualCandidates} from './ManualCandidates'
import {SourceText,SourceCompare} from './SourceViewer'
import type {SourceTarget} from './sourceLocation'
import './requirement-outcomes.css'

type Match = NonNullable<NonNullable<Item['validation_details']>['matches']>[number]
export const relationMeaning = (relation:string) => relation==='supports'?'Подтверждает часть или всё требование':
  relation==='conflicts'?'Возможное противоречие':'Частичное подтверждение'

function Citation({title,text,location,target}:{title:string;text?:string|null;location?:string;target?:SourceTarget}) {
  return <div className="outcome-citation">
    <strong>{title}</strong>{location&&<small>{location}</small>}
    <blockquote>{target&&text?<SourceText target={target}>{text}</SourceText>:text || 'Цитата не сохранена'}</blockquote>
  </div>
}
function Evidence({match,item,znpPhysical,tuId,znpId}:{match:Match;item:Item;znpPhysical:boolean;tuId?:string;znpId?:string}) {
  return <div className="outcome-evidence">
    <div className="outcome-evidence-heading"><strong>{relationMeaning(match.relation)}</strong>
      {match.proposed_relation==='conflicts'&&match.relation!=='conflicts'&&<small>Модель предположила противоречие; проверка не подтвердила его однозначно.</small>}</div>
    <div className="outcome-pair">
      <Citation title={'ТУ '+item.requirement.clause_number} text={match.tu_quote} target={{documentId:tuId,fragmentId:match.tu_fragment_id,sources:item.requirement.sources,quote:match.tu_quote||''}}/>
      <Citation title={'ЗнП '+match.clause_number} text={match.quote} target={{documentId:znpId,fragmentId:match.fragment_id,quote:match.quote}} location={znpPhysical&&match.page!=null?'Стр. '+match.page:undefined}/>
    </div>
    <SourceCompare tu={{documentId:tuId,fragmentId:match.tu_fragment_id,quote:match.tu_quote||''}}
      znp={{documentId:znpId,fragmentId:match.fragment_id,quote:match.quote}}/>
    {match.param_check?.mismatches?.length ? <p className="outcome-note">{match.param_check.mismatches.join('; ')}</p>:null}
    {match.reasoning&&<p className="outcome-note">{match.reasoning}</p>}
    <details className="outcome-more"><summary>Полный фрагмент ЗнП и данные проверки</summary>
      <p><SourceText target={{documentId:znpId,fragmentId:match.fragment_id,quote:match.atom_text||match.quote}}/></p>
      {match.scope_consistent===false&&<p>Объект или область действия не совпадают однозначно.</p>}
      {match.warnings?.length? <p className="muted">{match.warnings.map(warningLabel).join(' · ')}</p>:null}
      {match.fragment_id&&<small>Фрагмент: {match.fragment_id}</small>}
    </details>
  </div>
}
export function RequirementOutcome({item,tuPhysical,znpPhysical,tuId,znpId}:{item:Item & {historical_reasoning?:string|null};tuPhysical:boolean;znpPhysical:boolean;tuId?:string;znpId?:string}) {
  const tuTarget={documentId:tuId,fragmentId:item.requirement.fragment_id,sources:item.requirement.sources,quote:item.requirement.text}
  const d=item.validation_details
  const p=requirementProblem(item)
  const matches=orderedEvidence(item)
  const confirmed=p.conditions.filter(conditionConfirmed).length
  const primary=p.evidence
  const selectedIds=selectedEvidenceIds(item)
  const remaining=matches.filter(m=>m!==primary)
  const audit=d?.contradiction_audit
  const candidateCount=manualCandidateSummary(item).shown
  return <article className={'outcome-card '+p.tone}>
    <div className="outcome-head">
      <span className="outcome-number">ТУ {item.requirement.clause_number}</span>
      <span className={'outcome-status '+p.tone}>{p.title}</span>
      {hasSavedQuotePair(item)&&<small>Есть пары цитат ТУ и ЗнП</small>}
      {candidateCount>0&&<small>Кандидатов для проверки: {candidateCount}</small>}
      {p.conditions.length>0&&<small>{confirmed}/{p.conditions.length} условий подтверждено автоматически</small>}
    </div>
    <p className="outcome-requirement"><SourceText target={tuTarget}>{compact(item.requirement.text,180)}</SourceText></p>
    {p.human&&<p>Предварительная оценка ИИ: {p.assessmentLabel}</p>}
    <p className="outcome-reason"><b>{p.tone==='ok'?'Итог:':'Что проверить:'}</b> {p.reason}</p>
    {!p.human&&p.tone!=='ok'&&p.reasons.filter(r=>r!==p.reason).length>0&&<ul>{p.reasons.filter(r=>r!==p.reason).map(r=><li key={r}>{r}</li>)}</ul>}
    {primary&&<p className="muted">{primary.relation==='conflicts'?'Цитата возможного противоречия':selectedIds.has(primary.link_id||'')?'Цитата, выбранная для проверки условий':'Дополнительная связь (не выбрана для условий)'}</p>}
    {primary&&<div className="outcome-pair outcome-preview">
      <Citation title="Требуется по ТУ" text={compact(primary.tu_quote,220)||'Цитата не сохранена'} target={{documentId:tuId,fragmentId:primary.tu_fragment_id,sources:item.requirement.sources,quote:primary.tu_quote||''}}/>
      <Citation title={'Найдено в ЗнП '+primary.clause_number} text={compact(primary.quote,220)||'Цитата не сохранена'} target={{documentId:znpId,fragmentId:primary.fragment_id,quote:primary.quote}}/>
    </div>}
    {primary&&<SourceCompare tu={{documentId:tuId,fragmentId:primary.tu_fragment_id,quote:primary.tu_quote||''}}
      znp={{documentId:znpId,fragmentId:primary.fragment_id,quote:primary.quote}}/>}
    {p.presentation==='candidates'&&<ManualCandidates item={item} tuId={tuId} znpId={znpId} initialOpen/>}
    <details className="pilot-report-entry outcome-more">
      <summary>Условия, исходные цитаты и решение {p.gaps.length>0?' · не подтверждено '+p.gaps.length:''}</summary>
      <h4>Полное требование ТУ</h4><p><SourceText target={tuTarget}/></p>
      {tuPhysical&&item.requirement.page!=null&&<small>Стр. {item.requirement.page}</small>}
      {p.conditions.length>0&&<><h4>Проверка обязательных условий</h4>
        {[...p.gaps,...p.conditions.filter(conditionConfirmed)].map(c=><div className="outcome-condition" key={c.obligation_id}>
          <div className="horizontal"><span className={'outcome-status '+(conditionConfirmed(c)?'ok':'warn')}>{conditionLabel(c)}</span></div>
          <p><SourceText target={{...tuTarget,quote:c.text}}/></p>{c.reasoning&&<small>{c.reasoning}</small>}{!!c.blocking_reasons?.length&&<ul>{Array.from(new Set(c.blocking_reasons.map(assessmentReason))).map(r=><li key={r}>{r}</li>)}</ul>}
          {c.obligation_param_check?.mismatches?.length?<p className="outcome-note">{c.obligation_param_check.mismatches.join('; ')}</p>:null}
          {(c.evidence_ids||[]).map(id=>{
            const m=matches.find(x=>x.link_id===id)
            return m?<blockquote key={id}>ЗнП {m.clause_number}: <SourceText target={{documentId:znpId,fragmentId:m.fragment_id,quote:m.quote}}/></blockquote>:null
          })}
        </div>)}</>}
      {!!d?.review_only_matches?.length&&<section>
        <h4>Кандидаты для ручной проверки ({d.review_only_matches.length})</h4>
        <p>Цитаты существуют в исходных документах, но не приняты как доказательства соответствия.</p>
        {d.review_only_matches.map(m=><div key={m.link_id} className="outcome-condition">
          <div className="outcome-pair">
            <Citation title="ТУ" text={m.tu_quote} target={{documentId:tuId,fragmentId:m.tu_fragment_id,quote:m.tu_quote}}/>
            <Citation title={'ЗнП '+m.clause_number} text={m.quote} target={{documentId:znpId,fragmentId:m.fragment_id,quote:m.quote}}/>
          </div>
          {m.reasoning&&<p>Предложение модели: {m.reasoning}</p>}
          <small>{m.review_reason==='structural_metadata_not_obligation'?'Автоматическая проверка предполагает служебный контекст.':'Автоматическая проверка сочла доказательства недостаточными.'}</small>
        </div>)}
      </section>}
      {primary&&<Evidence match={primary} item={item} znpPhysical={znpPhysical} tuId={tuId} znpId={znpId}/>}
      {remaining.length>0&&<details className="outcome-more"><summary>Другие найденные доказательства ({remaining.length})</summary>
        {remaining.map((m,i)=><Evidence key={m.link_id||m.atom_id+'-'+i} match={m} item={item} znpPhysical={znpPhysical} tuId={tuId} znpId={znpId}/>)}
      </details>}
      {!matches.length&&item.znp_quote&&<Citation title={'Ранее сохранённая цитата ЗнП '+(item.matched_clause?.clause_number||'')} text={item.znp_quote} target={{documentId:znpId,fragmentId:item.znp_fragment_id||item.matched_clause?.fragment_id,sources:item.matched_clause?.sources,quote:item.znp_quote}}
        location={znpPhysical&&item.znp_page!=null?'Стр. '+item.znp_page:undefined}/>}
      {d?.items?.map(part=><div key={part.item_id} className="outcome-condition">
        <b>{part.text}</b> — {part.status==='fulfilled'?'Подтверждено автоматически':'Нужна проверка инженера'}
        {part.evidence.map((e,i)=><blockquote key={i}>ЗнП {e.clause_number}: <SourceText target={{documentId:e.document_id||znpId,fragmentId:e.fragment_id,quote:e.quote}}/>{znpPhysical&&e.page!=null?' · стр. '+e.page:''}</blockquote>)}
      </div>)}
      {audit?.confirmed?.length&&!p.conflicts.length?<><h4>Возможные противоречия по результатам аудита</h4>
        {audit.confirmed.map((a,i)=><div key={a.atom_id+'-'+i}><blockquote>ЗнП {a.clause_number}: <SourceText target={{documentId:znpId,fragmentId:a.fragment_id,quote:a.quote}}/></blockquote><p>{a.reasoning}</p></div>)}</>:null}
      {!matches.length&&!d?.review_only_matches?.length&&!item.znp_quote&&!d?.items?.some(part=>part.evidence.length)&&<p className="muted">Сохранённых подтверждающих цитат нет. Это не доказывает отсутствие требования в документе.</p>}
      {p.presentation!=='candidates'&&<ManualCandidates item={item} tuId={tuId} znpId={znpId}/>}
      <details className="outcome-more"><summary>Сохранённое пояснение автоматической проверки</summary><p>{item.reasoning||'Подробное объяснение не сохранено.'}</p></details>
      {p.incomplete&&<p>Проверьте оставшиеся условия по оригиналам документов. Автоматическое подтверждение этих условий не получено.</p>}
      {item.historical_reasoning&&<details className="outcome-more"><summary>Исходное пояснение прежней проверки</summary><p>{item.historical_reasoning}</p></details>}
      <h4>Решение инженера</h4>
      <p>{item.is_confirmed_by_human?item.status==='fulfilled'?'Подтверждено':item.status==='missing'?'Зафиксировано несоответствие':'Оставлено на уточнение':'Ожидается'}{item.human_comment&&' · '+item.human_comment}</p>
      {d?.model_reasoning&&<details className="outcome-more"><summary>Предварительное пояснение модели</summary><p>{d.model_reasoning}</p></details>}
    </details>
  </article>
}
