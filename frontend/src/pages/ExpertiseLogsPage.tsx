import {useEffect, useRef, useState} from 'react'
import {Project, request} from '../api/client'
import {phaseLabel,reasonLabel} from '../components/uiLabels'
import {EmptyState} from '../components/EmptyState'
import {ErrorMessage} from '../components/ErrorMessage'
import {Skeleton} from '../components/Skeleton'
import './expertise-logs.css'

type Run = {run_id:string; timestamp:string; operation_kind?:string; job_id?:string; document_id?:string; capture_payloads:boolean}
type Event = {timestamp:string; event:string; phase?:string; call_id?:string; [key:string]:unknown}
type Call = {call_id:string; timestamp:string; phase?:string; service:string; status:string; model?:string; status_code?:number; elapsed_ms?:number; prompt_tokens?:number; completion_tokens?:number; reasoning_tokens?:number; total_tokens?:number; prompt_cache_hit_tokens?:number; prompt_cache_miss_tokens?:number; error_type?:string; events:number}
type Page<T> = {items:T[]; next_offset:number|null}
type RunPage = Page<Run> & {enabled:boolean; payloads_enabled:boolean}
type Capture = {available:boolean; reason?:string; data?:unknown}
type CallData = {request:Capture; response:Capture}

const kinds:Record<string,string> = {
  upload:'Загрузка и распознавание', reindex:'Переиндексация документа',
  normative_extract:'Извлечение нормативов', normative_check:'Проверка нормативов',
  registry_check_code:'Проверка одного ГОСТ / СП', comparison:'Сверка ТУ и ЗнП',
  comparison_batch:'Пакетная сверка', comparison_direct:'Сверка ТУ и ЗнП (прямой запуск)',
  comparison_atom_recheck:'Повторная проверка положения ЗнП',
}
const phases:Record<string,string> = {
  unknown:'Общий', ...kinds, matching:'Первичное сопоставление', targeted:phaseLabel('targeted'),
  coverage:phaseLabel('coverage'), contradictions:phaseLabel('contradictions'),
  atomization:phaseLabel('atomization'), source_recovery:phaseLabel('source_recovery'),
  parsing:'Распознавание', indexing:'Индексация', reading:'Подготовка',
  extracting:'Извлечение нормативов', verifying:'Сверка', audit:phaseLabel('audit'),
  snapshot:'Сохранение результата', checking:'Проверка нормативов',
  complete:'Завершение', budget_paused:'Пауза по бюджету', paused:'Пауза',
}
const statuses:Record<string,string> = {
  pending:'Отправлен', received:'Ответ получен', success:'Успешно',
  error:'Ошибка', replayed:'Сохранённый ответ (без нового запроса)',
  running:'Выполняется', completed:'Завершено', failed:'Ошибка',
  paused:'Приостановлено', cancelled:'Отменено',
}
const events:Record<string,string> = {
  'run.start':'Начало операции', 'run.finish':'Завершение попытки',
  'run.error':'Ошибка операции', 'operation.progress':'Этап операции',
  'operation.error':'Ошибка фоновой операции', 'comparison.entry':'Запуск сверки',
  'comparison.documents':'Документы сверки', 'comparison.progress':'Ход сверки',
  'document.parsed':'Документ распознан', 'comparison.clauses_extracted':'Извлечены положения',
  'comparison.source_coverage':'Проверка полноты исходного текста',
  'comparison.source_recovery':'Уточнение пропущенных фрагментов',
  'comparison.atomization_complete':'Выделение отдельных требований завершено',
  'comparison.verification_start':'Начало сопоставления',
  'comparison.verification_complete':'Сопоставление завершено',
  'matching.batch.begin':'Подготовлены кандидаты ТУ',
  'matching.batch.reply':'Получен ответ по положению',
  'matching.batch.validated':'Проверены цитаты и связи',
  'matching.role_rejected':'Отклонена служебная классификация технического текста',
  'matching.row_rejected':'Предложения модели по положению не приняты; нужна отдельная проверка',
  'matching.llm_failure':'Ошибка модели при сопоставлении',
  'matching.tool':'Вызов локального инструмента',
  'matching.tools.skipped':'Инструменты пропущены из-за лимита контекста',
  'provider.request.start':'Запрос DeepSeek подготовлен',
  'provider.http.attempt':'HTTP-запрос DeepSeek',
  'provider.http.response':'HTTP-ответ DeepSeek',
  'provider.response.parsed':'Ответ и расход токенов',
  'provider.response.accepted':'Ответ получен полностью',
  'provider.response.rejected':'Ответ отклонён',
  'provider.response.malformed':'Некорректный ответ API',
  'provider.network.error':'Сетевая ошибка DeepSeek',
  'provider.http.error':'HTTP-ошибка DeepSeek',
  'provider.json.invalid':'Ответ не является JSON',
  'provider.json.invalid_type':'Неверная структура JSON',
  'provider.json.valid':'JSON принят',
  'provider.json.repaired':'JSON восстановлен',
  'checkpoint.sent':'Запрос зарегистрирован для возобновления',
  'checkpoint.saved':'Ответ сохранён для повторного использования',
  'checkpoint.replay':'Использован сохранённый ответ',
  'checkpoint.truncated_replay':'Использована сохранённая отметка о неполном ответе',
  'checkpoint.failed':'Ошибка запроса сохранена',
  'ledger.request':'Вызов модели учтён в бюджете',
  'ledger.limit':'Достигнут лимит вызовов',
  'ledger.success':'Вызов модели завершён',
  'ledger.failure':'Вызов модели завершился ошибкой',
  'registry.http.request':'Запрос к Росстандарту',
  'registry.http.response':'Ответ Росстандарта',
  'registry.http.error':'Сетевая ошибка Росстандарта',
  'registry.cooldown':'Пауза запросов к Росстандарту',
}
const fieldNames:Record<string,string> = {
  status:'Статус', stage:'Этап', phase:'Фаза', current:'Обработано', total:'Всего',
  elapsed_ms:'Длительность, мс', status_code:'HTTP', error_type:'Тип ошибки',
  reason:'Причина', finish_reason:'Причина завершения', prompt_tokens:'Входные токены',
  completion_tokens:'Выходные токены', reasoning_tokens:'Токены углублённого анализа', total_tokens:'Всего токенов',
  prompt_cache_hit_tokens:'Токенов из кеша', prompt_cache_miss_tokens:'Токенов без кеша',
  model:'Модель', candidate_count:'Кандидатов', atom_index:'Номер положения',
  clause_number:'Положение', batch:'Пакет', accepted:'Принято доказательств',
  total_rejected:'Не принято предложений', rejection_reasons:'Причины отклонения',
  attempt:'Попытка', attempts:'Попыток', proposed_role:'Роль модели',
}

function object(value:unknown):Record<string,unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as Record<string,unknown> : {}
}
function parsed(value:unknown):unknown {
  if(typeof value !== 'string') return value
  try { return JSON.parse(value) as unknown } catch { return value }
}
function pretty(value:unknown):string {
  const decoded = parsed(value)
  return typeof decoded === 'string' ? decoded : (JSON.stringify(decoded,null,2) ?? '—')
}
function date(value?:string) {
  return value ? new Date(value).toLocaleString('ru-RU') : '—'
}
function num(value?:number) {
  return typeof value === 'number' ? value.toLocaleString('ru-RU') : '—'
}
function label(value?:string, map:Record<string,string> = phases) {
  return value ? map[value] ?? value : '—'
}
function errorText(e:unknown) { return e instanceof Error ? e.message : String(e) }

function TextBlock({title,value}:{title:string;value:unknown}) {
  const [copy,setCopy] = useState('')
  const text = pretty(value)
  async function copyText() {
    try { await navigator.clipboard.writeText(text); setCopy('Скопировано') }
    catch { setCopy('Не удалось скопировать; выделите текст вручную') }
  }
  return <section className="log-text-section">
    <div className="panel-heading"><h3>{title}</h3>
      <button className="secondary" onClick={()=>void copyText()}>Копировать</button>
    </div>
    {copy && <small role="status">{copy}</small>}
    <pre>{text}</pre>
  </section>
}

function GroupPreview({value}:{value:unknown}) {
  const payload = object(parsed(value))
  if (!Array.isArray(payload.znp_atoms)) return null
  const texts = object(payload.text_pool)
  const candidates = object(payload.tu_candidates)
  return <details className="log-details">
    <summary>Читаемый запрос: {payload.znp_atoms.length} положений ЗнП, {Object.keys(candidates).length} уникальных ТУ</summary>
    {payload.znp_atoms.map((entry,index)=>{
      const atom = object(entry)
      const ids = Array.isArray(atom.candidate_ids) ? atom.candidate_ids : []
      return <details className="log-details" key={String(atom.id ?? index)}>
        <summary>ЗнП {String(atom.clause_number ?? index+1)} · {ids.length} кандидатов ТОП-6</summary>
        <p className="muted">{String(atom.section_path ?? '')}</p>
        <pre>{String(texts[String(atom.text_id)] ?? atom.text ?? '')}</pre>
        {ids.map((id,i)=>{
          const item = object(candidates[String(id)])
          return <div key={String(id)} className="log-candidate">
            <strong>#{i+1} ТУ {String(item.clause_number ?? id)}</strong>
            <pre>{String(texts[String(item.text_id)] ?? item.text ?? '')}</pre>
          </div>
        })}
      </details>
    })}
  </details>
}

function CallDetails({data}:{data:CallData}) {
  const req = object(data.request.data)
  const messages = Array.isArray(req.messages) ? req.messages.map(object) : []
  const system = messages.find(m=>m.role==='system')?.content
  const user = messages.find(m=>m.role==='user')?.content
  const res = object(data.response.data)
  const choice = Array.isArray(res.choices) ? object(res.choices[0]) : {}
  const answer = object(choice.message).content ?? res.answer ?? res.body ?? data.response.data
  const unavailable = (capture:Capture) => capture.reason === 'disabled'
    ? 'Запись и просмотр полных данных отключены. Укажите EXPERTISE_LOG_CAPTURE_PAYLOADS=true в файле настроек API и пересоздайте контейнер. Новые запросы будут сохраняться полностью.'
    : capture.reason === 'too_large' ? 'Запись слишком велика для просмотра в браузере; файл сохранён на сервере.'
    : 'Данные не сохранены, ответ ещё не получен или запись недоступна.'
  if(data.request.reason==='disabled'&&data.response.reason==='disabled')return <p className="muted">{unavailable(data.request)} Ранее не записанные данные восстановить нельзя.</p>
  return <div className="log-body-stack">
    {!data.request.available ? <p className="muted">{unavailable(data.request)}</p> : <>
      {system !== undefined && <TextBlock title="Системный промпт" value={system}/>}
      {user !== undefined && <><GroupPreview value={user}/><TextBlock title="Данные, переданные модели" value={user}/></>}
      {messages.length === 0 ? <TextBlock title="Запрос" value={data.request.data}/> :
        <details className="log-details"><summary>Полный исходный запрос (JSON)</summary>
          <TextBlock title="Запрос API (JSON)" value={data.request.data}/>
        </details>}
    </>}
    {data.response.available ? <>
      <TextBlock title="Ответ" value={answer}/>
      {res.usage !== undefined && <TextBlock title="Расход токенов (usage)" value={res.usage}/>}
      {res.body_omitted === true && <p className="muted">Тело ответа превышало безопасный предел записи.</p>}
      <details className="log-details"><summary>Полный исходный ответ API</summary>
        <TextBlock title="Ответ API" value={data.response.data}/>
      </details>
    </> : <p className="muted">{unavailable(data.response)}</p>}
  </div>
}

function EventDetails({event}:{event:Event}) {
  const {timestamp,event:name,phase,call_id,run_id,pid,monotonic_ns,subject,...rest} = event
  // Hide internal bookkeeping in the main view, but retain it in raw details.
  void run_id; void pid; void monotonic_ns; void subject
  const entries = Object.entries(rest).filter(([,v])=>v!==null && v!==undefined)
  return <details className="log-details log-event">
    <summary><span className="log-event-time">{date(timestamp)}</span>
      <strong>{events[name] ?? 'Дополнительное техническое событие'}</strong><span className="muted">{label(phase)}</span></summary>
    {call_id && <p className="muted">ID вызова: <code>{call_id}</code></p>}
    <dl>{entries.map(([key,value])=><div key={key}>
      <dt>{fieldNames[key] ?? 'Технический параметр: '+key}</dt>
      <dd>{typeof value==='string' ? (key==='reason'||key==='proposed_role' ? reasonLabel(value) : label(value,key==='status'?statuses:phases)) : key==='rejection_reasons' ? Object.entries(object(value)).map(([reason,count])=>reasonLabel(reason)+': '+String(count)).join('; ') : pretty(value)}</dd>
    </div>)}</dl>
    <details className="log-details"><summary>Событие JSON</summary><pre>{pretty(event)}</pre></details>
  </details>
}

export function ExpertiseLogsPage() {
  const [projects,setProjects] = useState<Project[]>([])
  const [project,setProject] = useState('')
  const [runs,setRuns] = useState<RunPage|null>(null)
  const [runOffset,setRunOffset] = useState(0)
  const [runId,setRunId] = useState('')
  const [tab,setTab] = useState<'calls'|'events'>('calls')
  const [calls,setCalls] = useState<Page<Call>|null>(null)
  const [timeline,setTimeline] = useState<Page<Event>|null>(null)
  const [offset,setOffset] = useState(0)
  const [callId,setCallId] = useState('')
  const [data,setData] = useState<CallData|null>(null)
  const [statusFilter,setStatusFilter] = useState('')
  const [serviceFilter,setServiceFilter] = useState('')
  const [search,setSearch] = useState('')
  const [revision,setRevision] = useState(0)
  const [error,setError] = useState<unknown>(null)
  const [detailError,setDetailError] = useState('')
  const detailRef = useRef<HTMLElement|null>(null)
  const base = project ? '/expertise-logs/'+encodeURIComponent(project) : ''
  const selected = runs?.items.find(r=>r.run_id===runId)

  useEffect(()=>{
    let active=true
    request<Project[]>('/projects').then(items=>{
      if(!active)return
      setProjects(items)
      setProject(prev=>prev || items[0]?.id || 'registry')
    }).catch(e=>{if(active)setError(e)})
    return ()=>{active=false}
  },[revision])
  useEffect(()=>{
    if(!base)return
    let active=true
    setError(null);setRuns(null)
    request<RunPage>(base+'?offset='+runOffset+'&limit=50').then(page=>{
      if(!active)return
      setRuns(page)
      setRunId(prev=>page.items.some(r=>r.run_id===prev) ? prev : page.items[0]?.run_id ?? '')
    }).catch(e=>{if(active)setError(e)})
    return ()=>{active=false}
  },[base,runOffset,revision])
  useEffect(()=>{
    if(!base || !runId)return
    let active=true
    setError(null)
    if(tab==='calls'){
      setCalls(null)
      const query = new URLSearchParams({offset:String(offset),limit:'100'})
      if(statusFilter)query.set('status',statusFilter)
      if(serviceFilter)query.set('service',serviceFilter)
      request<Page<Call>>(base+'/'+runId+'/calls?'+query).then(page=>{if(active)setCalls(page)})
        .catch(e=>{if(active)setError(e)})
    }else{
      setTimeline(null)
      request<Page<Event>>(base+'/'+runId+'/events?offset='+offset+'&limit=200')
        .then(page=>{if(active)setTimeline(page)}).catch(e=>{if(active)setError(e)})
    }
    return ()=>{active=false}
  },[base,runId,tab,offset,revision,statusFilter,serviceFilter])
  useEffect(()=>{
    if(!base || !runId || !callId)return
    let active=true
    setData(null);setDetailError('')
    request<CallData>(base+'/'+runId+'/calls/'+encodeURIComponent(callId))
      .then(value=>{if(active)setData(value)}).catch(e=>{if(active)setDetailError(errorText(e))})
    return ()=>{active=false}
  },[base,runId,callId,revision])

  function openCall(id:string){
    if(callId===id){ detailRef.current?.scrollIntoView({block:'start'}); return }
    setCallId(id);setData(null);setDetailError('')
  }
  useEffect(()=>{
    if(callId)detailRef.current?.scrollIntoView({block:'start'})
  },[callId])

  function selectRun(id:string){
    setRunId(id);setOffset(0);setCallId('');setData(null);setCalls(null);setTimeline(null);setSearch('')
  }
  function selectProject(id:string){
    setProject(id);setRunOffset(0);selectRun('')
  }
  const visibleCalls = (calls?.items ?? []).filter(call=>[
    call.call_id,call.service,call.model,label(call.phase),label(call.status,statuses),call.error_type,
  ].some(value=>String(value??'').toLocaleLowerCase('ru').includes(search.toLocaleLowerCase('ru'))))
  const visibleEvents = (timeline?.items ?? []).filter(event=>
    [event.event,events[event.event],label(event.phase),pretty(event)].some(value=>
      String(value??'').toLocaleLowerCase('ru').includes(search.toLocaleLowerCase('ru'))))
  const next = tab==='calls'?calls?.next_offset:timeline?.next_offset
  return <div className="expertise-logs">
    <div className="workspace-section-heading">
      <div><h1>Журнал операций</h1><p>Запросы DeepSeek и Росстандарта, этапы обработки, ошибки и сохранённые ответы.</p></div>
      <button className="secondary" onClick={()=>setRevision(n=>n+1)}>Обновить</button>
    </div>
    {error != null && <ErrorMessage error={error} onRetry={()=>setRevision(n=>n+1)}/>}
    <section className="panel log-controls">
      <label>Проект или реестр
        <select value={project} onChange={e=>selectProject(e.target.value)}>
          <option value="" disabled>Выберите проект</option>
          {projects.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}
          <option value="registry">Общий реестр ГОСТ и СП</option>
        </select>
      </label>
      {runs && <div className="log-notice">
        {!runs.enabled ? 'Журнал не включён на сервере.' :
          runs.payloads_enabled ? 'Полные запросы и ответы сохраняются на сервере. Они могут содержать конфиденциальные документы.' :
            'Пишутся только события и метрики. Для записи промптов и ответов включите EXPERTISE_LOG_CAPTURE_PAYLOADS=true.'}
      </div>}
    </section>
    <div className="log-layout">
      <aside className="panel log-runs">
        <h2>Операции</h2>
        {!runs && !error && <Skeleton rows={3} columns={1} label="Загружаем операции…"/>}
        {runs?.items.length===0 && <EmptyState
          headingLevel={3}
          title="Операций пока нет"
          description="Журнал наполнится после загрузки документов, извлечения нормативов или запуска сверки."
        />}
        {runs?.items.map(r=><button key={r.run_id} className={'log-run'+(r.run_id===runId?' active':'')}
          onClick={()=>{if(r.run_id!==runId)selectRun(r.run_id)}}>
          <strong>{label(r.operation_kind,kinds)}</strong>
          <span>{date(r.timestamp)}</span>
          <small>{r.job_id?'Задание '+r.job_id.slice(0,8):'Попытка '+r.run_id.slice(0,8)}</small>
        </button>)}
        <div className="horizontal log-pagination">
          <button className="secondary" disabled={runOffset===0} onClick={()=>{selectRun('');setRunOffset(n=>Math.max(0,n-50))}}>Назад</button>
          <button className="secondary" disabled={runs?.next_offset==null} onClick={()=>{selectRun('');setRunOffset(runs?.next_offset??0)}}>Далее</button>
        </div>
      </aside>
      {runId && <section className="panel log-main">
        <div className="panel-heading">
          <div><h2>{label(selected?.operation_kind,kinds)}</h2>
            <small>{date(selected?.timestamp)} · {runId.slice(0,8)}</small></div>
          <button className="secondary" onClick={()=>openCall('operation')}>Данные операции</button>
        </div>
        <div className="horizontal log-tabs">
          <button className={tab==='calls'?'':'secondary'} onClick={()=>{setTab('calls');setOffset(0);setSearch('')}}>Запросы и ответы</button>
          <button className={tab==='events'?'':'secondary'} onClick={()=>{setTab('events');setOffset(0);setSearch('')}}>Хронология этапов</button>
        </div>
        <div className="log-filters">
          <input type="search" value={search} onChange={e=>setSearch(e.target.value)} placeholder="Поиск на текущей странице" aria-label="Поиск по журналу"/>
          {tab==='calls' && <>
            <select aria-label="Сервис" value={serviceFilter} onChange={e=>{setServiceFilter(e.target.value);setOffset(0)}}>
              <option value="">Все сервисы</option><option>DeepSeek</option><option>Росстандарт</option>
            </select>
            <select aria-label="Статус вызова" value={statusFilter} onChange={e=>{setStatusFilter(e.target.value);setOffset(0)}}>
              <option value="">Все статусы</option>
              {['pending','received','success','error','replayed'].map(s=><option key={s} value={s}>{statuses[s]}</option>)}
            </select>
          </>}
        </div>
        {tab==='calls' ? <>
          {!calls && !error && <p className="muted">Загрузка вызовов…</p>}
          {calls && visibleCalls.length===0 && <p className="muted">Нет подходящих вызовов. Этапы без внешних запросов доступны в хронологии.</p>}
          {visibleCalls.length>0 && <div className="table-scroll"><table className="log-call-table">
            <thead><tr><th>Время / сервис</th><th>Этап</th><th>Результат</th><th>Вход / выход</th><th>Время</th><th></th></tr></thead>
            <tbody>{visibleCalls.map(c=><tr key={c.call_id} className={callId===c.call_id?'selected':''}>
              <td><strong>{c.service}</strong><br/><small>{date(c.timestamp)}</small>{c.model&&<><br/><small>{c.model}</small></>}</td>
              <td>{label(c.phase)}</td>
              <td><span className={'log-status '+c.status}>{label(c.status,statuses)}</span>
                {c.status_code!==undefined&&<><br/><small>HTTP {c.status_code}</small></>}
                {c.error_type&&<><br/><small>{c.error_type}</small></>}</td>
              <td>{num(c.prompt_tokens)} / {num(c.completion_tokens)}<br/><small>Всего: {num(c.total_tokens)}</small>{c.reasoning_tokens!==undefined&&<><br/><small>Углублённый анализ: {num(c.reasoning_tokens)}</small></>}{c.prompt_cache_hit_tokens!==undefined&&<><br/><small>Кеш: {num(c.prompt_cache_hit_tokens)}</small></>}</td>
              <td>{c.elapsed_ms===undefined?'—':(c.elapsed_ms/1000).toFixed(2)+' с'}</td>
              <td><button className="secondary" onClick={()=>openCall(c.call_id)}>Открыть</button></td>
            </tr>)}</tbody>
          </table></div>}
        </> : <>
          {!timeline && !error && <p className="muted">Загрузка событий…</p>}
          {timeline && visibleEvents.length===0 && <p className="muted">Нет подходящих событий.</p>}
          {visibleEvents.map((e,i)=><EventDetails key={e.timestamp+':'+i} event={e}/>)}
        </>}
        <div className="horizontal log-pagination">
          <button className="secondary" disabled={offset===0} onClick={()=>setOffset(n=>Math.max(0,n-(tab==='calls'?100:200)))}>Назад</button>
          <small>Записи с {offset+1}</small>
          <button className="secondary" disabled={next==null} onClick={()=>setOffset(next??0)}>Далее</button>
        </div>
        {callId && <section className="log-call-detail" ref={detailRef}>
          <div className="panel-heading"><div><h2>{callId==='operation'?'Данные операции':'Запрос и ответ'}</h2><small>{callId}</small></div>
            <button className="secondary" onClick={()=>{setCallId('');setData(null)}}>Закрыть</button></div>
          {detailError && <p className="error">{detailError}</p>}
          {!data && !detailError && <p className="muted">Загрузка данных…</p>}
          {data && <CallDetails key={callId} data={data}/>}
        </section>}
      </section>}
    </div>
  </div>
}
