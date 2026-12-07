import {useEffect,useState} from 'react'
import {request} from '../api/client'
import type {Fragment} from '../api/client'
import type {AnalysisTrace} from './AnalysisQuality'

type Group = {label:string;documentId:string;ids:string[];expected:number}
function unresolved(coverage:AnalysisTrace['tu_source_coverage'],roles:Record<string,string>) {
  if (coverage?.remaining_unreviewed_fragment_ids) return coverage.remaining_unreviewed_fragment_ids
  // Older runs have no exact unresolved ID list. The model's saved role
  // decisions identify a subset, not structural hard-blocking exclusions.
  return (coverage?.unclassified_fragment_ids || []).filter(id => !['technical','metadata'].includes(roles[id]))
}

export function UnresolvedSources({trace,tuId,znpId}:{trace:AnalysisTrace;tuId:string;znpId:string}) {
  const [open,setOpen] = useState(false)
  const [fragments,setFragments] = useState<Record<string,Fragment[]>>({})
  const [error,setError] = useState('')
  const [loading,setLoading] = useState(false)
  const roles = trace.source_recovery?.roles || {}
  const tu = trace.tu_source_coverage, znp = trace.source_coverage
  const groups:Group[] = [
    {label:'Технические условия (ТУ)',documentId:tuId,ids:unresolved(tu,roles),expected:tu?.remaining_unreviewed_count ?? tu?.unclassified_count ?? 0},
    {label:'Задание на проектирование (ЗнП)',documentId:znpId,ids:unresolved(znp,roles),expected:znp?.remaining_unreviewed_count ?? znp?.unclassified_count ?? 0},
  ].filter(g => g.expected > 0)
  useEffect(() => {
    if (!open) return
    let alive = true
    setLoading(true);setError('');setFragments({})
    Promise.all(groups.filter(g=>g.ids.length).map(async g => {
      const rows = await request<Fragment[]>(`/documents/${g.documentId}/fragments`)
      const ids = new Set(g.ids)
      return [g.documentId,rows.filter(row=>ids.has(row.id))] as const
    })).then(result=>{if(alive)setFragments(Object.fromEntries(result))})
      .catch(e=>{if(alive)setError(e instanceof Error?e.message:String(e))})
      .finally(()=>{if(alive)setLoading(false)})
    return ()=>{alive=false}
  },[open,tuId,znpId,trace])
  if (!groups.length) return null
  return <details className="workspace-evidence-details pilot-unresolved" onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>Какие исходные фрагменты требуют уточнения ({groups.reduce((n,g)=>n+g.expected,0)})</summary>
    <p>Проверьте, содержат ли эти фрагменты технические условия, ограничения или только служебные сведения. Просмотр не меняет статус сверки.</p>
    {loading && <p className="muted">Загружаем исходный текст…</p>}
    {error && <p role="alert" className="error">{error}</p>}
    {groups.map(g=><section key={g.documentId}>
      <h4>{g.label} · {g.expected}</h4>
      {!loading && !error && (fragments[g.documentId]?.length || 0) < g.expected && <p className="muted">Не для всех блокировок сохранена точная привязка. Показаны доступные фрагменты; остальные требуют проверки исходного документа.</p>}
      {fragments[g.documentId]?.map(row=><div className="pilot-source" key={row.id}>
        {row.section_path && <small>{row.section_path}</small>}
        <p>{row.text}</p>
        <small>Фрагмент {row.id.slice(0,8)} · позиция {row.position}</small>
      </div>)}
    </section>)}
  </details>
}
