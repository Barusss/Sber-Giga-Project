import {createContext, useContext, useEffect, useMemo, useRef, useState} from 'react'
import type {ReactNode} from 'react'
import {API, json, request} from '../api/client'

export type Operation = {
  id: string
  project_id: string
  kind: 'upload'|'normative_extract'|'normative_check'|'comparison'|'comparison_batch'|'comparison_atom_recheck'
  status: 'queued'|'running'|'paused'|'completed'|'failed'|'cancelled'
  stage: string
  message: string
  filename?: string|null
  document_id?: string|null
  pair_ids: string[]
  test_mode?: boolean
  comparison_mode?: 'standard'|'expert'|null
  use_matching_tools?: boolean
  use_targeted_tools?: boolean
  generation_limit?: number|null
  atom_id?: string|null
  run_id?: string|null
  pause_requested?: boolean
  checkpoint?: {saved:number;uncertain:number;requests_attempted:number;by_phase:Record<string,number>;
    tokens_used:number;tokens_reserved:number;tokens_uncertain:number;token_budget:number;
    token_budget_warning:boolean;unaccounted_attempts:number}|null
  progress_current: number|null
  progress_total: number|null
  error: string|null
  result: Record<string,unknown>|null
  created_at: string
  completed_at: string|null
}

type OperationInput = {
  kind: Exclude<Operation['kind'],'upload'>
  document_id?: string
  pair_ids?: string[]
  refresh?: boolean
  test_mode?: boolean
  comparison_mode?: 'standard'|'expert'
  use_matching_tools?: boolean
  use_targeted_tools?: boolean
  allow_incomplete_sources?: boolean
  run_id?: string
  atom_id?: string
}

type ContextValue = {
  operations: Operation[]
  loading: boolean
  connectionError: boolean
  reload: () => Promise<void>
  start: (payload: OperationInput) => Promise<Operation>
  upload: (data: FormData) => Promise<Operation>
  cancel: (id: string) => Promise<void>
  pause: (id: string) => Promise<void>
  resume: (id: string, acceptReplayRisk?: boolean, tokenBudget?: number, generationLimit?: number) => Promise<void>
}

async function listJobs(base: string): Promise<Operation[]> {
  // Progress polling is intentionally silent in the debug log.
  const response = await fetch(`${API}${base}`, {cache:'no-store'})
  if (!response.ok) throw new Error(`Не удалось получить статус: ${response.status}`)
  return response.json() as Promise<Operation[]>
}

const OperationsContext = createContext<ContextValue|null>(null)
const active = (job: Operation) => job.status === 'queued' || job.status === 'running'

export function useOptionalOperations() {
  return useContext(OperationsContext)
}

export function useOperations() {
  const value = useContext(OperationsContext)
  if (!value) throw new Error('OperationsProvider is required')
  return value
}

export function OperationsProvider({projectId, children}: {
  projectId: string
  children: ReactNode
}) {
  const [operations, setOperations] = useState<Operation[]>([])
  const [loading, setLoading] = useState(true)
  const [connectionError, setConnectionError] = useState(false)
  const mounted = useRef(true)
  const base = `/projects/${projectId}/operations`

  const reload = async () => {
    const jobs = await listJobs(base)
    if (mounted.current) {
      setOperations(jobs)
      setLoading(false)
      setConnectionError(false)
    }
  }

  useEffect(() => {
    mounted.current = true
    let timer: ReturnType<typeof setTimeout> | undefined
    let cancelled = false
    setLoading(true)
    setOperations([])
    async function poll() {
      let delay = 6000
      try {
        const jobs = await listJobs(base)
        if (cancelled) return
        setOperations(jobs)
        setConnectionError(false)
        setLoading(false)
        delay = jobs.some(active) ? 1500 : 6000
      } catch {
        if (cancelled) return
        setConnectionError(true)
        setLoading(false)
        delay = 5000
      }
      if (!cancelled) timer = setTimeout(poll, delay)
    }
    void poll()
    return () => {cancelled = true; mounted.current = false; if (timer) clearTimeout(timer)}
  }, [base])

  async function start(payload: OperationInput) {
    const job = await request<Operation>(base, json('POST', payload))
    setOperations(previous => [job, ...previous.filter(item => item.id !== job.id)].slice(0, 40))
    void reload().catch(() => setConnectionError(true))
    return job
  }

  async function upload(data: FormData) {
    const job = await request<Operation>(`${base}/upload`, {method:'POST', body:data})
    setOperations(previous => [job, ...previous.filter(item => item.id !== job.id)].slice(0, 40))
    void reload().catch(() => setConnectionError(true))
    return job
  }

  async function cancel(id: string) {
    await request(`${base}/${id}/cancel`, {method:'POST'})
    await reload()
  }

  async function pause(id: string) {
    await request(`${base}/${id}/pause`, {method:'POST'})
    await reload()
  }

  async function resume(id: string, acceptReplayRisk = false, tokenBudget?: number, generationLimit?: number) {
    await request(`${base}/${id}/resume`,
      json('POST', {accept_replay_risk:acceptReplayRisk, llm_token_budget:tokenBudget, generation_limit:generationLimit}))
    await reload()
  }

  const value = useMemo(() => ({
    operations, loading, connectionError, reload, start, upload, cancel, pause, resume,
  }), [operations, loading, connectionError, base])

  return <OperationsContext.Provider value={value}>{children}</OperationsContext.Provider>
}

const titles: Record<Operation['kind'],string> = {
  upload: 'Загрузка и распознавание',
  normative_extract: 'Извлечение нормативных ссылок',
  normative_check: 'Проверка нормативов',
  comparison: 'Сверка ТУ и ЗнП',
  comparison_batch: 'Пакетная сверка документов',
  comparison_atom_recheck: 'Повторная проверка положения ЗнП',
}

function StatusIcon({status}: {status: Operation['status']}) {
  if (status === 'running' || status === 'queued') {
    return <span className="operation-spinner" aria-hidden="true"/>
  }
  return <span className={'operation-result-dot '+status} aria-hidden="true"/>
}

type ComparisonProgressData = {
  pair_id: string
  pair_index: number
  pair_total: number
  stage: string
  requirements_current: number|null
  requirements_total: number|null
  current_clause: string|null
  remaining_seconds: number|null
}

const comparisonSteps = [
  {stage:'reading', label:'Разбор документов'},
  {stage:'embedding', label:'Поиск соответствий'},
  {stage:'verifying', label:'Сопоставление положений ЗнП с ТУ'},
  {stage:'coverage', label:'Подтверждение условий ТУ и дополнительный поиск'},
  {stage:'audit', label:'Проверка возможных противоречий'},
  {stage:'persisting', label:'Формирование замечаний'},
  {stage:'snapshot', label:'Сохранение результата'},
]

function comparisonStageIndex(stage: string): number {
  if (stage === 'reading' || stage === 'preparing') return 0
  if (stage === 'embedding') return 1
  if (stage === 'verifying') return 2
  if (stage === 'coverage') return 3
  if (stage === 'audit') return 4
  if (stage === 'persisting') return 5
  if (stage === 'snapshot') return 6
  if (stage === 'complete' || stage === 'comparing') return 7
  return -1
}

function asComparisonProgress(job: Operation): ComparisonProgressData|null {
  const value = job.result?.comparison_progress
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const detail = value as Record<string,unknown>
  if (typeof detail.stage !== 'string' || typeof detail.pair_index !== 'number'
      || typeof detail.pair_total !== 'number') return null
  return {
    pair_id: String(detail.pair_id || ''),
    pair_index: detail.pair_index,
    pair_total: detail.pair_total,
    stage: detail.stage,
    requirements_current: typeof detail.requirements_current === 'number'
      ? detail.requirements_current : null,
    requirements_total: typeof detail.requirements_total === 'number'
      ? detail.requirements_total : null,
    current_clause: typeof detail.current_clause === 'string' ? detail.current_clause : null,
    remaining_seconds: typeof detail.remaining_seconds === 'number'
      ? detail.remaining_seconds : null,
  }
}

function formatRemaining(seconds: number): string {
  const minutes = Math.max(1, Math.ceil(seconds / 60))
  if (minutes < 60) return `около ${minutes} мин`
  const hours = Math.floor(minutes / 60)
  const rest = minutes % 60
  return rest ? `около ${hours} ч ${rest} мин` : `около ${hours} ч`
}

function ComparisonProgress({job}: {job: Operation}) {
  const data = asComparisonProgress(job)
  if (!data) return <p className="operation-waiting-detail">
    {job.status === 'queued' ? 'Ожидает свободного исполнителя' : 'Определяется состав документов и требований'}
  </p>
  const stage = comparisonStageIndex(data.stage)
  const current = data.requirements_current
  const total = data.requirements_total
  const hasCount = current !== null && total !== null && total > 0
  const percent = hasCount ? Math.min(100, Math.round(current / total * 100)) : null
  const sourceIsZnp = data.stage === 'verifying'
  const sourceIsTu = data.stage === 'coverage' || data.stage === 'audit'
  const countLabel = sourceIsZnp ? 'положений ЗнП' : sourceIsTu ? 'требований ТУ' : 'элементов'

  return <div className="operation-comparison-detail">
    <div className="operation-comparison-heading">
      <strong>Пара {data.pair_index} из {data.pair_total}</strong>
      {hasCount && <span>{countLabel}: {total}</span>}
    </div>
    <ol className="operation-stage-list" aria-label="Этапы сверки">
      {comparisonSteps.map((step,index) => <li key={step.stage}
        className={'operation-stage-item '+(index < stage ? 'done' : index === stage ? 'current' : 'pending')}
        aria-current={index === stage ? 'step' : undefined}>
        <span className="operation-stage-marker" aria-hidden="true"/>
        <span>{step.label}</span>
      </li>)}
    </ol>
    {hasCount && stage >= 2 && <div className="operation-requirements-progress">
      <div className="operation-requirements-head">
        <strong>Обработано {current} из {total} {countLabel}</strong>
        <span>{percent}%</span>
      </div>
      <div className="operation-progress" role="progressbar"
        aria-label={`Проверено ${countLabel} в текущей паре`}
        aria-valuemin={0} aria-valuemax={total} aria-valuenow={current}>
        <span className="operation-progress-fill" style={{width:`${percent}%`}}/>
      </div>
      <div className="operation-requirements-foot">
        {data.current_clause && (sourceIsZnp || sourceIsTu)
          ? <span>Сейчас: {sourceIsZnp ? 'положение ЗнП' : 'требование ТУ'} {data.current_clause}</span>
          : <span>Осталось: {Math.max(0, total-current)}</span>}
        {stage === 2 && data.remaining_seconds !== null &&
          <span>Примерно осталось: {formatRemaining(data.remaining_seconds)}</span>}
      </div>
      {data.current_clause && (sourceIsZnp || sourceIsTu) && <p className="operation-remaining-note">
        Осталось {countLabel}: {Math.max(0,total-current)}.
        Прогресс каждого этапа отдельно фиксируется в базе.
      </p>}
    </div>}
    {!hasCount && stage >= 0 && stage < 2 &&
      <p className="operation-waiting-detail">Число положений определяется по содержимому документов.</p>}
    {hasCount && stage === 1 && <p className="operation-waiting-detail">
      Выделено {total} положений ЗнП. Подготавливается поиск соответствующих требований ТУ.
    </p>}
  </div>
}

function OperationRow({job, cancel, pause, resume}: {
  job: Operation
  cancel: (id: string) => Promise<void>
  pause: (id: string) => Promise<void>
  resume: (id: string, acceptReplayRisk?: boolean, tokenBudget?: number, generationLimit?: number) => Promise<void>
}) {
  const [budgetInput, setBudgetInput] = useState('')
  const [generationInput, setGenerationInput] = useState('')
  const [resumeError, setResumeError] = useState('')
  const working = active(job)
  const knownProgress = job.progress_current !== null && job.progress_total !== null
    && job.progress_total > 0
  const percentage = knownProgress
    ? Math.min(100, Math.round((job.progress_current! / job.progress_total!) * 100))
    : null
  const isComparison = job.kind === 'comparison' || job.kind === 'comparison_batch'
  const canControl = isComparison || job.kind === 'comparison_atom_recheck'
  const description = job.filename || (job.kind === 'comparison_batch'
    ? `${job.pair_ids.length} сверок`
    : '')
  return <div className={'operation-row '+job.status} role={working ? 'status' : undefined}>
    <StatusIcon status={job.status}/>
    <div className="operation-row-body">
      <div className="operation-row-title">
        <strong>{titles[job.kind]}</strong>
        {job.comparison_mode && <span>{job.comparison_mode==='expert'?'Экспертная':'Стандартная'}{(job.use_matching_tools || job.use_targeted_tools)?' · инструменты':''}</span>}
        {description && <span>{description}</span>}
      </div>
      <p>{job.error || (job.message === 'Сверка не завершена: сохранена диагностика' ? 'Материалы сверки сохранены. Требуется дополнительная проверка инженером; официальный результат не обновлён.' : job.message)}</p>
      {(working || job.status === 'paused') && isComparison && job.stage !== 'budget_paused'
        && <ComparisonProgress job={job}/>}
      {canControl && job.checkpoint && <details className="workspace-evidence-details"><summary>Расход и сохранённые ответы</summary><p className="muted">
        Сохранено ответов DeepSeek: {job.checkpoint.saved}.
        Выполнено попыток запросов: {job.checkpoint.requests_attempted}.
        {job.generation_limit != null && ` Лимит генерации: ${job.generation_limit.toLocaleString('ru-RU')} токенов.`}
        {job.checkpoint.uncertain > 0 &&
          ` Запросов с неопределённым результатом: ${job.checkpoint.uncertain}.`}
      </p>
      <div className="operation-token-budget">
        <p>Токены: использовано фактически {job.checkpoint.tokens_used.toLocaleString('ru-RU')};
          зарезервировано для запросов {job.checkpoint.tokens_reserved.toLocaleString('ru-RU')};
          расход не определён {job.checkpoint.tokens_uncertain.toLocaleString('ru-RU')};
          бюджет {job.checkpoint.token_budget.toLocaleString('ru-RU')}.</p>
        {job.checkpoint.token_budget_warning && <p role="alert">
          Достигнуто не менее 80% бюджета с учётом резервов и неопределённого расхода.
        </p>}
        {job.checkpoint.unaccounted_attempts > 0 && <p role="alert">
          Старых запросов без данных о токенах: {job.checkpoint.unaccounted_attempts}.
          Безопасное продолжение этого запуска невозможно.
        </p>}
      </div></details>}
      {canControl && job.checkpoint?.token_budget_warning && <p role="alert">Достигнуто не менее 80% бюджета с учётом резервов. Подробнее в расходе.</p>}
      {canControl && (job.checkpoint?.unaccounted_attempts || 0) > 0 && <p role="alert">Есть запросы без учёта токенов. Продолжение заблокировано.</p>}
      {(job.status === 'paused' || job.status === 'failed') && (job.stage === 'budget_paused' || job.comparison_mode === 'expert') && job.checkpoint &&
        <label className="operation-budget-control">Новый бюджет токенов
          <input type="number" min={job.checkpoint.token_budget + 1} max={1000000000}
            value={budgetInput} onChange={event => setBudgetInput(event.target.value)}
            placeholder={String(job.checkpoint.token_budget + 1)}/>
        </label>}
      {(job.status === 'paused' || job.status === 'failed') && job.comparison_mode === 'expert' &&
        job.generation_limit != null && job.generation_limit < 128000 &&
        <label className="operation-budget-control">Новый лимит генерации на запрос
          <input type="number" min={job.generation_limit + 1} max={128000}
            value={generationInput} onChange={event => setGenerationInput(event.target.value)}
            placeholder={String(Math.min(128000, Math.max(64000, job.generation_limit + 16000)))}/>
          <small>До 128 000 токенов. Увеличение не меняет уже сохранённые ответы; повтор незавершённого запроса оплачивается заново.</small>
        </label>}
      {job.stage === 'generation_paused' && (job.generation_limit ?? 0) >= 128000 &&
        <p role="alert">Достигнут максимальный лимит генерации приложения. Нужна проверка размера пакета; продолжение без изменения невозможно.</p>}
      {resumeError && <p role="alert">{resumeError}</p>}
      {working && !isComparison && <div className="operation-progress" role="progressbar"
        aria-label={titles[job.kind]}
        aria-valuemin={percentage !== null ? 0 : undefined}
        aria-valuemax={percentage !== null ? 100 : undefined}
        aria-valuenow={percentage === null ? undefined : percentage}>
        {percentage !== null
          ? <span className="operation-progress-fill" style={{width:`${percentage}%`}}/>
          : <span className="operation-progress-indeterminate"/>}
      </div>}
    </div>
    {knownProgress && working && !isComparison && <span className="operation-numbers">
      {job.progress_current} / {job.progress_total}
    </span>}
    {working && job.kind === 'normative_check' &&
      <button type="button" className="secondary operation-cancel"
        onClick={() => void cancel(job.id)}>Остановить</button>}
    {working && canControl && <button type="button" className="secondary operation-cancel"
      onClick={() => void pause(job.id)}>Пауза</button>}
    {(job.status === 'paused' || job.status === 'failed') && canControl && <>
      <button type="button" className="secondary operation-cancel"
        disabled={(job.checkpoint?.unaccounted_attempts || 0) > 0 || (job.stage === 'generation_paused' && (job.generation_limit ?? 0) >= 128000)}
        onClick={() => {
          const risk = (job.checkpoint?.uncertain || 0) > 0
          if (risk && !window.confirm(
            'Последний ответ не сохранён: DeepSeek мог обработать и списать оплату. ' +
            'Повторить такой запрос и продолжить сверку?'
          )) return
          let nextBudget: number|undefined
          if (job.stage === 'budget_paused' || budgetInput.trim()) {
            nextBudget = Number(budgetInput)
            if (!Number.isSafeInteger(nextBudget) || nextBudget <= (job.checkpoint?.token_budget || 0)
                || nextBudget > 1000000000) {
              setResumeError('Укажите новый бюджет больше текущего, не более 1 000 000 000.')
              return
            }
          }
          let nextGeneration: number|undefined
          if (job.stage === 'generation_paused' || generationInput.trim()) {
            nextGeneration = Number(generationInput)
            if (job.comparison_mode !== 'expert' || !Number.isSafeInteger(nextGeneration)
                || nextGeneration <= (job.generation_limit || 0) || nextGeneration > 128000) {
              setResumeError('Укажите новый лимит генерации больше текущего, не более 128 000.')
              return
            }
            if (!window.confirm('Повысить лимит генерации? Незавершённый запрос будет выполнен заново и может увеличить расход. Сохранённые ответы не повторяются.')) return
          }
          setResumeError('')
          void resume(job.id, risk, nextBudget, nextGeneration).then(() => {
            setBudgetInput('');setGenerationInput('')
          }).catch(error => setResumeError(String(error)))
        }}>Продолжить</button>
      {job.status === 'paused' && <button type="button" className="secondary operation-cancel"
        onClick={() => void cancel(job.id)}>Завершить без продолжения</button>}
    </>}
  </div>
}

export function OperationsPanel() {
  const {operations, loading, connectionError, cancel, pause, resume} = useOperations()
  const current = operations.filter(active)
  const paused = operations.filter(job => job.status === 'paused')
  const completed = operations.filter(job => !active(job) && job.status !== 'paused')
  const [expanded, setExpanded] = useState(false)
  const [dismissed, setDismissed] = useState<string[]>([])
  // Successful completed work belongs in history; failed jobs still need
  // an obvious recovery action. Do not cover the main task with old banners.
  const failed = completed.filter(job => job.status === 'failed' && !dismissed.includes(job.id)).slice(0,1)
  if (loading) return null
  if (!current.length && !paused.length && !completed.length && !connectionError) return null
  return <section className="operations-panel pilot-operations" aria-label="Процессы проекта">
    {connectionError && <div className="operation-connection">
      Не удалось обновить статусы операций. Повторное подключение выполняется автоматически.
    </div>}
    {current.map(job => <OperationRow key={job.id} job={job} cancel={cancel}
      pause={pause} resume={resume}/>)}
    {paused.map(job => <OperationRow key={job.id} job={job} cancel={cancel}
      pause={pause} resume={resume}/>)}
    {!current.length && !paused.length && failed.map(job => <div className="operation-finished" key={job.id}>
      <OperationRow job={job} cancel={cancel} pause={pause} resume={resume}/>
      <button type="button" className="operation-dismiss" onClick={() => setDismissed(
        previous => [...previous, job.id]
      )} aria-label="Скрыть ошибку операции">Закрыть</button>
    </div>)}
    {completed.length > 0 && <div className="operation-history">
      <button type="button" className="operation-history-toggle"
        onClick={() => setExpanded(!expanded)} aria-expanded={expanded}>
        {expanded ? 'Скрыть историю операций' : 'История операций ('+completed.length+')'}
      </button>
      {expanded && <div className="operation-history-items">
        {completed.slice(0, 10).map(job =>
          <OperationRow key={job.id} job={job} cancel={cancel} pause={pause} resume={resume}/>)}
      </div>}
    </div>}
  </section>
}
