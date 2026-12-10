import type {RequirementCheckItem} from '../api/client'
import {SourceText} from './SourceViewer'
import {compact} from './requirementProblem'

export function ManualCandidates({item,znpId}:{item:RequirementCheckItem;znpId?:string}) {
  const d=item.validation_details
  const candidates=d?.manual_candidates||[]
  if(!candidates.length||item.status==='fulfilled')return null
  return <details className="outcome-more workspace-evidence-details">
    <summary>Другие возможные места в ЗнП ({candidates.length} из {d?.manual_candidates_total??candidates.length})</summary>
    <p className="muted">Подобраны поиском. Модель не установила соответствие; это подсказки для инженера, а не доказательства.</p>
    {candidates.map(c=><div key={c.atom_id} className="outcome-condition">
      <strong>ЗнП {c.clause_number}</strong>
      <p><SourceText target={{documentId:znpId,fragmentId:c.fragment_id,sources:c.sources,quote:c.text}}>{compact(c.text,350)}</SourceText></p>
    </div>)}
  </details>
}
