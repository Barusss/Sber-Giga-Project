import type {Fragment, SourceExcerpt} from '../api/client'

export type SourceTarget = {
  documentId?:string|null
  fragmentId?:string|null
  sources?:SourceExcerpt[]
  quote:string
}

type Span = {start:number;end:number}
export type LocatedSource = {fragment:Fragment; spans:Span[]; exact:boolean}
export function normalizedSpans(text:string, quote:string):Span[] {
  // Preserve all actual characters (including numerical signs). Only collapse
  // whitespace, keeping offsets into the original saved fragment.
  const needle=quote.replace(/\s+/g,' ').trim()
  if(!needle)return []
  let normalized=''
  const starts:number[]=[], ends:number[]=[]
  for(const match of text.matchAll(/\s+|[^\s]/gu)){
    const start=match.index??0
    const part=/^\s/u.test(match[0])?' ':match[0]
    for(let i=0;i<part.length;i++){
      normalized+=part[i]
      starts.push(start)
      ends.push(start+match[0].length)
    }
  }
  const spans:Span[]=[]
  let index=normalized.indexOf(needle)
  while(index!==-1){
    spans.push({start:starts[index],end:ends[index+needle.length-1]})
    index=normalized.indexOf(needle,index+needle.length)
  }
  return spans
}
export function locateSource(fragments:Fragment[], target:SourceTarget):LocatedSource[] {
  const relevant=fragments.filter(f=>f.document_id===target.documentId)
  const explicit=relevant.find(f=>f.id===target.fragmentId)
  const cited=new Set(target.sources?.map(s=>s.fragment_id)||[])
  const locate=(fragment:Fragment):LocatedSource=>{
    const spans=normalizedSpans(fragment.text,target.quote)
    return {fragment,spans,exact:spans.length>0}
  }
  // An explicit saved fragment ID takes precedence over a global text match.
  if(explicit){
    const selected=locate(explicit)
    if(selected.exact)return [selected]
    const matching=relevant.filter(f=>cited.has(f.id)).map(locate).filter(f=>f.exact)
    return matching.length?matching:[selected]
  }
  const saved=relevant.filter(f=>cited.has(f.id)).map(locate)
  const matching=saved.filter(f=>f.exact)
  if(matching.length)return matching
  if(saved.length)return saved
  // Historical records without fragment IDs: only literal text matches.
  return relevant.map(locate).filter(f=>f.exact)
}
