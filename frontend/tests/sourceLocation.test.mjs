import test from 'node:test'
import assert from 'node:assert/strict'
import {locateSource,normalizedSpans} from '../src/components/sourceLocation.ts'

const row=(id,text,document_id='d')=>({id,text,document_id,page:1,position:0})
test('whitespace normalization retains original characters and offsets',()=>{
  const text='До 50  \n ± 0,8 Гц после'
  const spans=normalizedSpans(text,'50 ± 0,8 Гц')
  assert.equal(spans.length,1)
  assert.equal(text.slice(spans[0].start,spans[0].end),'50  \n ± 0,8 Гц')
  assert.deepEqual(normalizedSpans(text,'50 + 0,8 Гц'),[])
})
test('explicit source wins over identical text elsewhere',()=>{
  const rows=[row('a','Требование 150 кВт'),row('b','Требование 150 кВт')]
  const hits=locateSource(rows,{documentId:'d',fragmentId:'b',quote:'150 кВт'})
  assert.deepEqual(hits.map(h=>h.fragment.id),['b'])
  assert.equal(hits[0].exact,true)
})
test('only cited source candidates can replace a mismatched anchor',()=>{
  const rows=[row('a','Не совпадает'),row('b','55 Гц'),row('c','55 Гц')]
  const hits=locateSource(rows,{documentId:'d',fragmentId:'a',sources:[{fragment_id:'b',text:'55 Гц'}],quote:'55 Гц'})
  assert.deepEqual(hits.map(h=>h.fragment.id),['b'])
})
test('nonliteral source anchor is explicit, never a false quote highlight',()=>{
  const hits=locateSource([row('a','50 Гц'),row('b','55 Гц')],{documentId:'d',fragmentId:'a',quote:'55 Гц'})
  assert.equal(hits[0].fragment.id,'a')
  assert.equal(hits[0].exact,false)
  assert.deepEqual(hits[0].spans,[])
})
test('historical ambiguous text exposes all exact places but never another document',()=>{
  const rows=[row('a','55 Гц'),row('b','55 Гц'),row('c','55 Гц','other')]
  const hits=locateSource(rows,{documentId:'d',quote:'55 Гц'})
  assert.deepEqual(hits.map(h=>h.fragment.id),['a','b'])
  assert.deepEqual(locateSource(rows,{documentId:'d',quote:'50 Гц'}),[])
})
test('repeated text within one saved fragment highlights both occurrences',()=>{
  assert.equal(normalizedSpans('55 Гц; 55 Гц','55 Гц').length,2)
})
