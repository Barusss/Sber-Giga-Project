import {useEffect,useState} from 'react'
import {useSearchParams} from 'react-router-dom'
import {Document,Finding,Project,request,json} from '../api/client'
import type {RequirementCheckItem,RequirementStats} from '../api/client'
import {RequirementOutcome} from '../components/RequirementOutcome'
import {SourceText} from '../components/SourceViewer'
import {requirementProblem, requirementPriority, reviewOutcomes, reviewOutcome, reviewLabels, humanDecided, needsEngineerDecision, hasSavedQuotePair, reviewSummary} from '../components/requirementProblem'
import type {ReviewOutcome} from '../components/requirementProblem'

type Quote={fragment_id:string;page:number|null;pagination_kind?:string;quote:string;context:string|null}
type Review={id:string;review_status:'pending'|'accepted'|'rejected';severity:string;explanation:string;suggested_action:string|null}
type Standard={
 document_id:string;document_name:string;code:string;reference_kind:string
 status:string;registry_status:string|null;title:string|null
 replacement:string|null;source_url:string|null;checked_at:string|null
 attempted_at:string|null;reason:string|null;source:string|null
 section:'requires_attention'|'informative'|'unverified'|'active'
 evidence:Quote[];finding:Review|null
}
type NormativeReport={
 project_id:string;project_name:string;project_state:string
 selected_document_id:string|null
 generated_at:string;total:number;requires_attention:number;informative:number
 unverified:number;active:number;items:Standard[]
}
type Pair={tu_document_id:string;znp_document_id:string;tu_filename:string;znp_filename:string;completed_at:string}
type RequirementResult=RequirementCheckItem & {historical_reasoning?:string|null}
type RequirementsReport={partial_result?:{matching_unreviewed:number;coverage_unreviewed:number}|null;available_pairs:Pair[];pair:Pair|null;complete:boolean;stats:RequirementStats|null;confirmed:number;items:RequirementResult[]}
type ExpertReport={requirements:RequirementsReport;normatives:NormativeReport}

const date=(value:string|null)=>value?new Date(value).toLocaleString('ru-RU',{dateStyle:'short',timeStyle:'short'}):'—'
const reviewLabel=(value:string)=>{
 if(value==='accepted')return 'Подтверждено экспертом'
 if(value==='rejected')return 'Отклонено экспертом'
 return 'Ожидает решения эксперта'
}
const sourceLabel=(item:Standard)=>{
 if(item.reason==='refresh_failed_local_fallback')return 'Сохранённые данные (Росстандарт недоступен)'
 if(item.source==='rosstandart')return 'Росстандарт'
 if(item.source==='local')return 'Сохранённые данные (без нового запроса в Росстандарт)'
 return 'Не подтверждено'
}
const unknownLabel=(reason:string|null)=>{
 if(reason==='unsupported_or_incomplete_designation')return 'Обозначение неполное или не поддерживается реестром ГОСТ и СП'
 if(reason==='official_verification_unavailable')return 'Не удалось подтвердить сведения на официальном сайте'
 if(reason==='exact_official_card_not_found')return 'Точная карточка стандарта не найдена'
 if(reason==='not_yet_verified')return 'После обновления требуется повторная проверка актуальности'
 return 'Статус требует дополнительной проверки'
}
const groups=[
 {key:'requires_attention',title:'Требуют внимания',subtitle:'Недействующие стандарты в нормативных ссылках. Необходима экспертная оценка применимости замены.'},
 {key:'informative',title:'Справочные упоминания',subtitle:'Недействующие стандарты в предисловии или библиографии. Не всегда требуют изменения документа.'},
 {key:'unverified',title:'Не удалось проверить',subtitle:'По этим обозначениям официальный статус не подтверждён. Система не делает вывод об их действии.'},
 {key:'active',title:'Действующие стандарты',subtitle:'Статус подтверждён на дату последней успешной проверки.'},
] as const

function QuoteExcerpt({source,quote}:{source:string;quote:string}){
 const index=source.indexOf(quote)
 if(index<0)return <>{source}</>
 return <>{source.slice(0,index)}<mark className="report-quote-mark">{quote}</mark>{source.slice(index+quote.length)}</>
}
function EvidenceQuote({item,documentId}:{item:Quote;documentId:string}){
 return <blockquote className="report-source-quote">
  <SourceText target={{documentId,fragmentId:item.fragment_id,quote:item.quote}}><QuoteExcerpt source={item.context||item.quote} quote={item.quote}/></SourceText>
  <small>{item.page != null ? `Исходный PDF, стр. ${item.page}` : 'Физическая страница не определена'}{item.context?' · Контекст упоминания':' · Короткая цитата'}</small>
 </blockquote>
}
function guidanceFor(item:Standard):string{
 if(item.replacement)return `Проверьте применимость ${item.replacement} вместо ${item.code} и необходимость изменения ссылки. Решение принимает эксперт.`
 return `Для ${item.code} в карточке Росстандарта замена не указана. Определите действующий нормативный документ для соответствующих требований и оцените необходимость изменения ссылки.`
}

export function ReportsPage({projectId}: {projectId?: string} = {}){
 const [searchParams,setSearchParams]=useSearchParams()
 const [projects,setProjects]=useState<Project[]>([])
 const [project,setProject]=useState(projectId||searchParams.get('project_id')||'')
 const [documentSelection,setDocumentSelection]=useState(searchParams.get('document_id')||(projectId?'all':'latest'))
 const [documents,setDocuments]=useState<Document[]>([])
 const [activeDocumentId,setActiveDocumentId]=useState<string|null>(null)
 const [loading,setLoading]=useState(false)
 const [refreshKey,setRefreshKey]=useState(0)
 const [findings,setFindings]=useState<Finding[]>([])
 const [report,setReport]=useState<NormativeReport|null>(null)
 const [requirements,setRequirements]=useState<RequirementsReport|null>(null)
 const [pairSelection,setPairSelection]=useState('')
 const [error,setError]=useState('')
 const [busy,setBusy]=useState(false)
 const [state,setState]=useState('draft')
 const [requirementFilter,setRequirementFilter]=useState<'all'|'problem'|'with_quotes'|ReviewOutcome>('problem')
 const [requirementSearch,setRequirementSearch]=useState('')
 const [expandedQuotes,setExpandedQuotes]=useState<Record<string,boolean>>({})

 useEffect(()=>{
  if(!projectId)request<Project[]>('/projects').then(setProjects).catch(e=>setError(String(e)))
 },[projectId])

 useEffect(()=>{
  if(projectId && projectId!==project){setProject(projectId);setPairSelection('');setDocumentSelection('all')}
 },[projectId])

 function changeProject(id:string){
  setProject(id)
  setPairSelection('')
  setDocumentSelection('latest')
  setSearchParams(id?{project_id:id,document_id:'latest'}:{})
 }
 function changeDocument(value:string){
  setDocumentSelection(value)
  if(project)setSearchParams({project_id:project,document_id:value})
 }
 function reload(){setRefreshKey(value=>value+1)}
 // The report remains complete on paper even when entries are folded on screen.
 useEffect(()=>{
  let folded: HTMLDetailsElement[] = []
  const before=()=>{
   folded=Array.from(document.querySelectorAll<HTMLDetailsElement>('.pilot-report-entry:not([open]), .outcome-more:not([open])'))
   folded.forEach(entry=>{entry.open=true})
  }
  const after=()=>{folded.forEach(entry=>{entry.open=false});folded=[]}
  window.addEventListener('beforeprint',before)
  window.addEventListener('afterprint',after)
  return ()=>{window.removeEventListener('beforeprint',before);window.removeEventListener('afterprint',after)}
 },[])

 useEffect(()=>{
  if(!project){
   setReport(null);setRequirements(null);setFindings([]);setDocuments([]);setActiveDocumentId(null)
   return
  }
  let cancelled=false
  async function load(){
   setLoading(true);setError('');setReport(null);setRequirements(null)
   try{
    const path=`/projects/${encodeURIComponent(project)}`
    const [nextFindings,nextProject,nextDocuments]=await Promise.all([
     request<Finding[]>(`${path}/findings`),
     request<Project>(path),
     request<Document[]>(`${path}/documents`),
    ])
    const sorted=[...nextDocuments].sort((a,b)=>
     new Date(b.created_at).getTime()-new Date(a.created_at).getTime()||
     b.id.localeCompare(a.id)
    )
    let selectedId:string|null=null
    if(documentSelection==='latest')selectedId=sorted[0]?.id||null
    else if(documentSelection!=='all'){
     if(!sorted.some(item=>item.id===documentSelection))throw new Error('Документ не принадлежит выбранному проекту')
     selectedId=documentSelection
    }
    const params=new URLSearchParams()
    if(selectedId)params.set('document_id',selectedId)
    if(pairSelection){const [tu,znp]=pairSelection.split('|');params.set('tu_document_id',tu);params.set('znp_document_id',znp)}
    const nextReport=await request<ExpertReport>(`${path}/expert-report?${params.toString()}`)
    if(cancelled)return
    setDocuments(sorted);setFindings(nextFindings);setState(nextProject.state)
    setActiveDocumentId(selectedId);setReport(nextReport.normatives);setRequirements(nextReport.requirements)
   }catch(e){
    if(!cancelled){setError(String(e));setReport(null);setActiveDocumentId(null)}
   }finally{if(!cancelled)setLoading(false)}
  }
  load()
  return ()=>{cancelled=true}
 },[project,documentSelection,pairSelection,refreshKey])

 async function review(item:Review,value:'accepted'|'rejected'){
  if(!project||busy)return
  setBusy(true)
  try{
   await request(`/findings/${item.id}/review`,json('PATCH',{review_status:value}))
   reload()
  }catch(e){setError(String(e))}
  finally{setBusy(false)}
 }
 async function approve(){
  if(!project||busy)return
  setBusy(true)
  try{
   await request(`/projects/${project}/approve`,{method:'POST'})
   reload()
  }catch(e){setError(String(e))}
  finally{setBusy(false)}
 }
 function saveJson(payload:unknown,filename:string){
  const url=URL.createObjectURL(new Blob([JSON.stringify(payload,null,2)],{type:'application/json'}))
  const a=document.createElement('a')
  a.href=url;a.download=filename;a.click();URL.revokeObjectURL(url)
 }
 function downloadExpert(){
  if(!report||loading)return
  const exportFindings=otherFindings.map(f=>({...f,evidence:f.evidence.map(e=>
   documents.find(d=>d.id===e.document_id)?.pagination_kind==='physical' ? e :
    {...e,logical_page:e.page??null,page:null})}))
  saveJson({requirements,normatives:report,other_findings:exportFindings},`expert-report-${project}-${report.selected_document_id||'all'}.json`)
 }
 async function downloadTechnical(){
  if(!project)return
  try{
   const data=await request(`/projects/${encodeURIComponent(project)}/report`)
   saveJson(data,`technical-findings-${project}-all.json`)
  }catch(e){setError(String(e))}
 }
 const selectionLabel=activeDocumentId?
  `${documents.find(d=>d.id===activeDocumentId)?.filename||'Документ'} · ${activeDocumentId.slice(0,8)}…`:
  'Весь проект'
 
 const requirementIds=new Set(requirements?.items.map(item=>item.requirement.id)??[])
 const otherFindings=findings.filter(f=>
  !(f.module==='requirements'&&requirements?.pair&&f.evidence.some(e=>
   e.requirement_id&&requirementIds.has(e.requirement_id)&&e.znp_document_id===requirements?.pair?.znp_document_id))&&
  !(f.module==='normatives'&&f.type==='obsolete_normative')&&
  (!activeDocumentId||f.evidence.some(e=>e.document_id===activeDocumentId))
 )
 const pending=findings.some(f=>f.review_status==='pending')
 const requirementItems=[...(requirements?.items||[])].sort((a,b)=>requirementPriority(a)-requirementPriority(b))
 const requirementSummary=reviewSummary(requirementItems)
 const visibleRequirements=requirementItems.filter(item=>{
  if(requirementFilter==='problem'&&!needsEngineerDecision(item))return false
  if(requirementFilter==='with_quotes'&&!hasSavedQuotePair(item))return false
  if(requirementFilter!=='all'&&requirementFilter!=='problem'&&requirementFilter!=='with_quotes'&&reviewOutcome(item)!==requirementFilter)return false
  const p=requirementProblem(item)
  return [item.requirement.clause_number,item.requirement.text,p.title,p.reason].some(value=>
   value.toLocaleLowerCase('ru').includes(requirementSearch.trim().toLocaleLowerCase('ru')))
 })
 const tuPhysical=documents.find(d=>d.id===requirements?.pair?.tu_document_id)?.pagination_kind==='physical'
 const znpPhysical=documents.find(d=>d.id===requirements?.pair?.znp_document_id)?.pagination_kind==='physical'

 return <div className="expert-report">
  <header className="report-header">
   <h1>Экспертный отчёт</h1>
   <p className="muted">Итог по документам, решения инженера и нормативные замечания. Для изменения решения вернитесь к сверке соответствующей пары.</p>
  </header>
  <section className="panel stack no-print">
   {!projectId&&<label>Проект
    <select value={project} onChange={e=>changeProject(e.target.value)}>
     <option value="">Выберите проект</option>
     {projects.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}
    </select>
   </label>}
   {project&&<>
    <label>Документы для проверки нормативов
     <select value={documentSelection} onChange={e=>changeDocument(e.target.value)} disabled={loading}>
      <option value="latest">Последняя загрузка</option>
      <option value="all">Весь проект ({documents.length} документов)</option>
      {documents.map(d=><option key={d.id} value={d.id}>
       {d.filename} · {date(d.created_at)}
      </option>)}
     </select>
    </label>
    <p className="muted">Выбранный документ определяет область проверки нормативов и прочих замечаний. Результат ТУ/ЗнП относится к выбранной паре документов.</p>
    <div className="horizontal">
     <span>Статус проекта: <b>{state==='approved'?'Утверждён':'В работе'}</b></span>
     <button className="secondary" onClick={reload} disabled={loading}>Обновить отчёт</button>
     <details className="pilot-report-exports"><summary>Выгрузка JSON</summary>
       <button className="secondary" onClick={downloadExpert} disabled={!report||loading}>Экспертный JSON (выбор)</button>
       <button className="secondary" onClick={downloadTechnical} disabled={loading}>Технический JSON (весь проект)</button>
     </details>
     <button className="secondary" onClick={()=>window.print()} disabled={!report||loading}>Печать / Сохранить PDF</button>
     <button onClick={approve} disabled={busy||loading||state==='approved'||pending||!report}>Утвердить проект</button>
    </div>
    {pending&&<p className="muted">Утверждение возможно только после рассмотрения всех замечаний проекта, даже если в отчёте выбран один документ.</p>}
   </>}
  </section>
  {error&&<p className="error no-print">{error}</p>}
  {loading&&<p className="muted no-print">Загружаем отчёт…</p>}
  {report&&<>
   {requirements&&<section className="panel report-section">
    <h2>Сопоставление ТУ и ЗнП</h2>
    {requirements.available_pairs.length>1&&<label className="no-print">Пара документов
     <select value={pairSelection} onChange={e=>setPairSelection(e.target.value)}>
      <option value="">Выберите пару</option>
      {requirements.available_pairs.map(pair=><option key={pair.tu_document_id+'|'+pair.znp_document_id} value={pair.tu_document_id+'|'+pair.znp_document_id}>
       {pair.tu_filename} / {pair.znp_filename}
      </option>)}
     </select>
    </label>}
    {!requirements.pair&&<p>{requirements.available_pairs.length?'Выберите пару документов.':'Сохранённых проверок ТУ и ЗнП нет.'}</p>}
    {requirements.pair&&requirements.stats&&<>
     <p><b>ТУ:</b> {requirements.pair.tu_filename} · <b>ЗнП:</b> {requirements.pair.znp_filename}</p>
     <p>Результат сохранён: {date(requirements.pair.completed_at)}. {requirements.complete?'Результат сверки сохранён.':'Сохранённый результат неполный — требуется проверка.'}</p>
     {requirements.partial_result&&<p className="pilot-caution"><b>Автоматическая проверка завершена не полностью.</b> Не проверено положений ЗнП: {requirements.partial_result.matching_unreviewed}; условий ТУ: {requirements.partial_result.coverage_unreviewed}. Найденные доказательства сохранены. Нужна проверка инженера.</p>}
     <div className="pilot-layer-metrics pilot-report-metrics">
      <div><strong>{requirementSummary.withQuotes}/{requirementSummary.total}</strong><span>Есть пары цитат ТУ и ЗнП</span><small>Выбраны для проверки условий по {requirementSummary.withSelected} требованиям. Наличие цитат само по себе не подтверждает соответствие.</small></div>
      <div><strong>{requirementSummary.substantiated}/{requirementSummary.total}</strong><span>Соответствие обосновано автоматически</span></div>
      <div><strong>{requirementSummary.decided}/{requirementSummary.total}</strong><span>Окончательные решения инженера</span><small>Подтверждено: {requirements.items.filter(i=>humanDecided(i)&&i.status==='fulfilled').length} · Несоответствие: {requirements.items.filter(i=>humanDecided(i)&&i.status==='missing').length}</small></div>
     </div>
     <p className="muted">Результаты для рассмотрения: {reviewOutcomes.map(value=>reviewLabels[value]+' — '+requirements.items.filter(i=>reviewOutcome(i)===value).length).join(' · ')}</p>
     <p className="no-print"><a href={projectId ? `/projects/${projectId}/comparisons` : '/requirements'}>Перейти к решениям инженера</a></p>
     <div className="outcome-filter no-print" aria-label="Фильтр требований">
      <select aria-label="Категория оценки" value={requirementFilter} onChange={e=>setRequirementFilter(e.target.value as typeof requirementFilter)}>
        <option value="problem">Требуют проверки ({requirements.items.filter(needsEngineerDecision).length})</option>
        <option value="all">Все ({requirements.stats.total})</option>
        <option value="with_quotes">Есть пары цитат ({requirementSummary.withQuotes})</option>
        {reviewOutcomes.map(value=><option key={value} value={value}>{reviewLabels[value]}</option>)}
      </select>
      <input type="search" value={requirementSearch} onChange={e=>setRequirementSearch(e.target.value)} placeholder="Номер или текст требования" aria-label="Поиск требований"/>
     </div>
     <p className="muted no-print">Показано {visibleRequirements.length} из {requirementItems.length}. Сначала возможные противоречия и несоответствия, затем непроверенные условия.</p>
     {visibleRequirements.length===0&&<p className="muted no-print">По выбранному фильтру требований нет.</p>}
     {requirementItems.map(item=><div key={item.id} className={visibleRequirements.includes(item)?undefined:'outcome-print-only'}><RequirementOutcome item={item} tuPhysical={tuPhysical} znpPhysical={znpPhysical} tuId={requirements.pair?.tu_document_id} znpId={requirements.pair?.znp_document_id}/></div>)}
    </>}
   </section>}
   <section className="report-cover panel">
    <p className="report-overline">Результаты проверки нормативных ссылок</p>
    <h2>{report.project_name}</h2>
    <p><b>Область отчёта:</b> {selectionLabel}</p>
    <p className="muted">Сводка сформирована {date(report.generated_at)}. Даты конкретных проверок указаны у стандартов.</p>
    <div className="report-metrics">
     <div><strong>{report.total}</strong><span>Обозначений в выбранных документах</span></div>
     <div><strong>{report.requires_attention}</strong><span>Требуют внимания</span></div>
     <div><strong>{report.informative}</strong><span>Справочные замечания</span></div>
     <div><strong>{report.unverified}</strong><span>Не подтверждены</span></div>
     <div><strong>{report.active}</strong><span>Действуют</span></div>
    </div>
   </section>
   {report.items.length===0&&<section className="panel">
    <p>{documents.length>0 && (activeDocumentId ? documents.filter(d=>d.id===activeDocumentId) : documents).every(d=>d.normative_extraction_completed)
     ? 'Извлечение нормативных ссылок завершено; ссылки не найдены.'
     : 'Для части выбранных документов извлечение нормативных ссылок не завершено.'}</p>
   </section>}
   <nav className="report-jump-nav no-print" aria-label="Разделы отчёта">
    {groups.map(group=><a key={group.key} href={`#report-group-${group.key}`}>
     {group.title}<span>{report.items.filter(item=>item.section===group.key).length}</span>
    </a>)}
   </nav>
   {report.items.some(item=>item.reason==='not_yet_verified')&&<p className="report-warning">
    Для части документов нет сохранённой проверки. Выберите нужный документ в разделе «Нормативные ссылки» и выполните проверку по реестру ГОСТ и СП.
   </p>}
   {groups.map(group=>{
    const items=report.items.filter(item=>item.section===group.key)
    return <section key={group.key} id={`report-group-${group.key}`} className="panel report-section">
     <div className="report-section-heading"><div><h2>{group.title}</h2><p className="muted">{group.subtitle}</p></div><span className="report-count">{items.length}</span></div>
     {items.length===0?<p className="muted">Нет записей в этой категории.</p>:items.map(item=>
      <article key={item.document_id+item.code} className="report-entry">
       <div className="report-entry-heading">
        <div><h3>{item.code}</h3>{item.title&&<p>{item.title}</p>}</div>
        <span className={'report-status status-'+item.status}>{item.registry_status||(item.status==='unknown'?'Не подтверждено':item.status==='obsolete'?'Не действует':'Действует')}</span>
       </div>
       {item.section==='requires_attention'&&<p className="outcome-reason"><b>Почему:</b> В документе используется недействующий норматив.{item.replacement?' Указана возможная замена: '+item.replacement+'.':' Замена в карточке не указана.'}</p>}
       {item.section==='unverified'&&<p className="outcome-reason"><b>Почему:</b> {unknownLabel(item.reason)}</p>}
       <details className="outcome-more pilot-report-entry"><summary>Источник статуса и упоминания ({item.evidence.length})</summary>
       <div className="report-details">
        <span><b>Документ:</b> {item.document_name}</span>
        <span><b>Страницы PDF:</b> {Array.from(new Set(item.evidence.flatMap(e=>e.page == null ? [] : [e.page]))).sort((a,b)=>a-b).join(', ')||'не определены'}</span>
        <span><b>Тип упоминания:</b> {item.reference_kind==='informative'?'Справочное':'Нормативное'}</span>
        <span><b>Дата официального подтверждения:</b> {date(item.checked_at)}</span>
        <span><b>Источник статуса:</b> {sourceLabel(item)}</span>
        {item.attempted_at&&!item.checked_at&&<span><b>Последняя попытка:</b> {date(item.attempted_at)}</span>}
       </div>
       {item.replacement&&<p className="report-replacement"><b>Указанный заменяющий стандарт:</b> {item.replacement}</p>}
       {item.source_url&&<p><a href={item.source_url} target="_blank" rel="noopener noreferrer">Сохранённая ссылка на источник</a></p>}
       <div className="report-evidence">
        <b>Упоминания в исходном документе · {item.evidence.length}</b>
        {item.evidence.length===0?<p className="muted">Нет подтверждённых цитат.</p>:
         <>
          {item.evidence.slice(0,2).map(e=><EvidenceQuote key={e.fragment_id+e.quote} item={e} documentId={item.document_id}/>)}
          {item.evidence.length>2&&<>
           <div className={'report-evidence-extra'+(expandedQuotes[item.document_id+item.code]?' is-open':'')}>
            {item.evidence.slice(2).map(e=><EvidenceQuote key={e.fragment_id+e.quote} item={e} documentId={item.document_id}/>)}
           </div>
           <button className="report-more-button no-print" type="button"
            aria-expanded={Boolean(expandedQuotes[item.document_id+item.code])}
            onClick={()=>setExpandedQuotes(previous=>({...previous,[item.document_id+item.code]:!previous[item.document_id+item.code]}))}>
            {expandedQuotes[item.document_id+item.code]?'Скрыть дополнительные упоминания':
             `Показать ещё ${item.evidence.length-2} упоминаний`}
           </button>
          </>}
         </>}
       </div>
       </details>
       {item.finding&&<div className="report-decision">
        <p><b>Решение эксперта:</b> {reviewLabel(item.finding.review_status)}</p>
        <p className="muted">{guidanceFor(item)}</p>
        {state!=='approved'&&<div className="horizontal no-print">
         <button disabled={busy} onClick={()=>review(item.finding!,'accepted')}>Подтвердить замечание</button>
         <button disabled={busy} className="secondary" onClick={()=>review(item.finding!,'rejected')}>Отклонить замечание</button>
        </div>}
       </div>}
      </article>
     )}
    </section>
   })}
   {otherFindings.length>0&&<section className="panel report-section">
    <h2>Другие замечания проекта</h2>
    {otherFindings.map(item=><article className="report-entry" key={item.id}>
     <h3>{item.type}</h3><p>{item.explanation}</p>
     {item.evidence.map((e,i)=><blockquote key={i}>«<SourceText target={{documentId:e.document_id,fragmentId:e.fragment_id,quote:e.quote}}/>» {documents.find(d=>d.id===e.document_id)?.pagination_kind==='physical' && e.page != null ? `(стр. ${e.page})` : '(физическая страница не определена)'}</blockquote>)}
     <p><b>Решение эксперта:</b> {reviewLabel(item.review_status)}</p>
     {state!=='approved'&&<div className="horizontal no-print">
      <button disabled={busy} onClick={()=>review({id:item.id,review_status:item.review_status,severity:item.severity,explanation:item.explanation,suggested_action:item.suggested_action},'accepted')}>Подтвердить</button>
      <button disabled={busy} className="secondary" onClick={()=>review({id:item.id,review_status:item.review_status,severity:item.severity,explanation:item.explanation,suggested_action:item.suggested_action},'rejected')}>Отклонить</button>
     </div>}
    </article>)}
   </section>}
   <p className="report-footnote">Автоматическая проверка не является юридическим заключением. Наличие заменяющего стандарта не означает автоматической обязанности заменить ссылку: применимость определяет эксперт. Неподтверждённые статусы нельзя трактовать как действующие или отменённые.</p>
  </>}
 </div>
}
