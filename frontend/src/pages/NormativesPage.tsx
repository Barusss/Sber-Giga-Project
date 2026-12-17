import { useCallback, useEffect, useRef, useState } from 'react'
import {Link, useSearchParams} from 'react-router-dom'
import { Normative, Project, Document, json, request } from '../api/client'
import {EmptyState} from '../components/EmptyState'
import {ErrorMessage} from '../components/ErrorMessage'
import {mergeQuery, type QueryUpdates} from '../components/queryParams'
import {Skeleton} from '../components/Skeleton'
import {useOptionalOperations} from '../operations/OperationsPanel'
import {NormativeStepper} from './NormativeStepper'
import {normativeStep} from './normativeProgress'

type CheckedStandard = {
  code: string
  reference_kind: string
  status: string
  registry_status: string | null
  replacement: string | null
  source_url: string | null
  checked_at: string | null
  pages: number[]
  reason: string | null
  source: string | null
  registry_kind?: 'gost' | 'sp' | null
  official_reason?: string | null
}

type SingleCheck = {
  code: string
  status: string
  registry_status: string | null
  checked_at: string | null
  reason: string | null
}

type VerificationReport = {
  document_id: string
  total: number
  active: number
  obsolete: number
  unknown: number
  findings_created: number
  findings_already_existing: number
  checked: CheckedStandard[]
}

type VerificationBatch = VerificationReport & {
  document_total: number
  offset: number
  next_offset: number | null
}

type DocumentReferences = {
  document_id: string
  codes: string[]
  official_codes: string[]
}

type VerificationProgress = {
  checked: number
  total: number
}

const CHECK_BATCH_SIZE = 5

export function NormativesPage({projectId}: {projectId?: string} = {}) {
  const operationContext = useOptionalOperations()
  const operations = operationContext?.operations ?? []
  const [searchParams, setSearchParams] = useSearchParams()
  const search = searchParams.get('q') ?? ''
  const rawStatus = searchParams.get('status')
  const statusFilter = rawStatus === 'active' || rawStatus === 'obsolete' || rawStatus === 'unknown'
    ? rawStatus : ''
  const [items, setItems] = useState<Normative[]>([])
  
  const [editId, setEditId] = useState<string | null>(null)
  const [manualOpen, setManualOpen] = useState(false)
  const [code, setCode] = useState('')
  const [title, setTitle] = useState('')
  const [status, setStatus] = useState<'active' | 'obsolete' | 'unknown'>('unknown')
  const [replacement, setReplacement] = useState('')
  const [sourceUrl, setSourceUrl] = useState('')
  const [error, setError] = useState('')
  const [registryError, setRegistryError] = useState<unknown>(null)
  const [registryLoading, setRegistryLoading] = useState(true)
  const [singleChecks, setSingleChecks] = useState<Record<string, SingleCheck>>({})
  const [singleBusy, setSingleBusy] = useState<string | null>(null)

  const [projects, setProjects] = useState<Project[]>([])
  const [documents, setDocuments] = useState<Document[]>([])
  const [selectedProjectId, setSelectedProjectId] = useState(projectId ?? '')
  const [selectedDocId, setSelectedDocId] = useState('')
  
  const [isExtracting, setIsExtracting] = useState(false)
  const [isChecking, setIsChecking] = useState(false)
  const [report, setReport] = useState<VerificationReport | null>(null)
  const [checkProgress, setCheckProgress] = useState<VerificationProgress | null>(null)
  const [references, setReferences] = useState<DocumentReferences | null>(null)
  const [referenceError, setReferenceError] = useState('')
  const [referenceRevision, setReferenceRevision] = useState(0)
  const checkResume = useRef<{docId: string, offset: number, report: VerificationReport, refresh: boolean} | null>(null)
  const checkController = useRef<AbortController | null>(null)
  const seenFinished = useRef(new Set<string>())

  useEffect(() => {
    return () => checkController.current?.abort()
  }, [])

  function updateQuery(updates: QueryUpdates) {
    setSearchParams(mergeQuery(searchParams, updates), {replace: true})
  }

  useEffect(() => {
    checkResume.current = null
    setCheckProgress(null)
    setReport(null)
  }, [selectedDocId])

  const loadNormatives = useCallback(() => {
    const params = new URLSearchParams()
    if (search) params.append('search', search)
    if (statusFilter) params.append('status', statusFilter)
    setRegistryError(null)
    setRegistryLoading(true)
    return request<Normative[]>(`/normatives?${params.toString()}`)
      .then(setItems)
      .catch(e => setRegistryError(e))
      .finally(() => setRegistryLoading(false))
  }, [search, statusFilter])

  useEffect(() => {
    if (!projectId) request<Project[]>('/projects').then(setProjects).catch(e => setError(e.message))
  }, [projectId])

  useEffect(() => {
    if (projectId) setSelectedProjectId(projectId)
  }, [projectId])

  useEffect(() => { void loadNormatives() }, [loadNormatives])

  useEffect(() => {
    if (selectedProjectId) {
      request<Document[]>(`/projects/${selectedProjectId}/documents`)
        .then(setDocuments)
        .catch(() => setDocuments([]))
      setSelectedDocId('')
      setReport(null)
      setCheckProgress(null)
    } else {
      setDocuments([])
    }
  }, [selectedProjectId])

  const liveExtract = operations.find(job => job.kind === 'normative_extract' &&
    job.project_id === selectedProjectId && job.document_id === selectedDocId && (job.status === 'queued' || job.status === 'running'))
  const liveCheck = operations.find(job => job.kind === 'normative_check' &&
    job.project_id === selectedProjectId && job.document_id === selectedDocId && (job.status === 'queued' || job.status === 'running'))
  const extracting = isExtracting || !!liveExtract
  const checking = isChecking || !!liveCheck
  const currentReferences = references?.document_id === selectedDocId && !extracting ? references : null
  const canCheckDocument = !!currentReferences?.codes.length
  const step = normativeStep({selectedDocId, extracting, checking, references: currentReferences, report})

  useEffect(() => {
    setReferences(null)
    setReferenceError('')
    if (!selectedDocId || extracting) return
    const controller = new AbortController()
    request<DocumentReferences>(`/documents/${selectedDocId}/normative-references`, {signal: controller.signal})
      .then(result => {
        if (!controller.signal.aborted && result.document_id === selectedDocId) setReferences(result)
      })
      .catch(e => {
        if (!controller.signal.aborted) setReferenceError(e instanceof Error ? e.message : String(e))
      })
    return () => controller.abort()
  }, [selectedDocId, extracting, referenceRevision])

  useEffect(() => {
    if (!operationContext || !selectedProjectId) return
    const latest = operations.find(job => job.project_id === selectedProjectId &&
      (job.kind === 'normative_check' || job.kind === 'normative_extract') && job.document_id)
    if (!selectedDocId && latest?.document_id) {
      setSelectedDocId(latest.document_id)
      return
    }
    const verification = operations.find(job =>
      job.kind === 'normative_check' && job.project_id === selectedProjectId &&
      job.document_id === selectedDocId)
    if (verification?.result) {
      const saved = verification.result as VerificationReport
      if (Array.isArray(saved.checked) && typeof saved.total === 'number') {
        setReport(saved)
        setCheckProgress({
          checked: verification.progress_current ?? saved.total,
          total: verification.progress_total ?? saved.total,
        })
      }
    }
    for (const job of operations) {
      if (!seenFinished.current.has(job.id) && job.project_id === selectedProjectId &&
          job.status === 'completed' &&
          (job.kind === 'normative_extract' || job.kind === 'normative_check')) {
        seenFinished.current.add(job.id)
        loadNormatives()
        if (job.kind === 'normative_extract') {
          if (job.document_id === selectedDocId) setReferenceRevision(n=>n+1)
          request<Document[]>(`/projects/${selectedProjectId}/documents`)
            .then(setDocuments).catch(() => undefined)
        }
      }
    }
  }, [operations, selectedDocId, selectedProjectId, operationContext])

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault()
    setError('')
    try {
      if (editId) {
        await request(`/normatives/${editId}`, json('PATCH', { 
          title, 
          status, 
          replacement: replacement || null, 
          source_url: sourceUrl || null 
        }))
        setEditId(null)
      } else {
        await request('/normatives', json('POST', { 
          code, 
          title, 
          status, 
          replacement: replacement || null, 
          source_url: sourceUrl || null 
        }))
      }
      setCode('')
      setTitle('')
      setReplacement('')
      setSourceUrl('')
      setStatus('unknown')
      loadNormatives()
    } catch (e: any) {
      setError(e.message || 'Ошибка сохранения')
    }
  }

  function startEdit(item: Normative) {
    setEditId(item.id)
    setManualOpen(true)
    setCode(item.code)
    setTitle(item.title)
    setStatus(item.status)
    setReplacement(item.replacement || '')
    setSourceUrl(item.source_url || '')
    document.getElementById('normative-editor')?.scrollIntoView({behavior: 'smooth', block: 'start'})
  }

  async function handleDelete(id: string, normCode: string) {
    if (!confirm(`Удалить норматив ${normCode}?`)) return
    try {
      await request(`/normatives/${id}`, { method: 'DELETE' })
      loadNormatives()
    } catch (e: any) {
      alert(e.message || 'Не удалось удалить')
    }
  }

  async function handleExtract() {
    if (!selectedDocId) return
    if (operationContext) {
      setIsExtracting(true)
      setError('')
      try {
        await operationContext.start({kind:'normative_extract', document_id:selectedDocId})
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e))
      } finally {
        setIsExtracting(false)
      }
      return
    }
    setIsExtracting(true)
    setError('')
    setReport(null)
    setCheckProgress(null)
    // Re-extraction may change the set of codes, so old offsets cannot resume.
    checkResume.current = null
    try {
      await request(`/documents/${selectedDocId}/extract-facts`, json('POST', {}))
      setReferenceRevision(n=>n+1)
      alert('Ссылки извлечены! Теперь можно проверить актуальность.')
    } catch (e: any) {
      setError(e.message || 'Ошибка при извлечении')
    } finally {
      setIsExtracting(false)
    }
  }

  async function handleCheck(refresh = false) {
    if (!selectedDocId || checking || extracting || !canCheckDocument) return
    if (operationContext) {
      setIsChecking(true)
      setError('')
      try {
        await operationContext.start({kind:'normative_check', document_id:selectedDocId, refresh})
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e))
      } finally {
        setIsChecking(false)
      }
      return
    }
    const docId = selectedDocId
    const previous = checkResume.current?.docId === docId && checkResume.current.refresh === refresh ? checkResume.current : null
    let offset = previous?.offset ?? 0
    let aggregate: VerificationReport = previous?.report ?? {
      document_id: docId,
      total: 0,
      active: 0,
      obsolete: 0,
      unknown: 0,
      findings_created: 0,
      findings_already_existing: 0,
      checked: []
    }
    const controller = new AbortController()
    checkController.current = controller
    setIsChecking(true)
    setError('')
    if (!previous) {
      setReport(null)
      setCheckProgress(null)
    }
    try {
      while (true) {
        const batch = await request<VerificationBatch>(
          `/documents/${docId}/check-normatives?offset=${offset}&limit=${CHECK_BATCH_SIZE}&refresh=${refresh}`,
          {method: 'POST', signal: controller.signal}
        )
        // Never silently skip, repeat or miscount codes when the API contract changes.
        if (
          batch.document_id !== docId || batch.offset !== offset ||
          batch.total !== batch.checked.length ||
          !Number.isInteger(batch.document_total) ||
          batch.document_total < offset + batch.checked.length ||
          (batch.next_offset !== null &&
            (batch.next_offset !== offset + batch.checked.length ||
             batch.next_offset <= offset || batch.next_offset >= batch.document_total))
        ) {
          throw new Error('Некорректный ответ проверки. Частичные результаты сохранены.')
        }
        aggregate = {
          document_id: docId,
          total: aggregate.total + batch.total,
          active: aggregate.active + batch.active,
          obsolete: aggregate.obsolete + batch.obsolete,
          unknown: aggregate.unknown + batch.unknown,
          findings_created: aggregate.findings_created + batch.findings_created,
          findings_already_existing:
            aggregate.findings_already_existing + batch.findings_already_existing,
          checked: [...aggregate.checked, ...batch.checked]
        }
        setReport(aggregate)
        setCheckProgress({checked: aggregate.total, total: batch.document_total})
        if (batch.next_offset === null) {
          if (aggregate.total !== batch.document_total) {
            throw new Error('Количество проверенных нормативов не совпадает с документом.')
          }
          checkResume.current = null
          loadNormatives()
          break
        }
        offset = batch.next_offset
        checkResume.current = {docId, offset, report: aggregate, refresh}
      }
    } catch (error) {
      const stopped = controller.signal.aborted
      const message = stopped
        ? 'Проверка остановлена.'
        : error instanceof Error ? error.message : 'Ошибка при проверке'
      setError(
        aggregate.total > 0
          ? `${message} Проверено ${aggregate.total} нормативов. Нажмите «Продолжить проверку», чтобы обработать оставшиеся.`
          : message
      )
      loadNormatives()
    } finally {
      if (checkController.current === controller) checkController.current = null
      setIsChecking(false)
    }
  }

  async function handleSingleCheck(value: string) {
    if (singleBusy || checking || extracting) return
    setSingleBusy(value)
    setError('')
    try {
      const result = await request<SingleCheck>(
        '/normatives/check-code?' + new URLSearchParams({code: value}), {method: 'POST'}
      )
      setSingleChecks(previous => ({...previous, [value]: result}))
      loadNormatives()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setSingleBusy(null)
    }
  }

  const reasonLabel = (reason?: string | null) => {
    if (reason === 'registry_rate_limited') return 'Росстандарт ограничил частоту запросов. Повторите позже.'
    if (reason === 'registry_access_denied') return 'Росстандарт отказал в доступе. Запросы временно остановлены.'
    if (reason === 'registry_temporarily_unavailable') return 'Росстандарт временно недоступен.'
    if (reason === 'registry_network_unavailable') return 'Не удалось установить связь с Росстандартом.'
    if (reason === 'unsupported_or_incomplete_designation') return 'Нет поддерживаемого полного обозначения.'
    if (reason === 'exact_official_card_not_found') return 'Точная карточка не найдена.'
    return reason ? 'Официальное подтверждение не получено.' : ''
  }

  const singleCheckControl = (value: string, label: string) => {
    const result = singleChecks[value]
    return <div>
      <button type="button" className="secondary" disabled={!!singleBusy || checking || extracting}
        onClick={() => handleSingleCheck(value)}>{singleBusy === value ? 'Проверяем…' : label}</button>
      {result && <small style={{display:'block'}} role="status">
        {result.status === 'unknown' ? 'Актуальность не подтверждена. ' :
          (result.registry_status || statusLabel(result.status)) + '. '}
        {result.checked_at ? new Date(result.checked_at).toLocaleDateString('ru-RU') + '. ' : ''}
        {reasonLabel(result.reason)}
      </small>}
    </div>
  }

  const sourceLabel = (value: string | null, reason: string | null) => {
    if (reason === 'refresh_failed_local_fallback') return 'Сохранённые данные (Росстандарт недоступен)'
    if (value === 'rosstandart') return 'Росстандарт'
    if (value === 'local') return 'Сохранённый реестр'
    return 'Не подтверждено'
  }

  const statusLabel = (value: string) => {
    if (value === 'active') return 'Действует'
    if (value === 'obsolete') return 'Не действует / заменён'
    return 'Не подтверждено'
  }

  return (
    <div className="normatives-workspace">
      <header className="page-heading">
        <h1>{projectId ? 'Нормативные ссылки' : 'ГОСТ, СП и НТД'}</h1>
        <p className="muted">Извлечение ссылок на ГОСТ, СП и НТД и проверка по сохранённому реестру с возможностью
          обновления из Росстандарта. Источник и дата официального подтверждения показываются отдельно. Самостоятельные IEC/EN не входят в статистику этого реестра.</p>
      </header>

      {/* СЕКЦИЯ АНАЛИЗА ДОКУМЕНТА */}
      <section className="panel stack normative-analysis">
        <div className="panel-heading">
          <h2>Анализ нормативных ссылок</h2>
        </div>
        
        <div className="normative-chooser">
          {!projectId && <label>Проект
          <select
            value={selectedProjectId}
            onChange={e => setSelectedProjectId(e.target.value)}
            disabled={extracting || checking}
          >
            <option value="">Выберите проект...</option>
            {projects.map(p => (
              <option key={p.id} value={p.id}>{p.name}</option>
            ))}
          </select></label>}
          <label>Документ
          <select 
            value={selectedDocId} 
            onChange={e => setSelectedDocId(e.target.value)} 
            disabled={!selectedProjectId || extracting || checking}
          >
            <option value="">Выберите документ...</option>
            {documents.map(d => (
              <option key={d.id} value={d.id}>{d.filename}</option>
            ))}
          </select></label>
        </div>

        <NormativeStepper step={step} progress={checkProgress}/>
        <div className="normative-actions">
          <button 
            onClick={handleExtract} 
            disabled={extracting || checking || !!singleBusy || !selectedDocId} 
            className="secondary"
          >
            {extracting ? 'Извлекаем...' : '1. Извлечь нормативные ссылки'}
          </button>
        </div>
        {selectedDocId && <div className="workspace-analysis-note">
          <strong>Нормативы выбранного файла</strong>
          <p>{documents.find(d => d.id === selectedDocId)?.filename || 'Выбранный документ'}</p>
          {referenceError ? <p role="alert">Не удалось загрузить список: {referenceError}. <button type="button" className="secondary" onClick={()=>setReferenceRevision(n=>n+1)}>Повторить загрузку списка</button></p> :
            extracting ? <p>Извлекаем нормативные ссылки…</p> :
            !currentReferences ? <p>Загружаем сохранённые ссылки…</p> :
            !currentReferences.codes.length ? <p>Сохранённых нормативных ссылок пока нет. Сначала выполните шаг 1.</p> :
            <>
              <p>Найдено уникальных обозначений: <strong>{currentReferences.codes.length}</strong>. Поддерживаются Росстандартом: <strong>{currentReferences.official_codes.length}</strong>.</p>
              {currentReferences.official_codes.length < currentReferences.codes.length && <p>Для остальных обозначений официальный запрос не отправляется: они требуют отдельного уточнения.</p>}
              <div className="normative-actions">
                <button type="button" onClick={()=>handleCheck(true)}
                  disabled={checking || extracting || !!singleBusy || !currentReferences.official_codes.length}>
                  {checking ? 'Проверяем…' : checkResume.current?.docId === selectedDocId && checkResume.current.refresh
                    ? 'Продолжить проверку через Росстандарт'
                    : 'Проверить найденные нормативы через Росстандарт ('+currentReferences.official_codes.length+')'}
                </button>
                <button type="button" className="secondary" onClick={()=>handleCheck(false)}
                  disabled={checking || extracting || !!singleBusy || !canCheckDocument}>
                  {checkResume.current?.docId === selectedDocId && !checkResume.current.refresh
                    ? 'Продолжить проверку' : 'Проверить по сохранённому реестру'}
                </button>
              </div>
              <p className="muted">Запросы отправляются только по обозначениям из этого файла. Остальные записи реестра не обновляются. При проверке по сохранённому реестру новые или неизвестные обозначения также запрашиваются в Росстандарте.</p>
              <details className="workspace-evidence-details">
                <summary>Посмотреть, какие нормативы будут проверены ({currentReferences.codes.length})</summary>
                <div className="normative-table-wrap"><table>
                  <thead><tr><th>Обозначение из файла</th><th>Официальная проверка</th></tr></thead>
                  <tbody>{currentReferences.codes.map(value => <tr key={value}>
                    <td>{value}</td><td>{currentReferences.official_codes.includes(value)?'Росстандарт':'Не поддерживается / неполное обозначение'}</td>
                  </tr>)}</tbody>
                </table></div>
              </details>
            </>}
        </div>}
        {checking && (
          <button type="button" className="secondary"
            onClick={() => liveCheck && operationContext
              ? void operationContext.cancel(liveCheck.id)
              : checkController.current?.abort()}>
            Остановить после текущей порции
          </button>
        )}

        {checkProgress && (
          <div className="normative-progress" role="status" aria-live="polite">
            <div className="normative-progress-top">
              <span>{checking ? 'Проверка нормативов' :
                checkProgress.checked === checkProgress.total ? 'Все нормативы обработаны' : 'Частичный результат'}</span>
              <strong>{checkProgress.checked} из {checkProgress.total}</strong>
            </div>
            <div className="normative-progress-bar" role="progressbar"
              aria-label="Проверенные нормативы" aria-valuemin={0}
              aria-valuemax={checkProgress.total} aria-valuenow={checkProgress.checked}>
              <span style={{width: (checkProgress.total ?
                (checkProgress.checked / checkProgress.total) * 100 : 100) + '%'}}/>
            </div>
            {!isChecking && checkProgress.checked < checkProgress.total &&
              <p className="normative-note">Проверенная часть сохранена, оставшиеся нормативы можно обработать позже.</p>}
          </div>
        )}

        {projectId && error && <p className="error" role="alert">{error}</p>}
        {projectId && !report && !checking && <p className="muted">Результат проверки для текущего выбора здесь ещё не открыт. Сохранённые замечания доступны в итоговом отчёте.</p>}
        {report && (
          <div>
            <div className="normative-metrics" aria-label="Сводка проверки">
              <div className="stat-card"><span>ПРОВЕРЕНО</span><strong>{report.total}</strong></div>
              <div className="stat-card"><span>ДЕЙСТВУЕТ</span><strong>{report.active}</strong></div>
              <div className="stat-card"><span>НЕ ДЕЙСТВУЕТ</span><strong>{report.obsolete}</strong></div>
              <div className="stat-card"><span>НЕ ПОДТВЕРЖДЕНО</span><strong>{report.unknown}</strong></div>
            </div>
            <div className="normative-table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Стандарт</th>
                    <th>Тип</th>
                    <th>Статус</th>
                    <th>Замена</th>
                    <th>Стр.</th>
                    <th>Источник</th>
                  </tr>
                </thead>
                <tbody>
                  {report.checked.map(item => (
                    <tr key={item.code} className={'normative-row-' + item.status}>
                      <td><strong>{item.code}</strong></td>
                      <td>{item.reference_kind === 'informative' ? 'Справочная' : 'Нормативная'}</td>
                      <td><span className={'normative-status ' + item.status}>
                        {item.source === 'local' && 'Последний известный: '}
                        {item.registry_status || statusLabel(item.status)}</span></td>
                      <td>{item.replacement || '—'}
                        {item.replacement && singleCheckControl(item.replacement, 'Проверить замену')}
                      </td>
                      <td>{documents.find(document => document.id === selectedDocId)?.pagination_kind === 'physical'
                        ? item.pages.join(', ') || '—' : 'не определена'}</td>
                      <td>
                        {item.source_url ? (
                          <a href={item.source_url} target="_blank" rel="noopener noreferrer">
                            {sourceLabel(item.source, item.reason)}
                          </a>
                        ) : sourceLabel(item.source, item.reason)}
                        <small style={{display: 'block'}}>
                          {item.checked_at
                            ? `Официально подтверждено: ${new Date(item.checked_at).toLocaleDateString('ru-RU')}`
                            : 'Дата официального подтверждения не указана'}
                        </small>
                        {item.official_reason && <small style={{display:'block'}}>{reasonLabel(item.official_reason)}</small>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            
            <p className="normative-note">
              Новых замечаний: {report.findings_created}. Замечания с цитатами доступны
              в экспертном отчёте. Статусы из сохранённого реестра — последние известные, не подтверждение на сегодня. Проверка замены обновляет только выбранное обозначение, не меняет исходный документ и предыдущие результаты сверки. Для новой официальной проверки используйте «Проверить найденные нормативы через Росстандарт» в списке выбранного файла.
            </p>
          </div>
        )}
      </section>

      {projectId && <div className="workspace-next-action">
        <div><strong>Следующий шаг — итоговый отчёт</strong><p>Просмотрите решения по ТУ и ЗнП и замечания по нормативам.</p></div>
        <Link className="workspace-link" to={`/projects/${projectId}/report`}>Открыть отчёт →</Link>
        <Link className="workspace-link" to="/normatives">Общий реестр НТД</Link>
      </div>}
      {!projectId && <>
      <details id="normative-editor" className="panel stack normative-manual"
        open={manualOpen} onToggle={event => setManualOpen(event.currentTarget.open)}>
        <summary onClick={() => setManualOpen(open => !open)}>
          {editId ? 'Редактирование норматива' : 'Добавить норматив вручную'}
        </summary>
        
        <form onSubmit={handleSubmit} className="normative-edit-form">
          <label>Обозначение
            <input value={code} onChange={e => setCode(e.target.value)}
              placeholder="Например, ГОСТ 32144-2013 или СП 48.13330.2019" required disabled={!!editId}/>
          </label>
          <label>Наименование
            <input value={title} onChange={e => setTitle(e.target.value)}
              placeholder="Название документа" required/>
          </label>
          <label>Сохранённый статус
            <select value={status} onChange={e => setStatus(e.target.value as Normative['status'])}>
              <option value="unknown">Не подтверждено</option>
              <option value="active">Действует (справочно)</option>
              <option value="obsolete">Не действует (справочно)</option>
            </select>
          </label>
          <label>Заменяющий норматив
            <input value={replacement} onChange={e => setReplacement(e.target.value)}
              placeholder="Необязательно"/>
          </label>
          <label className="full-width">Ссылка на карточку
            <input value={sourceUrl} onChange={e => setSourceUrl(e.target.value)}
              type="url" placeholder="https://protect.gost.ru/…"/>
          </label>
          <div className="normative-actions full-width">
            <button type="submit">{editId ? 'Сохранить изменения' : 'Добавить'}</button>
            {editId && <button type="button" className="secondary" onClick={() => {
              setEditId(null)
              setCode('')
              setTitle('')
              setStatus('unknown')
              setReplacement('')
              setSourceUrl('')
            }}>Отмена</button>}
          </div>
        </form>
      </details>
      
      {error && <p className="error" role="alert">{error}</p>}
      
      {/* ТАБЛИЦА РЕЕСТРА */}
      <section className="panel" aria-busy={registryLoading}>
        <div className="normative-registry-head">
          <div>
            <h2>Сохранённый реестр</h2>
            <p className="muted">Общий список сохранённых нормативов. Проверка отдельной записи здесь не запускает проверку других записей.</p>
          </div>
          <div className="normative-registry-search">
            <label>Поиск
            <input 
              value={search} 
              onChange={e => updateQuery({q: e.target.value})} 
              placeholder="Поиск по коду или названию..." 
            /></label>
            <label>Статус
            <select 
              value={statusFilter} 
              onChange={e => updateQuery({status: e.target.value || null})} 
              
            >
              <option value="">Все статусы</option>
              <option value="active">Действует</option>
              <option value="obsolete">Устарел</option>
              <option value="unknown">Неизвестно</option>
            </select></label>
          </div>
        </div>
        {registryError != null && <ErrorMessage error={registryError}
          onRetry={() => { void loadNormatives() }}/>}
        {!items.length && registryError == null && registryLoading && (
          <Skeleton rows={4} columns={6} label="Загружаем сохранённый реестр…" />
        )}
        
        {items.length > 0 && (
        <div className="normative-table-wrap">
        <table>
          <thead>
            <tr>
              <th>Норматив</th>
              <th>Название</th>
              <th>Статус</th>
              <th>Замена</th>
              <th>Официальное подтверждение</th>
              <th>Действия</th>
            </tr>
          </thead>
          <tbody>
            {items.map(i => (
              <tr key={i.id}>
                <td>{i.code}</td>
                <td>{i.title}</td>
                <td><span className={'normative-status ' + i.status}>{statusLabel(i.status)}</span></td>
                <td>{i.replacement ?? '—'}{i.replacement && singleCheckControl(i.replacement, 'Проверить замену')}</td>
                <td>
                  {i.checked_at && i.registry_status
                    ? <><strong>{i.registry_status}</strong><small style={{display:'block'}}>
                        Росстандарт · {new Date(i.checked_at).toLocaleDateString('ru-RU')}</small></>
                    : <span className="muted">Только справочная запись</span>}
                </td>
                <td><div className="normative-mini-buttons">
                  {singleCheckControl(i.code, 'Проверить')}
                  <button type="button"
                    onClick={() => startEdit(i)} 
                    className="secondary"
                  >
                    Изменить
                  </button>
                  <button type="button"
                    onClick={() => handleDelete(i.id, i.code)} 
                    className="delete-action"
                  >
                    Удалить
                  </button>
                </div></td>
              </tr>
            ))}
          </tbody>
        </table></div>
        )}
        
        {!items.length && registryError == null && !registryLoading && (
          (search.trim() || statusFilter) ? (
            <EmptyState
              headingLevel={3}
              title="Нормативы по текущему фильтру не найдены"
              description="Измените поисковый запрос или выберите другой статус."
              action={<button type="button" className="secondary"
                onClick={() => updateQuery({q: null, status: null})}>Сбросить фильтры</button>}
            />
          ) : (
            <EmptyState
              headingLevel={3}
              title="Реестр пока пуст"
              description="Добавьте норматив вручную или извлеките ссылки из документа."
            />
          )
        )}
      </section>
      </>}
    </div>
  )
}
