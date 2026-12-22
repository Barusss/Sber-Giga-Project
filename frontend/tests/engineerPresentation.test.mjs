import test from 'node:test'
import assert from 'node:assert/strict'
import {hasSavedQuotePair,reviewSummary,orderedEvidence,requirementProblem,reviewNotes,reviewOutcome,hasUnfinishedChecks,needsEngineerDecision,manualCandidateSummary} from '../src/components/requirementProblem.ts'

const match=(id,extra={})=>({link_id:id,atom_id:id,clause_number:id,relation:'supports',quote:'ЗнП '+id,tu_quote:'ТУ '+id,...extra})
const item=(extra={})=>({id:'r',status:'needs_review',is_confirmed_by_human:false,assessment:{outcome:'incomplete',reasons:[]},validation_details:{},...extra})

test('incomplete findings count as saved pairs but not automatic confirmations',()=>{
  const row=item({validation_details:{matches:[match('selected')],obligation_coverage:[{evidence_ids:['selected'],checked:false}]}})
  const manual=item({validation_details:{review_only_matches:[match('manual')]}})
  const missing=item({validation_details:{matches:[match('unpaired',{tu_quote:''})]}})
  const human=item({status:'fulfilled',is_confirmed_by_human:true})
  const confirmed=item({status:'fulfilled',assessment:{outcome:'substantiated',reasons:[]}})
  const before=JSON.stringify(row)
  assert.deepEqual(reviewSummary([row,manual,missing,human,confirmed]),{total:5,withQuotes:2,withSelected:1,substantiated:1,pending:3,decided:1})
  assert.equal(hasSavedQuotePair(item({znp_quote:'historical'})),false)
  assert.equal(JSON.stringify(row),before)
})
test('selected evidence precedes unrelated representative citation',()=>{
  const unrelated=match('video'),chosen=match('lightning'),row=item({znp_quote:unrelated.quote,
    validation_details:{matches:[unrelated,chosen],obligation_coverage:[{evidence_ids:['lightning'],checked:true,status:'fulfilled'}]}})
  const before=JSON.stringify(row)
  assert.equal(requirementProblem(row).evidence.link_id,'lightning')
  assert.deepEqual(orderedEvidence(row).map(x=>x.link_id),['lightning','video'])
  assert.equal(JSON.stringify(row),before)
})
test('recorded contradiction is not hidden by selected supporting evidence',()=>{
  const row=item({assessment:{outcome:'contradiction',reasons:['conflict_detected']},
    validation_details:{matches:[match('selected'),match('conflict',{relation:'conflicts'})],
      obligation_coverage:[{evidence_ids:['selected']}]}})
  assert.equal(requirementProblem(row).evidence.link_id,'conflict')
  assert.equal(requirementProblem(row).outcome,'contradiction')
})
test('missing selected ID does not add evidence; concrete diagnostics remain visible',()=>{
  const row=item({assessment:{outcome:'incomplete',reasons:['analysis_incomplete']},validation_details:{
    source_coverage_incomplete:true,obligation_coverage:[{checked:true,status:'needs_review',evidence_ids:['missing'],
      blocking_reasons:['parameter:mismatch'],obligation_param_check:{mismatches:['ТУ 150 кВт, ЗнП 200 кВт']}}]}})
  assert.equal(reviewSummary([row]).withSelected,0)
  assert.ok(reviewNotes(row).includes('ТУ 150 кВт, ЗнП 200 кВт'))
  assert.match(requirementProblem(row).reason,/исходных фрагментов/)
  assert.equal(requirementProblem(row).evidence,undefined)
})


test('found source pair remains a review lead even if no evidence accepted',()=>{
  const row=item({assessment:{outcome:'no_evidence',reasons:['no_grounded_evidence','object_mismatch']},
    validation_details:{matches:[match('fuel')],obligation_coverage:[{checked:true,status:'needs_review',model_covered:true,model_object_consistent:true,evidence_ids:['fuel'],blocking_reasons:['object_mismatch']}]}})
  const before=JSON.stringify(row)
  assert.equal(reviewOutcome(row),'related')
  assert.equal(requirementProblem(row).title,'Найдены связанные положения')
  assert.ok(needsEngineerDecision(row))
  assert.equal(reviewSummary([row]).substantiated,0)
  assert.equal(JSON.stringify(row),before)
  assert.ok(!reviewNotes(row).some(note=>note.includes('не найдено достаточных доказательств')))
})
test('completed ambiguous audit is an engineering question, not a failed run',()=>{
  const row=item({assessment:{outcome:'incomplete',reasons:['possible_conflict']},validation_details:{
    matches:[match('e')],obligation_coverage:[{checked:true,status:'fulfilled',evidence_ids:['e']}],
    contradiction_audit:{complete:false,uncertain_atom_ids:['a'],unreviewed_count:0}}})
  assert.equal(reviewOutcome(row),'possible_conflict')
  assert.equal(requirementProblem(row).incomplete,false)
  assert.ok(needsEngineerDecision(row))
  assert.ok(!reviewNotes(row).some(note=>note.includes('не завершён')))
})
test('real unfinished targeted work is distinguished from a possible conflict',()=>{
  const row=item({assessment:{outcome:'incomplete',reasons:['possible_conflict']},validation_details:{
    matches:[match('e')],targeted_diagnostics:{pairs:[{status:'failed'}]},
    contradiction_audit:{complete:false,uncertain_atom_ids:['a'],unreviewed_count:0}}})
  assert.equal(hasUnfinishedChecks(row),true)
  assert.equal(reviewOutcome(row),'incomplete')
  assert.equal(requirementProblem(row).incomplete,true)
})
test('a search candidate is visible but is not accepted evidence',()=>{
  const row=item({assessment:{outcome:'no_evidence',reasons:['no_grounded_evidence']},validation_details:{manual_candidates:[{atom_id:'a',text:'search hit'}],manual_candidates_total:28}})
  const before=JSON.stringify(row)
  assert.equal(reviewOutcome(row),'candidates')
  assert.equal(requirementProblem(row).title,'Найдены потенциально связанные положения')
  assert.deepEqual(manualCandidateSummary(row),{shown:1,total:28})
  assert.equal(hasSavedQuotePair(row),false)
  assert.equal(requirementProblem(row).evidence,undefined)
  assert.equal(reviewSummary([row]).substantiated,0)
  assert.ok(needsEngineerDecision(row))
  assert.equal(JSON.stringify(row),before)
})


test('no stored candidate text does not create a positive search result',()=>{
  const row=item({assessment:{outcome:'no_evidence',reasons:['no_grounded_evidence']},validation_details:{manual_candidates:[{atom_id:'a',text:' '}],manual_candidates_total:28}})
  assert.equal(reviewOutcome(row),'no_evidence')
  assert.equal(manualCandidateSummary(row).shown,0)
})
