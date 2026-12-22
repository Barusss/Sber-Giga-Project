import {useEffect, useMemo, useRef, useState} from 'react'
import {useOperations} from '../operations/OperationsPanel'
import {ComparisonModeControl} from '../components/ComparisonModeControl'
import type {ComparisonMode} from '../components/ComparisonModeControl'
import {Link} from 'react-router-dom'
import {Document, json, request} from '../api/client'
import type {RequirementStats, AssessmentOutcome} from '../api/client'

export type RunSummary = {
  id: string
  created_at: string
  is_current: boolean
  assessment_state?: 'complete'|'incomplete'|'unknown'
  test_mode?: boolean
  comparison_mode?: ComparisonMode|null
  confirmed: number
  assessment_counts?: Record<AssessmentOutcome,number>
  stats: Partial<RequirementStats>
}

export type ComparisonPair = {
  id: string
  project_id: string
  tu_document_id: string
  znp_document_id: string
  tu_filename: string
  znp_filename: string
  created_at: string
  status: 'queued'|'ready'|'reviewed'|'incomplete'
  run_count: number
  current_run_id: string | null
  latest: RunSummary | null
  latest_attempt?: RunSummary | null
}

const statusLabels: Record<ComparisonPair['status'], string> = {
  queued: 'Ожидает запуска',
  incomplete: 'Материалы для проверки',
  ready: 'На рассмотрении',
  reviewed: 'Рассмотрено',
}

export function ComparisonsPage({projectId, approved}: {projectId: string; approved: boolean}) {
  const {operations,start} = useOperations()
  const seenFinished = useRef(new Set<string>())
  const [documents, setDocuments] = useState<Document[]>([])
  const [pairs, setPairs] = useState<ComparisonPair[]>([])
  const [filter, setFilter] = useState<'all'|ComparisonPair['status']>('all')
  const [search, setSearch] = useState('')
  const [selected, setSelected] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [mode,setMode] = useState<ComparisonMode>('standard')
  const [tools,setTools] = useState(false)
  const [error, setError] = useState('')
  const base = `/projects/${projectId}/comparisons`

  const reload = async () => {
    const [nextDocs, nextPairs] = await Promise.all([
      request<Document[]>(`/projects/${projectId}/documents`),
      request<ComparisonPair[]>(`/projects/${projectId}/comparisons`),
    ])
    setDocuments(nextDocs)
    setPairs(nextPairs)
  }

  useEffect(() => {
    let active = true
    Promise.all([
      request<Document[]>(`/projects/${projectId}/documents`),
      request<ComparisonPair[]>(`/projects/${projectId}/comparisons`),
    ]).then(([docs, records]) => {
      if (active) {setDocuments(docs); setPairs(records)}
    }).catch(e => {if (active) setError(e instanceof Error ? e.message : String(e))})
    return () => {active = false}
  }, [projectId])

  useEffect(() => {
    const finished = operations.filter(job =>
      (job.kind === 'comparison' || job.kind === 'comparison_batch') &&
      (job.status === 'completed' || job.status === 'failed' ||
       job.status === 'cancelled') && !seenFinished.current.has(job.id))
    if (!finished.length) return
    finished.forEach(job => seenFinished.current.add(job.id))
    void reload().catch(e => setError(e instanceof Error ? e.message : String(e)))
  }, [operations])

  const pairJobs = operations.filter(job =>
    (job.kind === 'comparison' || job.kind === 'comparison_batch' ||
      job.kind === 'comparison_atom_recheck') &&
    (job.status === 'queued' || job.status === 'running' || job.status === 'paused'))
  const runningPairs = new Set(pairJobs.flatMap(job => job.pair_ids))
  const pausedPairs = new Set(pairJobs.filter(job => job.status === 'paused')
    .flatMap(job => job.pair_ids))

  const tuDocs = documents.filter(doc => doc.kind === 'tu')
  const znpDocs = documents.filter(doc => doc.kind === 'znp')
  const existing = new Map(pairs.map(pair => [`${pair.tu_document_id}|${pair.znp_document_id}`, pair]))
  const waiting = pairs.filter(pair => pair.status === 'queued' && !pair.latest_attempt)
  const unfinished = pairs.filter(pair => pair.status === 'incomplete')
  const toReview = pairs.filter(pair => pair.status === 'ready')
  const reviewed = pairs.filter(pair => pair.status === 'reviewed')

  const visible = useMemo(() => pairs.filter(pair => {
    const matchesFilter = filter === 'all' || filter === pair.status
    const matchesSearch = !search.trim() || [pair.tu_filename, pair.znp_filename, pair.id]
      .some(value => value.toLocaleLowerCase('ru').includes(search.trim().toLocaleLowerCase('ru')))
    return matchesFilter && matchesSearch
  }), [pairs, filter, search])

  function toggle(key: string) {
    setSelected(previous => previous.includes(key)
      ? previous.filter(item => item !== key)
      : [...previous, key])
  }

  async function addSelected() {
    if (!selected.length || busy) return
    setBusy(true); setError('')
    try {
      await request(`/projects/${projectId}/comparisons`, json('POST', {
        pairs: selected.map(key => {
          const [tu_document_id, znp_document_id] = key.split('|')
          return {tu_document_id, znp_document_id}
        }),
      }))
      setSelected([])
      setFilter('all')
      await reload()
    } catch (e) {setError(e instanceof Error ? e.message : String(e))}
    finally {setBusy(false)}
  }

  async function runWaiting() {
    const ids = waiting.filter(pair => !runningPairs.has(pair.id)).map(pair => pair.id)
    if (!ids.length || busy || approved) return
    setBusy(true);setError('')
    try {
      const audits = await Promise.all(ids.map(id => request<{
        available:boolean;unclassified_count:number;tu_source_coverage?:{unclassified_count:number}|null
      }>(`${base}/${id}/source-coverage`)))
      if (audits.some(a => !a.available)) throw new Error('В одной из пар нет исходных фрагментов. Проверьте документы.')
      const unclassified = audits.reduce((sum,a) => sum+a.unclassified_count+(a.tu_source_coverage?.unclassified_count ?? 0),0)
      if (!window.confirm('Запустить '+(mode==='expert'?'экспертную (повышенный расход)':'стандартную')+' платную сверку '+ids.length+' пар?'+(unclassified ? ' Неклассифицированных фрагментов по парам: '+unclassified+'. Автоматические выводы могут быть ограничены.' : ''))) return
      await start({kind:ids.length === 1 ? 'comparison' : 'comparison_batch',
        pair_ids:ids,allow_incomplete_sources:unclassified > 0,
        comparison_mode:mode,use_matching_tools:mode==='expert' && tools,use_targeted_tools:tools})
    } catch (e) {setError(e instanceof Error ? e.message : String(e))}
    finally {setBusy(false)}
  }

  async function remove(pair: ComparisonPair) {
    if (busy || runningPairs.has(pair.id) || !window.confirm(
      `Удалить сверку «${pair.tu_filename} / ${pair.znp_filename}» и всю её историю запусков? Исходные документы останутся.`
    )) return
    setBusy(true);setError('')
    try {
      await request(`${base}/${pair.id}`, {method:'DELETE'})
      await reload()
    } catch (e) {setError(e instanceof Error ? e.message : String(e))}
    finally {setBusy(false)}
  }

  return <div className="comparisons-workspace">
    <div className="workspace-section-heading">
      <div><h2>Сверка ТУ и ЗнП</h2><p>Выберите документы в матрице. Откройте созданную пару, запустите сверку и проверьте её результат.</p></div>
      <Link to={`/projects/${projectId}/documents`} className="workspace-link">К документам</Link>
    </div>
    {error && <p className="error" role="alert">{error}</p>}
    {busy && <p role="status" className="workspace-progress">Сохраняем изменения…</p>}
    {(!tuDocs.length || !znpDocs.length) &&
      <section className="panel workspace-empty">
        <h3>Для сверки нужны ТУ и ЗнП</h3>
        <p>Загрузите хотя бы один документ каждого типа.</p>
        <Link to={`/projects/${projectId}/documents`} className="workspace-link">Перейти к документам</Link>
      </section>}
    <div className="workspace-summary" aria-label="Сводка сверок">
      <span><strong>{pairs.length}</strong> сверок</span>
      <span><strong>{pairs.reduce((total, pair) => total + pair.run_count, 0)}</strong> запусков</span>
      <span><strong>{waiting.length}</strong> ожидают</span>
      <span><strong>{unfinished.length}</strong> требуют дополнительной проверки</span>
      <span><strong>{toReview.length}</strong> на рассмотрении</span>
      <span><strong>{reviewed.length}</strong> рассмотрено</span>
    </div>

    {tuDocs.length > 0 && znpDocs.length > 0 &&
      <section className="panel">
          <p className="workspace-help">Строки — ТУ, столбцы — ЗнП. Отметьте новые пары и нажмите «Создать выбранные сверки». По созданной паре можно открыть запуск или результат.</p>
          <div className="workspace-matrix-scroll"><table className="workspace-matrix" style={{minWidth:Math.max(360,175+znpDocs.length*175)}}>
            <thead><tr><th>ТУ / ЗнП</th>{znpDocs.map(doc =>
              <th key={doc.id} title={doc.filename}>{doc.filename}</th>)}</tr></thead>
            <tbody>{tuDocs.map(tu => <tr key={tu.id}>
              <th title={tu.filename}>{tu.filename}</th>
              {znpDocs.map(znp => {
                const key = `${tu.id}|${znp.id}`
                const pair = existing.get(key)
                return <td key={znp.id}>
                  {pair ? <Link to={`${base}/${pair.id}${pair.status === 'incomplete' && pair.latest_attempt ? '?run='+pair.latest_attempt.id : ''}`} className={'workspace-matrix-cell '+pair.status}
                    title={`${tu.filename} / ${znp.filename}: ${statusLabels[pair.status]}`}>
                    <span>{pausedPairs.has(pair.id) ? 'На паузе' : runningPairs.has(pair.id) ? 'Выполняется' : pair.status === 'incomplete' ? 'Открыть материалы проверки' : pair.status === 'queued' ? 'Открыть и запустить' : pair.status === 'reviewed' ? 'Открыть решения' : 'Открыть результат'}</span>
                    {pair.status === 'incomplete' && <small>Требуется уточнение · только чтение</small>}
                    {pair.status !== 'incomplete' && pair.latest && !pair.latest.test_mode && <small>{pair.latest.assessment_counts ? `Обосновано ИИ: ${pair.latest.assessment_counts.substantiated} · Вероятное: ${pair.latest.assessment_counts.probable} · Частичное: ${pair.latest.assessment_counts.partial}` : 'Категории оценки недоступны'} · Решено инженером: {pair.latest.confirmed}</small>}
                  </Link> : <label className={'workspace-matrix-cell new '+(selected.includes(key) ? 'selected' : '')}>
                    <input type="checkbox" checked={selected.includes(key)} disabled={busy || approved}
                      onChange={() => toggle(key)} aria-label={`Добавить сверку ${tu.filename} и ${znp.filename}`}/>
                    <span>{selected.includes(key) ? 'Выбрано' : 'Добавить'}</span>
                  </label>}
                </td>
              })}
            </tr>)}</tbody>
          </table></div>
          <div className="workspace-footer">
            <span>Выбрано комбинаций: {selected.length}</span>
            <button disabled={!selected.length || busy || approved} onClick={addSelected}>
              Создать выбранные сверки
            </button>
          </div>
      </section>}
    {pairs.length > 0 && <details className="panel pilot-fold">
      <summary>Управление созданными сверками ({pairs.length})</summary>
      <p className="workspace-help">Поиск, история, пакетный запуск и удаление пар. Для обычной работы достаточно матрицы.</p>
      {!approved && waiting.length > 0 && <ComparisonModeControl projectId={projectId} mode={mode} onMode={setMode} tools={tools} onTools={setTools} disabled={busy}/>}
      {!approved && waiting.length > 0 && <button className="secondary" type="button" disabled={busy || waiting.every(pair => runningPairs.has(pair.id))} onClick={() => void runWaiting()}>Запустить ожидающие пары</button>}
      <div className="workspace-toolbar">
        <input type="search" aria-label="Поиск сверок" placeholder="Поиск по документам"
          value={search} onChange={e => setSearch(e.target.value)}/>
        <select aria-label="Фильтр сверок" value={filter} onChange={e => setFilter(e.target.value as typeof filter)}>
          <option value="all">Все статусы</option>
          <option value="queued">Ожидают запуска</option>
          <option value="incomplete">Материалы для проверки</option>
          <option value="ready">На рассмотрении</option>
          <option value="reviewed">Рассмотрено</option>
        </select>
      </div>
      <div className="workspace-table-scroll"><table className="workspace-table">
        <thead><tr><th>ТУ</th><th>ЗнП</th><th>Состояние</th><th>Запусков</th><th>Действия</th></tr></thead>
        <tbody>{visible.map(pair => <tr key={pair.id}>
          <td className="workspace-doc-name">{pair.tu_filename}</td><td className="workspace-doc-name">{pair.znp_filename}</td>
          <td>{pausedPairs.has(pair.id) ? 'На паузе' : runningPairs.has(pair.id) ? 'Выполняется' : statusLabels[pair.status]}</td><td>{pair.run_count}</td>
          <td><div className="workspace-row-actions"><Link to={`${base}/${pair.id}${pair.status === 'incomplete' && pair.latest_attempt ? '?run='+pair.latest_attempt.id : ''}`} className="workspace-link">Открыть</Link>
            {!approved && <button type="button" className="workspace-danger" disabled={busy || runningPairs.has(pair.id)} onClick={() => remove(pair)}>Удалить пару</button>}
          </div></td>
        </tr>)}</tbody>
      </table></div>
      {!visible.length && <p className="muted">Сверок по выбранному фильтру нет.</p>}
    </details>}
  </div>
}
