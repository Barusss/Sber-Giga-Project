import test from 'node:test'
import assert from 'node:assert/strict'
import {hasSavedQuotePair,reviewSummary,orderedEvidence,requirementProblem,reviewNotes} from '../src/components/requirementProblem.ts'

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
