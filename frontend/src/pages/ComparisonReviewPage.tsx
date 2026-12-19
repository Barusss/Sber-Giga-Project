import {useEffect, useMemo, useRef, useState} from 'react'
import {useOperations} from '../operations/OperationsPanel'
import {ComparisonModeControl} from '../components/ComparisonModeControl'
import type {ComparisonMode} from '../components/ComparisonModeControl'
import {Link, useParams, useSearchParams} from 'react-router-dom'
import {json, request} from '../api/client'
import type {RequirementStatus as Status, RequirementCheckItem as VerificationItem, RequirementStats} from '../api/client'
import {ComparisonPair, RunSummary} from './ComparisonsPage'
import {AnalysisConfidence, AnalysisFallbackNotice, AnalysisScoreExplanation} from '../components/AnalysisQuality'
import type {AnalysisTrace} from '../components/AnalysisQuality'
import {RequirementReviewCard, relationLabel} from '../components/RequirementReviewCard'
import {UnresolvedSources} from '../components/UnresolvedSources'
import {reasonLabel} from '../components/uiLabels'
import {compact,conditionLabel} from '../components/requirementProblem'
import {SourceText,SourceOpen} from '../components/SourceViewer'

type AnalysisResult = {
  checked_requirements: VerificationItem[]
  stats: RequirementStats
  trace_info?: AnalysisTrace|null
}
type RunDetail = {run: RunSummary; result: AnalysisResult}
type ReviewFilter = 'all' | Status | 'local_covered_pending' | 'local_incomplete_pending'

function needsDecision(item:VerificationItem) {
  return item.status === 'needs_review' || (item.status === 'missing' && !item.is_confirmed_by_human)
}
function locallyCovered(item:VerificationItem) {
  const conditions = item.validation_details?.obligation_coverage || []
  return conditions.length > 0 && conditions.every(c => c.status === 'fulfilled' && c.checked !== false)
}
function matchesReviewFilter(item:VerificationItem, filter:ReviewFilter) {
  if (filter === 'all') return true
  if (filter === 'local_covered_pending') return needsDecision(item) && locallyCovered(item)
  if (filter === 'local_incomplete_pending') return needsDecision(item) && !locallyCovered(item)
  return item.status === filter
}
type SourceCoveragePreflight = {
  available: boolean
  complete: boolean
  total_fragments?: number
  source_recovery_max_calls?: number
  tu_source_coverage?: {complete: boolean; total_fragments: number; unclassified_count: number; review_hint_counts?: Record<string, number>}|null
  unclassified_count: number
  unclassified_by_block_type?: Record<string, number>
  review_hint_counts?: Record<string, number>
  table_structure_unverified?: string[]
  message?: string
}
type AtomReview = {
  id:string
  atom_id:string
  created_at:string
  result:{
    model_checked:boolean
    comparison_mode?:ComparisonMode|null
    candidate_count:number
    proposed_links:number
    validated_links:Array<{
      tu_requirement_id:string
      tu_clause_number:string
      tu_text:string
      relation:string
      proposed_relation?:string
      tu_quote:string
      znp_quote:string
      reasoning:string
      confidence?:number|null
      warnings:string[]
    }>
    rejected_links:Record<string,number>
    notice:string
  }
}

const atomOutcomes: Record<string,string> = {
  accepted_links: 'Найдены проверяемые доказательства',
  no_links: 'Модель не нашла подтверждение',
  nontechnical_reviewed: 'ИИ отнёс положение к контексту или служебному тексту',
  rejected_links: 'Предложения модели не приняты как доказательства',
  model_error: 'Запрос к DeepSeek завершился ошибкой',
  targeted_error: 'Дополнительный запрос к DeepSeek завершился ошибкой',
  audit_error: 'Проверка противоречий завершилась ошибкой',
  audit_uncertain: 'Проверка противоречий не дала однозначного ответа',
  model_skipped: 'ИИ-проверка пропущена после ошибки',
  request_limit: 'Достигнут лимит запросов',
  invalid_response: 'Ответ DeepSeek имеет неверный формат',
  context_limit: 'Исходный материал не помещается в настроенный контекст запроса',
  no_candidates: 'Не найдены подходящие положения ТУ',
  not_checked: 'ИИ-проверка не завершена',
}
type AtomResult = NonNullable<AnalysisTrace['znp_atom_results']>[number]

// These are evidence relations, not a verdict on the whole ZnP provision or TU requirement.
function AtomResultSummary({atom}: {atom:AtomResult}) {
  const conflict = atom.links.find(link=>link.relation==='conflicts')
  const suspected = atom.links.find(link=>link.relation!=='conflicts' && link.proposed_relation==='conflicts')
  const partial = atom.links.find(link=>link.relation==='partial')
  const support = atom.links.find(link=>link.relation==='supports')
  const explanation = conflict || suspected || partial || support
  const outcome = conflict ? 'Возможное противоречие' : suspected ? 'Возможное расхождение — нужна проверка' : partial ? 'Есть неподтверждённые условия' :
    support ? 'Есть подтверждение условия ТУ' : ''
  const failed = Boolean(atom.error) || ['model_error','targeted_error','audit_error','audit_uncertain',
    'model_skipped','request_limit','invalid_response','context_limit','not_checked'].includes(atom.outcome || '')
  return <>
    <span className="pilot-atom-heading">
      <strong>ЗнП · {atom.clause_number}{atom.page != null ? ' · стр. '+atom.page : ''}</strong>
      <span className="pilot-atom-open"><span className="pilot-atom-open-label">Открыть подробности</span><span className="pilot-atom-close-label">Свернуть подробности</span><span aria-hidden="true" className="pilot-atom-chevron">›</span></span>
    </span>
    <span className="pilot-atom-preview">{atom.text.replace(/\s+/g,' ')}</span>
    {explanation ? <span className={'outcome-inline '+(conflict?'danger':suspected||partial?'warn':'ok')}>
      <strong>{outcome} · ТУ {explanation.tu_clause_number}</strong>
      {explanation.reasoning?.trim() && <span> — {compact(explanation.reasoning,180)}</span>}
    </span> : <span className="pilot-atom-empty">
      {failed || !atom.model_checked ? 'Проверка не завершена' :
        atom.outcome === 'nontechnical_reviewed' ? 'Контекст или служебное положение по оценке ИИ' :
        atom.outcome === 'rejected_links' ? 'Предложенные доказательства отклонены' :
        'Доказательств соответствия не найдено'}
      <small>{atom.outcome === 'nontechnical_reviewed' ? 'Исходный текст сохранён.' : 'Это не доказывает несоответствие.'}</small>
    </span>}
    {!!atom.review_only_matches?.length&&<span className="outcome-inline warn"><strong>Нужна ручная проверка:</strong> модель нашла цитаты, смысловая связь не подтверждена.</span>}
    {atom.condition_review_incomplete && <span className="outcome-inline warn"><strong>Не все части положения проверены.</strong> Найденные доказательства сохранены.</span>}
    {!!atom.condition_review?.some(part=>part.status==='not_found') && <span className="pilot-atom-warning">По отдельным частям связь не найдена. Это не доказывает несоответствие.</span>}
    {failed && <span className="pilot-atom-warning">{atomOutcomes[atom.outcome || ''] || 'Есть ограничения проверки'}. Подробнее в диагностике.</span>}
  </>
}

const date = (stamp: string) => new Date(stamp).toLocaleString('ru-RU', {
  year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit',
})

export function ComparisonReviewPage({projectId, approved}: {projectId: string; approved: boolean}) {
  const {pairId} = useParams<{pairId:string}>()
  const {operations, start} = useOperations()
  const observedActiveRuns = useRef(new Set<string>())
  const processedRuns = useRef(new Set<string>())
  const processedAtomJobs = useRef(new Set<string>())
  const [searchParams, setSearchParams] = useSearchParams()
  const [pair, setPair] = useState<ComparisonPair|null>(null)
  const [runs, setRuns] = useState<RunSummary[]>([])
  const [detail, setDetail] = useState<RunDetail|null>(null)
  const [atomReviews, setAtomReviews] = useState<AtomReview[]>([])
  const [sourceCoverage, setSourceCoverage] = useState<SourceCoveragePreflight|null>(null)
  const layoutUnverified = Boolean(sourceCoverage?.table_structure_unverified?.length)
  const [status, setStatus] = useState<ReviewFilter>('all')
  const [perspective, setPerspective] = useState<'znp'|'tu'>('tu')
  const [expandedRequirement, setExpandedRequirement] = useState('')
  const [reviewOnly, setReviewOnly] = useState(false)
  const [search, setSearch] = useState('')
  const [comments, setComments] = useState<Record<string,string>>({})
  const [decisions, setDecisions] = useState<Record<string,Status>>({})
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [mode,setMode] = useState<ComparisonMode>('standard')
  const [tools,setTools] = useState(false)
  const base = `/projects/${projectId}/comparisons`
  const root = `${base}/${pairId}`
  const requestedRun = searchParams.get('run') || ''

  // Async refreshes must not overwrite an explicitly selected historical run.
  const selection = useRef({root, requestedRun, currentRun:pair?.current_run_id})
  selection.current = {root, requestedRun, currentRun:pair?.current_run_id}

  useEffect(() => {
    let active = true
    if (!pairId) return
    observedActiveRuns.current.clear();processedRuns.current.clear()
    setPair(null);setRuns([]);setDetail(null);setAtomReviews([]);setError('');setExpandedRequirement('');setPerspective('tu');setSearch('');setStatus('all');setReviewOnly(false)
    Promise.all([
      request<ComparisonPair>(root),
      request<RunSummary[]>(`${root}/runs`),
    ]).then(([p,r]) => {
      if (!active) return
      setPair(p);setRuns(r)
      if (!selection.current.requestedRun && r.length) {
        setSearchParams({run:p.current_run_id || r[0].id}, {replace:true})
      }
    }).catch(e => {if (active) setError(e instanceof Error ? e.message : String(e))})
    return () => {active = false}
  }, [root])

  useEffect(() => {
    if (!requestedRun || !pairId) {
      setDetail(null)
      return
    }
    let active = true
    setDetail(null);setError('')
    Promise.all([
      request<RunDetail>(`${root}/runs/${requestedRun}`),
      request<AtomReview[]>(`${root}/runs/${requestedRun}/atom-reviews`),
    ]).then(([next, reviews]) => {
        if (!active) return
        setDetail(next)
        setAtomReviews(reviews)
        setComments(Object.fromEntries(next.result.checked_requirements.map(
          item => [item.id,item.human_comment || '']
        )))
        setDecisions(Object.fromEntries(next.result.checked_requirements.map(
          item => [item.id,item.human_override_status || item.status]
        )))
      }).catch(e => {if (active) setError(e instanceof Error ? e.message : String(e))})
    return () => {active = false}
  }, [root, requestedRun])

  useEffect(() => {
    if (!pairId) return
    let active = true
    setSourceCoverage(null)
    void request<SourceCoveragePreflight>(`${root}/source-coverage`)
      .then(result => {if (active) setSourceCoverage(result)})
      .catch(() => {if (active) setSourceCoverage(null)})
    return () => {active = false}
  }, [root, pairId])

  const items = detail?.result.checked_requirements || []
  const atomResults = detail?.result.trace_info?.znp_atom_results || []
  const stageSummary = detail?.result.trace_info?.comparison_stages
  const llmUsage = detail?.result.trace_info?.llm_usage
  const showZnp = perspective === 'znp' && atomResults.length > 0
  const filteredAtoms = atomResults.filter(atom => !search.trim() ||
    [atom.text, atom.clause_number, ...atom.links.map(link =>
      link.tu_clause_number + ' ' + link.tu_text)].some(text =>
      text.toLocaleLowerCase('ru').includes(search.trim().toLocaleLowerCase('ru'))))
  const linkedAtoms = atomResults.filter(atom => atom.links.length > 0).length
  const checkedAtoms = atomResults.filter(atom => atom.model_checked).length
  const filtered = useMemo(() => items.filter(item =>
    matchesReviewFilter(item,status)
    && (!reviewOnly || needsDecision(item))
    && (!search.trim() || [item.requirement.text, item.requirement.clause_number,
      item.matched_clause?.text || '', item.reasoning || '']
      .some(text => text.toLocaleLowerCase('ru').includes(search.trim().toLocaleLowerCase('ru'))))
  ), [items, status, search, reviewOnly])

  const obligations = items.flatMap(item => item.validation_details?.obligation_coverage || [])
  const localCovered = obligations.filter(c => c.status === 'fulfilled' && c.checked !== false).length
  const modelMeasured = obligations.filter(c => typeof c.model_covered === 'boolean' && typeof c.model_object_consistent === 'boolean').length
  const modelPositive = obligations.filter(c => c.model_covered === true && c.model_object_consistent === true).length
  const humanDecided = items.filter(item => item.is_confirmed_by_human && item.status !== 'needs_review').length
  const pending = items.filter(needsDecision)
  const pendingWithCoverage = pending.filter(locallyCovered)
  const pendingWithoutCoverage = pending.filter(item => !locallyCovered(item))
  const reviewQueue = [...pendingWithCoverage,...pendingWithoutCoverage]
  const humanFulfilled = items.filter(item => item.status === 'fulfilled' && item.is_confirmed_by_human).length
  const autoFulfilled = items.filter(item => item.status === 'fulfilled' && !item.is_confirmed_by_human).length
  const percent = (n:number,total:number) => total ? Math.round(100*n/total) + '%' : '—'
  const showStatus = (value:ReviewFilter) => {
    setPerspective('tu');setStatus(value);setReviewOnly(false);setSearch('');setExpandedRequirement('')
    requestAnimationFrame(() => requestAnimationFrame(() =>
      document.getElementById('pilot-requirement-list')?.scrollIntoView({block:'start',behavior:'smooth'})))
  }
  const focusRequirement = (id:string) => {
    setPerspective('tu');setStatus('all');setReviewOnly(false);setSearch('');setExpandedRequirement(id)
    requestAnimationFrame(() => requestAnimationFrame(() =>
      document.getElementById('req-'+id)?.scrollIntoView({block:'start',behavior:'smooth'})))
  }

  const running = operations.some(job =>
    (job.kind === 'comparison' || job.kind === 'comparison_batch' ||
     job.kind === 'comparison_atom_recheck') &&
    (job.status === 'queued' || job.status === 'running' ||
      job.status === 'paused') &&
    !!pairId && job.pair_ids.includes(pairId))
  const atomInProgress = new Set(operations.filter(job =>
    job.kind === 'comparison_atom_recheck' && !!pairId &&
    job.pair_ids.includes(pairId) && job.run_id === requestedRun &&
    ['queued', 'running', 'paused'].includes(job.status)
  ).map(job => job.atom_id))

  useEffect(() => {
    if (!pairId) return
    const relevant = operations.filter(job =>
      (job.kind === 'comparison' || job.kind === 'comparison_batch') &&
      job.pair_ids.includes(pairId))
    for (const job of relevant) {
      if (['queued','running','paused'].includes(job.status)) observedActiveRuns.current.add(job.id)
    }
    const finished = relevant.filter(job => observedActiveRuns.current.has(job.id) &&
      ['completed','failed','cancelled'].includes(job.status) && !processedRuns.current.has(job.id))
    if (!finished.length) return
    finished.forEach(job => processedRuns.current.add(job.id))
    const previousCurrent = selection.current.currentRun
    // Completed history must never redirect a user to an older result.
    void Promise.all([
      request<ComparisonPair>(root), request<RunSummary[]>(root+'/runs'),
    ]).then(([nextPair,nextRuns]) => {
      if (selection.current.root !== root) return
      setPair(nextPair);setRuns(nextRuns)
      const selected = selection.current.requestedRun
      if ((!selected || selected === previousCurrent) && nextPair.current_run_id) {
        setSearchParams({run:nextPair.current_run_id},{replace:true})
      } else if (!selected && nextRuns.length) {
        setSearchParams({run:nextRuns[0].id},{replace:true})
      }
    }).catch(e => {
      if (selection.current.root === root) setError(e instanceof Error ? e.message : String(e))
    })
  }, [operations, root, pairId])

  useEffect(() => {
    if (!requestedRun || !pairId) return
    const finished = operations.filter(job =>
      job.kind === 'comparison_atom_recheck' &&
      job.run_id === requestedRun &&
      job.pair_ids.includes(pairId) &&
      (job.status === 'completed' || job.status === 'failed') &&
      !processedAtomJobs.current.has(job.id))
    if (!finished.length) return
    finished.forEach(job => processedAtomJobs.current.add(job.id))
    void request<AtomReview[]>(`${root}/runs/${requestedRun}/atom-reviews`)
      .then(setAtomReviews)
      .catch(e => setError(e instanceof Error ? e.message : String(e)))
  }, [operations, root, pairId, requestedRun])

  async function rerunAtom(atomId: string) {
    if (!pairId || !requestedRun || busy || running || approved) return
    setBusy(true)
    setError('')
    try {
      await start({
        kind:'comparison_atom_recheck',
        pair_ids:[pairId], run_id:requestedRun, atom_id:atomId,
        comparison_mode:mode,use_matching_tools:mode==='expert' && tools,use_targeted_tools:tools,
      })
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {setBusy(false)}
  }

  async function rerun(testMode = false) {
    if (busy || approved || running) return
    if (!testMode && !window.confirm('Запустить '+(mode==='expert'?'экспертную (повышенный расход)':'стандартную')+' платную полную сверку? Предыдущий результат сохранится в истории.')) return
    setBusy(true)
    setError('')
    try {
      let allowIncompleteSources = false
      if (!testMode) {
        // Fresh audit prevents spending on a document changed after page load.
        const audit = await request<SourceCoveragePreflight>(`${root}/source-coverage`)
        setSourceCoverage(audit)

        if (!audit.available) throw new Error(
          'Нет индексированных исходных фрагментов ТУ или ЗнП. Сверку запускать нельзя.'
        )
        const unclassified = audit.unclassified_count + (audit.tu_source_coverage?.unclassified_count ?? 0)
        if (unclassified > 0 && !window.confirm(
          `В ТУ и ЗнП осталось ${unclassified} исходных фрагментов без проверенной роли. ` +
          'Они могут содержать технические требования. Полнота документа не подтверждена; ' +
          'автоматические выводы будут ограничены. ' +
          ((audit.source_recovery_max_calls ?? 0) > 0
            ? `Дополнительно возможно до ${audit.source_recovery_max_calls} платных запросов для оценки ролей. `
            : '') +
          'Продолжить платную сверку с этими ограничениями?'
        )) return
        allowIncompleteSources = unclassified > 0
      }
      const job = await start({
        kind:'comparison', pair_ids:[pairId!], test_mode:testMode,
        allow_incomplete_sources:allowIncompleteSources,
        comparison_mode:testMode?'standard':mode,use_matching_tools:!testMode && mode==='expert' && tools,use_targeted_tools:tools,
      })
      observedActiveRuns.current.add(job.id)
    } catch(e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  async function deleteRun(run: RunSummary) {
    if (busy || approved || !window.confirm(
      `Удалить запуск от ${date(run.created_at)}? Это удалит только его сохранённый результат, остальные запуски сохранятся.`
    )) return
    setBusy(true);setError('')
    try {
      await request(`${root}/runs/${run.id}`, {method:'DELETE'})
      const nextRuns = runs.filter(item => item.id !== run.id)
      setRuns(nextRuns)
      const current = await request<ComparisonPair>(root)
      setPair(current)
      if (requestedRun === run.id) {
        const nextId = current.current_run_id || nextRuns[0]?.id
        setSearchParams(nextId ? {run:nextId} : {}, {replace:true})
        if (!nextId) setDetail(null)
      }
    } catch(e) {setError(e instanceof Error ? e.message : String(e))}
    finally {setBusy(false)}
  }

  async function save(item: VerificationItem) {
    if (!detail?.run.is_current || detail.run.assessment_state === 'incomplete' || detail.run.test_mode || busy || approved) return
    setBusy(true);setError('')
    try {
      const next = await request<RunDetail>(`${root}/runs/${detail.run.id}/confirm`,
        json('POST', {
          verification_id:item.id,
          status:decisions[item.id] || item.status,
          comment:comments[item.id] || null,
        }))
      setDetail(next)
      const [nextRuns, nextPair] = await Promise.all([
        request<RunSummary[]>(`${root}/runs`),
        request<ComparisonPair>(root),
      ])
      setRuns(nextRuns);setPair(nextPair)
    } catch(e) {setError(e instanceof Error ? e.message : String(e))}
    finally {setBusy(false)}
  }

  if (!pairId) return <p className="error">Сверка не выбрана.</p>
  return <div className="workspace-comparison-review">
    <div className="workspace-section-heading">
      <div>
        <Link to={base} className="workspace-back">Все сверки</Link>
        <h2>Сверка документов</h2>
        {pair && <p>{pair.tu_filename} / {pair.znp_filename}</p>}
      </div>
      {pair && !approved && <div className="workspace-row-actions">
        <details className="pilot-more-actions">
          <summary>Дополнительные действия</summary>
          <button type="button" className="secondary" disabled={busy || running || layoutUnverified}
            onClick={() => {if (window.confirm('Запустить платную пробную сверку? Она не изменит основной результат.')) void rerun(true)}}>
            Пробная сверка 10 × 10
          </button>
        </details>
        <button type="button" className={detail ? 'secondary' : ''} disabled={busy || running} onClick={() => rerun(false)}>
          {running ? 'Проверка выполняется' : busy ? 'Запускаем…' : runs.length ? 'Новая полная сверка' : 'Запустить полную сверку'}
        </button>
      </div>}
    </div>
    {pair && !approved && <ComparisonModeControl projectId={projectId} mode={mode} onMode={setMode} tools={tools} onTools={setTools} disabled={busy || running}/>}
    {!detail && <details className="workspace-evidence-details">
      <summary>Готовность исходных документов</summary>
    {layoutUnverified && <p className="workspace-analysis-note">
      Для части PDF принадлежность значений строкам и столбцам требует проверки. Такие источники не дают автоматического подтверждения.
    </p>}
    {!layoutUnverified && sourceCoverage && sourceCoverage.available && sourceCoverage.unclassified_count > 0 &&
      <p className="workspace-analysis-note">
        Исходный ЗнП: {sourceCoverage.total_fragments} фрагментов,
        {sourceCoverage.unclassified_count} не классифицированы после извлечения.
        В них могут содержаться параметры и ограничения из приложений.
        {(sourceCoverage.review_hint_counts?.normative_reference_candidate ?? 0) > 0 &&
          <> Из них {sourceCoverage.review_hint_counts?.normative_reference_candidate}
          похожи на позиции нормативного каталога — это только подсказка для проверки,
          а не разрешение исключить их.</>}
        Сверка доступна с предупреждением о полноте исходных данных.
      </p>}
    {sourceCoverage && ((sourceCoverage.review_hint_counts?.ocr_numeric_operator_unverified ?? 0) + (sourceCoverage.tu_source_coverage?.review_hint_counts?.ocr_numeric_operator_unverified ?? 0) > 0) &&
      <p className="workspace-analysis-note">OCR: знак между числами может быть распознан неверно (+ вместо ±). Сверьте его с изображением страницы. Исходный распознанный текст не изменён.</p>}
    {sourceCoverage?.tu_source_coverage && !sourceCoverage.tu_source_coverage.complete &&
      <p className="workspace-analysis-note">ТУ: {sourceCoverage.tu_source_coverage.unclassified_count} из {sourceCoverage.tu_source_coverage.total_fragments} фрагментов не классифицированы. Полнота ТУ не подтверждена.</p>}
    {sourceCoverage && !sourceCoverage.available &&
      <p className="workspace-analysis-note">
        В ТУ или ЗнП нет индексированных фрагментов. Проверьте загрузку и извлечение документа.
      </p>}
    {sourceCoverage?.available && sourceCoverage.complete && <p>Исходные фрагменты доступны для сверки.</p>}
    </details>}
    {error && <p role="alert" className="error">{error}</p>}
    {!pair ? <p className="muted">Загружаем сверку…</p> :
      <>
        <details className="panel workspace-history pilot-fold pilot-history">
          <summary>История запусков ({runs.length})</summary>
          {runs.length ? <div className="workspace-run-list">
            {runs.map(run => <div key={run.id} className={'workspace-run-row '+(requestedRun === run.id ? 'active' : '')}>
              <button type="button" className="workspace-run-select" onClick={() => setSearchParams({run:run.id})}>
                <strong>{date(run.created_at)}</strong>
                <small>{run.assessment_state === 'incomplete' ? 'Незавершённая сверка' : run.is_current ? 'Текущий результат' : 'Предыдущий результат'} ·
                  {run.test_mode ? 'Тест 10 × 10 · ' : ''}
                  {run.comparison_mode ? (run.comparison_mode==='expert'?'Экспертная · ':'Стандартная · ') : ''}
                  {run.stats.total || 0} требований · {run.confirmed} решений инженера
                </small>
              </button>
              {!approved && <button type="button" className="workspace-danger" disabled={busy}
                onClick={() => deleteRun(run)}>Удалить запуск</button>}
            </div>)}
          </div> : <p className="muted">Запусков пока нет. Выполните сверку, чтобы получить результаты.</p>}
        </details>
        {!detail && !runs.length && <section className="panel workspace-empty">
          <h3>Сверка ещё не выполнялась</h3><p>Запустите полную сверку, затем проверьте требования ТУ и сохраните решения инженера.</p>
        </section>}
        {!detail && runs.length > 0 && <p className="muted">Загружаем результат выбранной сверки…</p>}

        {detail && <div className="workspace-verification">
          <div className="workspace-section-heading pilot-result-heading">
            <div><h3>Результат сверки</h3><p>{date(detail.run.created_at)}</p></div>
            {detail.run.test_mode && <span className="workspace-status queued">
              Тест 10 ТУ × 10 ЗнП · только чтение · основная проверка не изменена
            </span>}
            {!detail.run.is_current && !detail.run.test_mode && <div className="pilot-history-notice">
              <span className="workspace-status queued">{detail.run.assessment_state === 'incomplete' ? 'Незавершённая сверка · диагностика' : 'Исторический результат · только чтение'}</span>
              {pair?.current_run_id && <button className="secondary" type="button" onClick={() => setSearchParams({run:pair.current_run_id!})}>К актуальному результату</button>}
            </div>}
            {detail.run.is_current && !detail.run.test_mode && detail.run.assessment_state !== 'incomplete' && <span className="workspace-status completed">Актуальный результат</span>}
          </div>
          {detail.run.assessment_state === 'incomplete' && <p role="alert" className="workspace-analysis-note">Автоматическая проверка не завершена. Ниже промежуточные данные, а не итог соответствия. Официальные результаты и решения инженера не заменены.</p>}
          <section className="pilot-overview panel" aria-label="Итог по требованиям">
            <div className="pilot-overview-head">
              <div><h3>Соответствие ЗнП требованиям ТУ</h3><p className="muted">Итоговые статусы целых требований ТУ с учётом решений инженера. Неподтверждённое требование не означает нарушение.</p></div>
              <div className="pilot-overview-total"><strong>{percent(items.filter(i => i.status === 'fulfilled').length,items.length)}</strong><small>Требований подтверждено</small><small>Автоматически: {autoFulfilled} · инженером: {humanFulfilled}</small></div>
            </div>
            <div className="pilot-metrics">
              <button type="button" onClick={() => showStatus('fulfilled')}><strong>{items.filter(i => i.status === 'fulfilled').length}/{items.length}</strong><span>Соответствуют</span><small className="pilot-metric-action">Открыть требования →</small></button>
              <button type="button" onClick={() => showStatus('needs_review')}><strong>{items.filter(i => i.status === 'needs_review').length}</strong><span>Нужна проверка инженера</span><small className="pilot-metric-action">Открыть требования →</small></button>
              <button type="button" onClick={() => showStatus('missing')}><strong>{items.filter(i => i.status === 'missing').length}</strong><span>Не соответствуют</span><small className="pilot-metric-action">Открыть требования →</small></button>
              <div className="pilot-metric-static"><strong>{humanDecided}/{items.length}</strong><span>Решены инженером</span></div>
            </div>
            <div className="pilot-progress" aria-label="Распределение итоговых статусов">
              {(['fulfilled','needs_review','missing'] as Status[]).map(value => <span key={value} className={value} style={{width:percent(items.filter(i => i.status === value).length,items.length) === '—' ? '0%' : 100*items.filter(i => i.status === value).length/items.length+'%'}}/>)}
            </div>
            {obligations.length > 0 && <div className="pilot-layer-metrics">
              <div><strong>{localCovered}/{obligations.length} · {percent(localCovered,obligations.length)}</strong><span>Условия, подтверждённые моделью и алгоритмом</span><small>Отдельные условия, не целые требования. Итог также зависит от полноты источников и проверки противоречий.</small></div>
              <div><strong>{modelMeasured ? modelPositive+'/'+modelMeasured+' · '+percent(modelPositive,modelMeasured) : 'Нет данных'}</strong><span>Условия, которые модель считает выполненными</span><small>{modelMeasured ? 'Оценены '+modelMeasured+' из '+obligations.length+' условий. Это не итоговое соответствие.' : (detail.run.assessment_state === 'incomplete' ? 'Этап подтверждения условий не завершён.' : 'В этом запуске отдельные решения модели не сохранены.')}</small></div>
            </div>}
            {(() => {
              const trace = detail.result.trace_info
              const tu = trace?.tu_source_coverage, znp = trace?.source_coverage
              const unresolved = (tu?.remaining_unreviewed_count ?? 0)+(znp?.remaining_unreviewed_count ?? 0)
              return unresolved > 0 ? <p className="pilot-caution"><strong>Ограничение результата:</strong> {unresolved} исходных фрагментов требуют уточнения (ТУ: {tu?.remaining_unreviewed_count ?? '—'}, ЗнП: {znp?.remaining_unreviewed_count ?? '—'}). До уточнения источников автоматический итог может оставаться неподтверждённым, даже если доказательства найдены.</p> :
                (tu?.complete === false || znp?.complete === false) ? <div className="pilot-caution">
                  <strong>Не все фрагменты документов удалось проверить.</strong>
                  {([['ТУ',tu],['ЗнП',znp]] as const).map(([label, side]) => side?.complete === false &&
                    <p key={label}>{label}: не удалось определить назначение {side.unclassified_count ?? 'неизвестно'} фрагментов; дополнительно оценено ИИ {side.model_reviewed_count ?? 'нет данных'}; осталось без оценки {side.remaining_unreviewed_count ?? 'нет данных'}. Проверьте диагностику источников.</p>)}
                </div> : null
            })()}
            {pair && detail.result.trace_info && <UnresolvedSources key={detail.run.id} trace={detail.result.trace_info} tuId={pair.tu_document_id} znpId={pair.znp_document_id}/>}
            <div className="pilot-next">
              <div><strong>{pending.length ? (detail.run.is_current && detail.run.assessment_state !== 'incomplete' && !approved && !detail.run.test_mode ? 'Следующий шаг: проверить требования' : 'Требования без окончательного решения') : 'Решения по требованиям сохранены'}</strong>
                <p>{pending.length ? 'Требуют проверки: '+pending.length+' из '+items.length+'. '+(detail.run.is_current && detail.run.assessment_state !== 'incomplete' && !approved && !detail.run.test_mode ? 'Проверяйте только требования с нерешёнными вопросами или противоречиями.' : 'Этот запуск доступен только для чтения.') : 'Откройте отчёт проекта для итогового рассмотрения.'}</p>
              </div>
              {pending.length ? <button type="button" onClick={() => focusRequirement(reviewQueue[0].requirement.id)}>Перейти к проверке</button> : <Link className="workspace-link" to={`/projects/${projectId}/report`}>Открыть отчёт</Link>}
            </div>
            {pending.length > 0 && <div className="pilot-review-queue">
              <button type="button" className="secondary" disabled={!pendingWithCoverage.length} onClick={() => showStatus('local_covered_pending')}>
                <strong>{pendingWithCoverage.length}</strong><span>Все условия подтверждены — есть открытые вопросы</span><small>Доказательства проверены, но остались ограничения итоговой сверки или возможные противоречия.</small><span className="pilot-queue-action">Открыть требования для проверки <span aria-hidden="true">→</span></span>
              </button>
              <button type="button" className="secondary" disabled={!pendingWithoutCoverage.length} onClick={() => showStatus('local_incomplete_pending')}>
                <strong>{pendingWithoutCoverage.length}</strong><span>Не все условия ТУ подтверждены</span><small>Нужно проверить недостающие или спорные доказательства.</small><span className="pilot-queue-action">Открыть неподтверждённые требования <span aria-hidden="true">→</span></span>
              </button>
            </div>}
          </section>
          {detail.run.test_mode && <p className="workspace-analysis-note">
            Тестовый запуск: выбрано до 10 технических требований ТУ
            и до 10 исходных технических положений ЗнП со всеми выделенными условиями, без преамбул и перечней нормативных актов.
            Положения, оставшиеся за лимитом запросов, помечены как не проверенные ИИ. Результат не распространяется
            на остальные пункты документов и не изменяет основные замечания.
          </p>}
          {detail.run.test_mode && <details className="workspace-evidence-details">
            <summary>Выбранные требования ТУ ({items.length})</summary>
            {items.map(item => <p key={item.id}><strong>ТУ {item.requirement.clause_number}</strong> — {item.requirement.text}</p>)}
          </details>}
          <details className="panel pilot-fold"><summary>Техническая диагностика запуска и источников</summary>
          <AnalysisFallbackNotice trace={detail.result.trace_info} items={detail.result.checked_requirements}/>
          {detail.result.trace_info?.atomization && <details className="workspace-evidence-details">
            <summary>Выделение отдельных требований ЗнП: {detail.result.trace_info.atomization.atoms_total} положений</summary>
            <p>
              Исходных пунктов: {detail.result.trace_info.atomization.clauses_total}.
              Разделено моделью: {detail.result.trace_info.atomization.clauses_split}.
              Получено проверяемых положений: {detail.result.trace_info.atomization.atoms_total}.
              Сохранено целиком: {detail.result.trace_info.atomization.fallback_clauses}.
            </p>
            {detail.result.trace_info.atomization.degraded &&
              <p>DeepSeek был недоступен. Необработанные пункты сохранены целиком; разделение на отдельные условия не завершено.</p>}
            {detail.result.trace_info.atomization.fallback_reasons &&
              Object.entries(detail.result.trace_info.atomization.fallback_reasons).map(([reason, count]) =>
                <p key={reason}>{reason}: {count}</p>)}
          </details>}
          <AnalysisScoreExplanation/>
          {stageSummary && <section className="workspace-stage-overview" aria-label="Этапы сверки">
            <div className="workspace-stage-summary">
              <h4>Поиск ЗнП → ТУ</h4>
              <strong>{stageSummary.matching.checked} из {stageSummary.matching.total}</strong>
              <p>Положений ЗнП проверено моделью. Принято доказательств: {stageSummary.matching.validated_links}.</p>
              <small>Запросов: {llmUsage?.attempted_by_phase.matching ?? 'нет данных'}.
                {stageSummary.matching.unreviewed > 0
                  ? ` Не проверено: ${stageSummary.matching.unreviewed}.`
                  : ' Основной проход завершён.'}</small>
            </div>
            <div className="workspace-stage-summary">
              <h4>Подтверждение условий ТУ</h4>
              <strong>{stageSummary.coverage.fulfilled} из {stageSummary.coverage.total}</strong>
              <p>Условий подтверждено доказательствами. Не проверено: {stageSummary.coverage.unreviewed}.</p>
              <small>Запросов: {llmUsage?.attempted_by_phase.coverage ?? 'нет данных'}.
                {stageSummary.coverage.unreviewed > 0
                  ? ' Не все условия проверены, отсутствие подтверждения не означает несоответствие.'
                  : ` Без доказательств: ${stageSummary.coverage.uncovered}.`}</small>
            </div>
            <div className="workspace-stage-summary">
              <h4>Дополнительный поиск ТУ → ЗнП</h4>
              {stageSummary.targeted.enabled ? <>
                <strong>{llmUsage?.attempted_by_phase.targeted ?? stageSummary.targeted.attempted} запросов</strong>
                <p>Дополнительный поиск по ЗнП: принято доказательств {stageSummary.targeted.validated_links}.</p>
                <small>{stageSummary.targeted.limit_reached
                  ? 'Лимит дополнительного поиска достигнут. Основной поиск от этого не становится незавершённым.'
                  : stageSummary.targeted.incomplete_requirements
                    ? `Дополнительный поиск не завершён для ${stageSummary.targeted.incomplete_requirements} требований ТУ. Нужна проверка инженера.`
                    : 'Отдельный этап, не показатель качества основного поиска.'}</small>
              </> : <>
                <strong>Отключён</strong>
                <p>В тесте 10 × 10 выполняются только поиск ЗнП → ТУ и подтверждение условий ТУ.</p>
                <small>Дополнительные платные запросы не выполнялись.</small>
              </>}
            </div>
          </section>}
          </details>
          {atomResults.length > 0 && <>
            <div className="workspace-toolbar pilot-view-tabs">
              <button type="button" onClick={() => {setPerspective('tu');setSearch('')}}
                aria-pressed={!showZnp} className={!showZnp ? 'primary' : 'secondary'}>
                Проверка требований ТУ ({items.length})
              </button>
              <button type="button" onClick={() => {setPerspective('znp');setSearch('')}}
                aria-pressed={showZnp} className={showZnp ? 'primary' : 'secondary'}>
                Проверка положений ЗнП ({atomResults.length})
              </button>
            </div>
            {showZnp && <p className="workspace-help">ИИ рассмотрел {checkedAtoms} из {atomResults.length} положений ЗнП; {linkedAtoms} имеют найденные доказательства по ТУ. Итог по всему требованию ТУ смотрите в его карточке.</p>}
            {detail.result.trace_info?.matching_limit_reached && <p className="workspace-analysis-note">
              Достигнут лимит запросов основного поиска ЗнП → ТУ.
              Необработанные положения сохранены, отсутствие подтверждения не означает несоответствие.
            </p>}
          </>}
          {showZnp ? <>
            <div className="workspace-analysis-note">
              <strong>Что найдено в ЗнП по требованиям ТУ</strong>
              <p>Ниже — доказательства и возможные расхождения. Окончательный результат смотрите в карточке ТУ.</p>
            </div>
            <div className="workspace-toolbar">
              <input type="search" value={search} onChange={e => setSearch(e.target.value)}
                placeholder="Поиск по ЗнП и связанным ТУ" aria-label="Поиск по положениям ЗнП"/>
            </div>
            {filteredAtoms.map(atom => <div className="source-atom-card" key={atom.atom_id}><details className="panel workspace-requirement pilot-fold pilot-atom">
              <summary><AtomResultSummary atom={atom}/></summary>
              <div className="workspace-requirement-head">
                <h3>Положение ЗнП {atom.clause_number}</h3>
                <span className="workspace-status queued">
                  {atom.links.length ? `Найдено доказательств: ${atom.links.length}` :
                    atom.model_checked ? 'Модель не нашла подтверждение' : 'Основной поиск не завершён'}
                </span>
              </div>
              {!approved && <div className="workspace-row-actions">
                <button type="button" className="secondary"
                  disabled={busy || running || !atom.sources?.length}
                  onClick={() => {if (window.confirm('Запустить '+(mode==='expert'?'экспертную (повышенный расход)':'стандартную')+' платную повторную проверку этого положения?')) void rerunAtom(atom.atom_id)}}
                  title={!atom.sources?.length
                    ? 'В старом отчёте отсутствуют сохранённые исходные фрагменты'
                    : 'Повторная проверка положения моделью; опубликованный итог не изменяется'}>
                  {atomInProgress.has(atom.atom_id) ? 'Перепроверяется…' : mode==='expert'?'Экспертная перепроверка ЗнП':'Повторить ИИ-проверку ЗнП'}
                </button>
                {!atom.sources?.length && <small className="muted">
                  Для этой записи нет достаточных данных источника. Доступно в новых отчётах.
                </small>}
              </div>}
              {atomReviews.filter(review => review.atom_id === atom.atom_id).map(review =>
                <details key={review.id} className="workspace-evidence-details">
                  <summary>{review.result.comparison_mode==='expert'?'Экспертная':'Отдельная'} повторная проверка от {date(review.created_at)} ·
                    связей: {review.result.validated_links.length}</summary>
                  <p className="workspace-analysis-note">{review.result.notice}</p>
                  <p>Кандидатов: {review.result.candidate_count}.
                    Предложено: {review.result.proposed_links}.
                    Принято доказательств: {review.result.validated_links.length}.</p>
                  {review.result.validated_links.map((link, index) =>
                    <div className="workspace-znp-link"
                      key={link.tu_requirement_id + '-' + index}>
                      <strong>ТУ {link.tu_clause_number} · {relationLabel(link.relation)}</strong>
                      {link.proposed_relation && link.proposed_relation!==link.relation && <small>Предложение модели: {relationLabel(link.proposed_relation)}; итог скорректирован валидатором.</small>}
                      <p><SourceText target={{documentId:pair?.tu_document_id,sources:items.find(i=>i.requirement.id===link.tu_requirement_id)?.requirement.sources,quote:link.tu_text}}/></p>
                      <blockquote>ТУ: <SourceText target={{documentId:pair?.tu_document_id,sources:items.find(i=>i.requirement.id===link.tu_requirement_id)?.requirement.sources,quote:link.tu_quote}}/></blockquote>
                      <blockquote>ЗнП: <SourceText target={{documentId:pair?.znp_document_id,sources:atom.sources,quote:link.znp_quote}}/></blockquote>
                      <p>{link.reasoning}</p>
                      {!!link.warnings.length && <small>
                        Предупреждения контекста: {link.warnings.join(', ')}
                      </small>}
                    </div>)}
                </details>)}
              <p className="pilot-full-text"><SourceText target={{documentId:pair?.znp_document_id,sources:atom.sources,quote:atom.text}}/></p>
              {atom.model_role_reason && <p className="muted">Как модель определила назначение текста: {atom.model_role_reason}</p>}
              <details className="workspace-evidence-details"><summary>Диагностика поиска положения</summary>
              <p className="muted">
                {atom.outcome === 'nontechnical_reviewed' ? 'Основной поиск: ИИ классифицировал положение' : atom.model_checked ? 'Основной поиск: DeepSeek проверил кандидатов ТУ' :
                  'Основной поиск: DeepSeek не завершил проверку положения'}.
                {atom.outcome && atom.outcome !== 'accepted_links' && atom.outcome !== 'no_links'
                  ? ` ${atomOutcomes[atom.outcome] || 'Результат требует уточнения'}.` : ''}
                Подобрано положений ТУ: {atom.candidates_count}.
                {atom.targeted_checked ? ' Дополнительный поиск ТУ → ЗнП также рассматривал это положение.' : ''}
                {atom.links.filter(link => link.source_phase === 'targeted').length > 0
                  ? ` Дополнительным обратным поиском найдено доказательств: ${atom.links.filter(link => link.source_phase === 'targeted').length}.`
                  : ''}
                {atom.page != null ? ` Страница ЗнП: ${atom.page}.` : ''}
              </p>
              {atom.search_channels?.length === 1 && atom.search_channels[0] === 'lexical' &&
                <p className="workspace-analysis-note">Семантический поиск недоступен; использован лексический поиск.</p>}
              {atom.error && <p className="workspace-analysis-note">Ошибка: {atom.error}</p>}
              {!!atom.condition_review?.length && <details className="workspace-evidence-details">
                <summary>Проверка частей положения ({atom.condition_review.length})</summary>
                {atom.condition_review.map(part=><div key={part.part} className="outcome-condition">
                  <strong>{({linked:"Найдена связь (не итоговый вывод)",not_found:"Связь не найдена",uncertain:"Нужна проверка инженера",context:"Поясняющий контекст",unreviewed:"Проверка не завершена"})[part.status]}</strong>
                  <p><SourceText target={{documentId:pair?.znp_document_id,sources:atom.sources,quote:part.text}}/></p>
                </div>)}
              </details>}
              {(atom.proposed_links ?? 0) > 0 && <p className="muted">
                Основной и дополнительный поиск предложили: {atom.proposed_links}.
                Прошло проверку: {atom.validated_links ?? 0}.
              </p>}
              {(atom.independent_conflict_links ?? 0) > 0 &&
                <p className="workspace-analysis-note">Независимо подтверждено противоречий: {atom.independent_conflict_links}.</p>}
              {atom.rejected_links && Object.keys(atom.rejected_links).length > 0 &&
                <p className="workspace-analysis-note">Причины отклонения: {Object.entries(atom.rejected_links).map(
                  ([reason, count]) => `${reasonLabel(reason)}: ${count}`
                ).join('; ')}.</p>}
              {atom.candidates && atom.candidates.length > 0 && <details className="workspace-evidence-details">
                <summary>Найденные кандидаты ТУ ({atom.candidates.length})</summary>
                {atom.candidates.map(candidate => {
                  const tu=items.find(i=>i.requirement.id===candidate.requirement_id)?.requirement
                  return <div key={candidate.requirement_id} className="outcome-condition">
                    <b>ТУ {candidate.clause_number}</b><small> · рейтинг поиска {Math.round(candidate.similarity_score * 100)}%</small>
                    {tu&&<p><SourceText target={{documentId:pair?.tu_document_id,fragmentId:tu.fragment_id,sources:tu.sources,quote:tu.text}}/></p>}
                    <button className="secondary" type="button" onClick={()=>focusRequirement(candidate.requirement_id)}>Открыть требование ТУ</button>
                  </div>
                })}
              </details>}
              {stageSummary?.targeted.limit_reached && !atom.targeted_checked &&
                <p className="workspace-analysis-note">Дополнительный поиск ограничен лимитом запросов. Отсутствие связи не является выводом о несоответствии.</p>}
              </details>
              {!!atom.review_only_matches?.length&&<section>
                <h4>Кандидаты для ручной проверки</h4>
                {atom.review_only_matches.map(m=><div key={m.link_id} className="outcome-condition">
                  <strong>ТУ {m.tu_clause_number} · смысл не подтверждён</strong>
                  <div className="pilot-quote-grid">
                    <div><h4>ТУ</h4><blockquote><SourceText target={{documentId:pair?.tu_document_id,fragmentId:m.tu_fragment_id,quote:m.tu_quote}}/></blockquote></div>
                    <div><h4>ЗнП</h4><blockquote><SourceText target={{documentId:pair?.znp_document_id,fragmentId:m.fragment_id,quote:m.quote}}/></blockquote></div>
                  </div>
                  {m.reasoning&&<p>Предложение модели: {m.reasoning}</p>}
                  <button type="button" className="secondary" onClick={()=>focusRequirement(m.tu_requirement_id)}>Открыть требование ТУ и решение</button>
                </div>)}
              </section>}
              {atom.links.length ? atom.links.map((link, index) =>
                <details className="workspace-znp-link pilot-fold" key={link.tu_requirement_id + '-' + index}>
                  <summary>ТУ {link.tu_clause_number} · {relationLabel(link.relation)} <span className="pilot-link-action">Открыть цитаты и объяснение →</span></summary>
                  <div className="workspace-requirement-head">
                    <strong>Сопоставление с ТУ {link.tu_clause_number}
                      {link.source_phase === 'targeted' ? ' · дополнительный поиск ТУ → ЗнП' :
                       link.source_phase === 'matching' ? ' · основной поиск ЗнП → ТУ' :
                       link.source_phase === 'audit' ? ' · независимая проверка противоречий' : ''}
                    </strong>
                    <span className={'workspace-status '+(
                      link.relation === 'supports' ? 'fulfilled' : 'needs_review'
                    )}>
                      {link.relation === 'supports' ? 'Подтверждает условие ТУ' :
                        link.relation === 'conflicts' ? 'Возможное противоречие' :
                        'Частичное соответствие'}
                    </span>
                  </div>
                  <button type="button" className="secondary" onClick={() => focusRequirement(link.tu_requirement_id)}>Открыть требование ТУ и решение</button>
                  <AnalysisConfidence scope="link" method="llm" score={link.confidence}/>
                  <div className="workspace-evidence-grid">
                    <section>
                      <h4>Задание на проектирование</h4>
                      <p><SourceText target={{documentId:pair?.znp_document_id,sources:atom.sources,quote:atom.text}}/></p>
                      <blockquote><SourceText target={{documentId:pair?.znp_document_id,fragmentId:link.fragment_id,sources:atom.sources,quote:link.znp_quote}}/></blockquote>
                    </section>
                    <section>
                      <h4>Технические условия</h4>
                      <p>{link.tu_text}</p>
                      <blockquote><SourceText target={{documentId:pair?.tu_document_id,fragmentId:link.tu_fragment_id,sources:items.find(i=>i.requirement.id===link.tu_requirement_id)?.requirement.sources,quote:link.tu_quote}}/></blockquote>
                    </section>
                  </div>
                  {(() => {
                    const tuItem = items.find(item => item.requirement.id === link.tu_requirement_id)
                    const conditions = tuItem?.validation_details?.obligation_coverage || []
                    return conditions.length ? <details className="workspace-evidence-details">
                      <summary>Подтверждение условий этого требования ТУ ({conditions.filter(c => c.status === 'fulfilled').length} из {conditions.length})</summary>
                      {conditions.map(condition => <p key={condition.obligation_id}>
                        <strong>{conditionLabel(condition)}</strong> — {condition.text}
                        {condition.reasoning ? ` · ${condition.reasoning}` : ''}
                      </p>)}
                    </details> : null
                  })()}
                  <div className="workspace-analysis-note">
                    <strong>Вывод сопоставления</strong>
                    <p>{link.reasoning || 'Пояснение модели не сохранено.'}</p>
                    {typeof link.search_score === 'number' && Number.isFinite(link.search_score) &&
                      <small title="Поисковая оценка кандидата, не уверенность DeepSeek">
                        Ранжирование поиска: {Math.round(link.search_score * 100)}%
                      </small>}
                  </div>
                </details>) :
                <div className="workspace-evidence-grid">
                  <section>
                    <h4>Задание на проектирование</h4>
                    <p>{atom.text}</p>
                  </section>
                  <section>
                    <h4>Технические условия</h4>
                    <p className="muted">Подтверждение пока не найдено. Это не означает несоответствие.</p>
                  </section>
                </div>}
            </details><div className="source-card-action"><SourceOpen target={{documentId:pair?.znp_document_id,sources:atom.sources,quote:atom.text}}/></div></div>)}
            {!filteredAtoms.length && <p className="muted">Положения ЗнП по запросу не найдены.</p>}
          </> : <>
          <div id="pilot-requirement-list" className="workspace-toolbar pilot-review-toolbar">
            <input type="search" value={search} onChange={e => setSearch(e.target.value)}
              placeholder="Поиск по требованиям" aria-label="Поиск по требованиям"/>
            <select value={status} aria-label="Фильтр статусов"
              onChange={e => setStatus(e.target.value as typeof status)}>
              <option value="all">Все требования</option>
              <option value="fulfilled">Соответствуют</option>
              <option value="missing">Не соответствуют</option>
              <option value="needs_review">Нужна проверка инженера</option>
              <option value="local_covered_pending">Все условия подтверждены автоматически, нужно решение</option>
              <option value="local_incomplete_pending">Не все условия подтверждены, нужно решение</option>
            </select>
            <label className="pilot-check"><input type="checkbox" checked={reviewOnly} onChange={e => setReviewOnly(e.target.checked)}/> Только требующие проверки</label>
          </div>
          <p className="workspace-help">Показано {filtered.length} из {items.length} требований. Раскройте одно требование для просмотра условий, доказательств и решения.</p>
          {filtered.map(item => <RequirementReviewCard key={item.id} item={item} tuId={pair?.tu_document_id} znpId={pair?.znp_document_id}
            expanded={expandedRequirement === item.requirement.id}
            onToggle={() => setExpandedRequirement(previous => previous === item.requirement.id ? '' : item.requirement.id)}
            editable={detail.run.is_current && detail.run.assessment_state !== 'incomplete' && !approved && !detail.run.test_mode}
            busy={busy} decision={decisions[item.id] || item.status} comment={comments[item.id] ?? ''}
            onDecision={value => setDecisions(prev => ({...prev,[item.id]:value}))}
            onComment={value => setComments(prev => ({...prev,[item.id]:value}))}
            onSave={() => void save(item)}
            onNext={reviewQueue.some(next => next.id !== item.id) ? () => {
              const position = reviewQueue.findIndex(next => next.id === item.id)
              const next = reviewQueue.slice(position+1).find(entry => entry.id !== item.id) || reviewQueue.find(entry => entry.id !== item.id)
              if (next) focusRequirement(next.requirement.id)
            } : undefined}/>)}
          {!filtered.length && <p className="muted">По фильтру требований не найдено.</p>}
          </>}
        </div>}
      </>}
  </div>
}
