import { useEffect, useState } from 'react'
import { benchmarkRuns, benchmarkDetail, compareBenchmarkRuns, type BenchmarkSummary, type BenchmarkDetail, type BenchmarkComparison } from './api'
import { ErrorMessage } from '../components/ErrorMessage'
import { EmptyState } from '../components/EmptyState'

const format = (value: number | null, unit = '') => value == null ? '—' : `${value.toLocaleString('ru-RU', {maximumFractionDigits: 2})}${unit}`
const label = (run: BenchmarkSummary) => `${run.model_config.model} · ${run.git_sha.slice(0, 7)} · ${new Date(run.created_at).toLocaleString('ru-RU')}`
const mode = (run: BenchmarkSummary) => run.mode === 'live' ? 'Платный прогон' : 'Эталон (без модели)'

function Metrics({run}: {run: BenchmarkSummary}) {
  const scale = Math.max(run.latency.p95 ?? 0, run.latency.p50 ?? 0, 1)
  const metric = (title: string, value: number | null, unit: string, denominator: string, max: number) =>
    <div className="admin-health-card" key={title}>
      <h3>{title}</h3>
      <p className="admin-health-value">{format(value, unit)}</p>
      {value != null && <progress aria-label={title} value={value} max={max} style={{width: '100%'}}/>}
      <p>{denominator}</p>
    </div>
  return <>
    <div className="admin-health-grid">
      {metric('Task success', run.task_success.percent, '%', `${run.task_success.passed} / ${run.task_success.total} задач`, 100)}
      {metric('Tool calling', run.tool_calling.correct_percent, '%', `${run.tool_calling.successful_matching_calls} / ${run.tool_calling.requested_calls} вызовов`, 100)}
      {metric('Полнота вызовов', run.tool_calling.tool_accuracy_percent, '%', `${run.tool_calling.successful_matching_calls} / ${run.tool_calling.expected_calls} ожидаемых`, 100)}
      {metric('Latency p50', run.latency.p50, ' мс', `${run.latency.count} измерений`, scale)}
      {metric('Latency p95', run.latency.p95, ' мс', run.latency.warning || `${run.latency.count} измерений`, scale)}
    </div>
  </>
}

export function AdminBenchmarksPlaceholder() {
  const [runs, setRuns] = useState<BenchmarkSummary[] | null>(null)
  const [nextOffset, setNextOffset] = useState<number | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [reload, setReload] = useState(0)
  const [offset, setOffset] = useState(0)
  const [selected, setSelected] = useState('')
  const [baseline, setBaseline] = useState('')
  const [detail, setDetail] = useState<BenchmarkDetail | null>(null)
  const [comparison, setComparison] = useState<BenchmarkComparison | null>(null)
  useEffect(() => {
    const controller = new AbortController()
    setRuns(null); setError(null); setSelected(''); setBaseline('')
    benchmarkRuns(offset, controller.signal).then(result => {
      if (controller.signal.aborted) return
      setRuns(result.items); setNextOffset(result.next_offset)
      setSelected(result.items[0]?.id ?? '')
    }).catch(e => { if (!controller.signal.aborted) setError(e) })
    return () => controller.abort()
  }, [offset, reload])
  useEffect(() => {
    const controller = new AbortController()
    setDetail(null)
    if (selected) benchmarkDetail(selected, controller.signal).then(d => {
      if (!controller.signal.aborted) setDetail(d)
    }).catch(e => { if (!controller.signal.aborted) setError(e) })
    return () => controller.abort()
  }, [selected])
  useEffect(() => {
    const controller = new AbortController()
    setComparison(null)
    if (selected && baseline && selected !== baseline) compareBenchmarkRuns(baseline, selected, controller.signal)
      .then(c => {if (!controller.signal.aborted) setComparison(c)})
      .catch(e => {if (!controller.signal.aborted) setError(e)})
    return () => controller.abort()
  }, [selected, baseline])
  const run = runs?.find(r => r.id === selected)
  if (error) return <ErrorMessage error={error} onRetry={() => setReload(n => n + 1)}/>
  if (!runs) return <p role="status">Загрузка бенчмарков…</p>
  if (!runs.length) return <EmptyState title="Бенчмарки" description="Нет сохранённых прогонов."/>
  return <section>
    <div className="workspace-section-heading"><div><h2>Бенчмарки</h2><p>Синтетические сценарии Targeted. Эталонные и платные прогоны не сравниваются.</p></div>
      <button className="secondary" onClick={() => setReload(n => n + 1)}>Обновить</button>
    </div>
    <div style={{overflowX: 'auto'}}>
      <table><thead><tr>{['Прогон', 'Тип', 'Набор', 'Task success', 'Tool calling', 'p50, мс', 'p95, мс'].map(h => <th key={h}>{h}</th>)}</tr></thead>
        <tbody>{runs.map(r => <tr key={r.id}>
          <td><button className="secondary" aria-pressed={selected === r.id} onClick={() => setSelected(r.id)}>{label(r)}</button></td>
          <td>{mode(r)}</td><td>{r.split} · {r.case_count}</td><td>{format(r.task_success.percent, '%')}</td>
          <td>{format(r.tool_calling.correct_percent, '%')}</td><td>{format(r.latency.p50)}</td><td>{format(r.latency.p95)}</td>
        </tr>)}</tbody>
      </table>
    </div>
    <div style={{display:'flex', gap: 8, marginBlock: 12}}>
      <button className="secondary" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 50))}>Назад</button>
      <button className="secondary" disabled={nextOffset == null} onClick={() => nextOffset != null && setOffset(nextOffset)}>Далее</button>
    </div>
    {run && <>
      <h3>{label(run)}</h3>
      <p>{mode(run)} · {run.dataset_id} · SHA датасета {run.dataset_sha256.slice(0, 12)} · {run.repeats} повторов · {run.latency.scope === 'local_reference' ? 'локальная задержка' : 'сквозная задержка'}</p>
      <Metrics run={run}/>
      <div style={{marginBlock: 16}}>
        <label>Сравнить с базовым прогоном{' '}
          <select value={baseline} onChange={e => setBaseline(e.target.value)}>
            <option value="">Не выбран</option>
            {runs.filter(r => r.id !== selected).map(r => <option key={r.id} value={r.id}>{label(r)}</option>)}
          </select>
        </label>
        {comparison && (comparison.compatible ? <div className="admin-health-grid">
          {Object.entries(comparison.delta).map(([key, value]) => <div className="admin-health-card" key={key}>
            <h3>{{task_success_pp:'Task success, п.п.',tool_calling_pp:'Tool calling, п.п.',tool_accuracy_pp:'Полнота, п.п.',p50_ms:'p50, мс',p95_ms:'p95, мс'}[key] || key}</h3>
            <p>{value != null && value > 0 ? '+' : ''}{format(value)}</p>
          </div>)}
        </div> : <p role="status">Прогоны несовместимы: различаются набор, режим или условия измерения.</p>)}
      </div>
      {detail && <div style={{overflowX:'auto'}}><h3>Сценарии</h3><table>
        <thead><tr>{['ID', 'Категория', 'Повтор', 'Результат', 'Latency, мс'].map(h => <th key={h}>{h}</th>)}</tr></thead>
        <tbody>{detail.cases.map(c => <tr key={`${c.case_id}:${c.repeat}`}><td>{c.case_id}</td><td>{c.category}</td><td>{c.repeat}</td><td>{c.task_success ? 'Успешно' : c.error || 'Не пройден'}</td><td>{format(c.latency_ms)}</td></tr>)}</tbody>
      </table></div>}
    </>}
  </section>
}
