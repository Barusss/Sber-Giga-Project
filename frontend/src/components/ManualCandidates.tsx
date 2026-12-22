import type {RequirementCheckItem} from '../api/client'
import {SourceText,SourceCompare} from './SourceViewer'
import {compact,manualCandidateSummary,savedManualCandidates,needsEngineerDecision} from './requirementProblem'

export function ManualCandidates({item,tuId,znpId,initialOpen=false}:{item:RequirementCheckItem;tuId?:string;znpId?:string;initialOpen?:boolean}) {
  const candidates=savedManualCandidates(item)
  const {shown,total}=manualCandidateSummary(item)
  if(!shown||!needsEngineerDecision(item))return null
  const tu={documentId:tuId,fragmentId:item.requirement.fragment_id,sources:item.requirement.sources,quote:item.requirement.text}
  return <details className="outcome-more workspace-evidence-details" open={initialOpen}>
    <summary>Положения ЗнП для ручной проверки ({shown} из {total})</summary>
    <p className="muted">Поиск предложил эти фрагменты для сравнения с ТУ. Они ещё не подтверждают соответствие. Откройте оригиналы и проверьте смысл и применимость.</p>
    {candidates.map(c=>{
      const znp={documentId:znpId,fragmentId:c.fragment_id,sources:c.sources,quote:c.text}
      return <div key={c.atom_id} className="outcome-condition">
        <div className="pilot-line"><strong>ЗнП {c.clause_number}</strong><span className="workspace-status assessment-candidates">Поисковый кандидат</span></div>
        <p><SourceText target={znp}>{compact(c.text,350)}</SourceText></p>
        <SourceCompare tu={tu} znp={znp}/>
      </div>
    })}
  </details>
}
