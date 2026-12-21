import {createContext,useContext,useEffect,useLayoutEffect,useRef,useState} from 'react'
import type {ReactNode} from 'react'
import {API,request} from '../api/client'
import type {Document,Fragment} from '../api/client'
import {locateSource} from './sourceLocation'
import type {SourceTarget,LocatedSource} from './sourceLocation'
import {OriginalPage} from './OriginalPage'
import './source-viewer.css'

const SourceContext=createContext<(target:SourceTarget)=>void>(()=>{})
export function SourceViewerProvider({children}:{children:ReactNode}){
  const [target,setTarget]=useState<SourceTarget|null>(null)
  return <SourceContext.Provider value={setTarget}>
    {children}
    {target&&<SourceViewer target={target} onClose={()=>setTarget(null)}/>}
  </SourceContext.Provider>
}
export function SourceText({target,children}:{target:SourceTarget;children?:ReactNode}){
  const open=useContext(SourceContext)
  if(!target.documentId||(!target.quote.trim()&&!target.fragmentId&&!target.sources?.length))return <>{children??target.quote}</>
  return <button type="button" className="source-text" title="Открыть текст в исходном документе"
    onClick={event=>{event.stopPropagation();open(target)}}>{children??target.quote}</button>
}
export function SourceOpen({target}:{target:SourceTarget}){
  const open=useContext(SourceContext)
  if(!target.documentId||(!target.quote.trim()&&!target.fragmentId&&!target.sources?.length))return null
  return <button type="button" className="source-open no-print" onClick={()=>open(target)}>Открыть в источнике ↗</button>
}

function Highlight({text,location}:{text:string;location?:LocatedSource}){
  if(!location?.spans.length)return <>{text}</>
  let cursor=0
  const parts:ReactNode[]=[]
  for(const span of location.spans){
    parts.push(text.slice(cursor,span.start))
    parts.push(<mark key={span.start}>{text.slice(span.start,span.end)}</mark>)
    cursor=span.end
  }
  parts.push(text.slice(cursor))
  return <>{parts}</>
}
function SourceViewer({target,onClose}:{target:SourceTarget;onClose:()=>void}){
  const dialog=useRef<HTMLDialogElement>(null)
  const scroll=useRef<HTMLDivElement>(null)
  const selectedRef=useRef<HTMLElement>(null)
  const [doc,setDoc]=useState<Document|null>(null)
  const [fragments,setFragments]=useState<Fragment[]>([])
  const [locations,setLocations]=useState<LocatedSource[]>([])
  const [index,setIndex]=useState(0)
  const [loading,setLoading]=useState(true)
  const [error,setError]=useState('')
  const [retry,setRetry]=useState(0)
  const [view,setView]=useState<'original'|'text'>('original')
  const location=locations[index]
  useEffect(()=>{
    const node=dialog.current
    if(!node)return
    const previous=document.activeElement instanceof HTMLElement?document.activeElement:null
    node.showModal()
    return ()=>{if(node.open)node.close();previous?.focus({preventScroll:true})}
  },[])
  useEffect(()=>{
    if(!target.documentId)return
    let active=true
    const controller=new AbortController()
    setLoading(true);setError('');setIndex(0);setLocations([]);setFragments([]);setDoc(null)
    const path='/documents/'+encodeURIComponent(target.documentId)
    Promise.all([
      request<Document>(path,{signal:controller.signal}),
      request<Fragment[]>(path+'/fragments',{signal:controller.signal}),
    ]).then(([document,rows])=>{
      if(!active)return
      setDoc(document)
      const ordered=rows.filter(f=>f.document_id===target.documentId).sort((a,b)=>a.page-b.page||a.position-b.position)
      setFragments(ordered);setLocations(locateSource(ordered,target))
    }).catch(e=>{if(active)setError(e instanceof Error?e.message:String(e))})
      .finally(()=>{if(active)setLoading(false)})
    return ()=>{active=false;controller.abort()}
  },[target,retry])
  function jump(){
    const node=selectedRef.current
    const container=scroll.current
    if(!node||!container)return
    const anchor=node.querySelector('mark')??node
    const top=anchor.getBoundingClientRect().top-container.getBoundingClientRect().top+container.scrollTop
    container.scrollTop=Math.max(0,top-container.clientHeight/3)
  }
  useLayoutEffect(()=>{if(view==='text'&&!loading&&location)jump()},[loading,location,view])
  const physical=doc?.pagination_kind==='physical'
  const original=doc?API+'/documents/'+encodeURIComponent(doc.id)+'/original'+
    (physical&&location?'#page='+location.fragment.page:''):''
  return <dialog ref={dialog} className="source-dialog no-print" aria-label="Исходный документ"
    onCancel={event=>{event.preventDefault();onClose()}} onClick={event=>{if(event.target===event.currentTarget)onClose()}}>
    <div className="source-dialog-inner">
      <header className="source-dialog-header">
        <div><small>Исходный документ</small><h2>{doc?.filename||'Просмотр источника'}</h2></div>
        <button className="secondary source-close" type="button" onClick={onClose} autoFocus aria-label="Закрыть окно">Закрыть ×</button>
      </header>
      {!loading&&!error&&<div className="source-dialog-toolbar">
        <div>
          {location?<><strong>{physical?'Страница '+location.fragment.page:'Место в порядке документа'}</strong>
            {location.fragment.section_path&&<small> · {location.fragment.section_path}</small>}
            {!location.exact&&<small className="source-anchor-warning"> · Цитата не найдена дословно</small>}
          </>:<strong>Точное место не найдено</strong>}
          {locations.length>1&&<small> · {index+1} из {locations.length} возможных мест</small>}
        </div>
        <div className="horizontal">
          {locations.length>1&&<>
            <button type="button" className="secondary" disabled={index===0} onClick={()=>setIndex(i=>i-1)}>Предыдущее</button>
            <button type="button" className="secondary" disabled={index===locations.length-1} onClick={()=>setIndex(i=>i+1)}>Следующее</button>
          </>}
          <button type="button" className={view==='original'?'':'secondary'} aria-pressed={view==='original'} onClick={()=>setView('original')}>Оригинал</button>
          <button type="button" className={view==='text'?'':'secondary'} aria-pressed={view==='text'} onClick={()=>setView('text')}>Извлечённый текст</button>
          {view==='text'&&location&&<button type="button" className="secondary" onClick={jump}>К цитате</button>}
          {doc&&<a href={original} target="_blank" rel="noopener noreferrer">{physical?'Открыть PDF':'Скачать оригинал'}</a>}
        </div>
      </div>}
      <div className="source-dialog-scroll" ref={scroll} tabIndex={0} aria-label="Текст документа, прокрутка">
        {loading?<p className="muted" role="status">Загружается исходный текст…</p>:
          error?<div className="error">{error}<p><button className="secondary" onClick={()=>setRetry(n=>n+1)}>Повторить</button></p></div>:
          view==='original'?<OriginalPage key={location?.fragment.id||'original'} target={{...target,fragmentId:location?.fragment.id||target.fragmentId}}/>:
          <>
            <div className="source-disclaimer">Текст исходника в сохранённом порядке извлечения. Для сканов используется сохранённый результат OCR; оригинальное оформление доступно в файле.</div>
            {locations.length>1&&<p className="source-warning">Найдено несколько возможных фрагментов. Выберите нужное место по контексту.</p>}
            {(!location||!location.exact)&&<div className="source-warning">
              {location?'Сохранённый фрагмент найден, но цитата не совпадает дословно. Подсвечен фрагмент, не сама цитата.':'Не удалось однозначно привязать цитату. Ниже текст документа без подсветки.'}
              {target.quote&&<blockquote>{target.quote}</blockquote>}
            </div>}
            {fragments.length===0&&<p className="muted">Сохранённый текст отсутствует. Откройте оригинал файла.</p>}
            {fragments.map((fragment,i)=>{
              const selected=location?.fragment.id===fragment.id
              const pageStart=physical&&(i===0||fragments[i-1].page!==fragment.page)
              return <div key={fragment.id}>
                {pageStart&&<div className="source-page-marker">Страница {fragment.page}</div>}
                <article ref={selected?selectedRef:undefined} className={'source-fragment'+(selected?' selected':'')+(fragment.block_type?.includes('table')?' table-row':'')}>
                  {selected&&<small className="source-fragment-label">{location?.exact?'Найденная цитата':'Сохранённый фрагмент'}{fragment.extraction_method==='ocr'?' · OCR':''}</small>}
                  <div className="source-fragment-text"><Highlight text={fragment.text} location={selected?location:undefined}/></div>
                </article>
              </div>
            })}
          </>}
      </div>
      <footer className="source-dialog-footer"> {view==='original'?'Листайте страницы или увеличьте масштаб.':'Прокручивайте вверх и вниз, чтобы посмотреть соседние абзацы.'} Esc — закрыть.</footer>
    </div>
  </dialog>
}

/** One deliberate click loads only the two source pages for the selected link. */
export function SourceCompare({tu,znp}:{tu:SourceTarget;znp:SourceTarget}){
  const [open,setOpen]=useState(false)
  if(!tu.documentId||!znp.documentId||(!tu.quote&&!tu.fragmentId)||(!znp.quote&&!znp.fragmentId))return null
  return <>
    <button type="button" className="source-open no-print" onClick={()=>setOpen(true)}>Сравнить оригиналы ТУ и ЗнП ↗</button>
    {open&&<SourceCompareDialog tu={tu} znp={znp} onClose={()=>setOpen(false)}/>}
  </>
}

function SourceCompareDialog({tu,znp,onClose}:{tu:SourceTarget;znp:SourceTarget;onClose:()=>void}){
  const dialog=useRef<HTMLDialogElement>(null)
  const [view,setView]=useState<'original'|'text'>('original')
  useEffect(()=>{
    const node=dialog.current
    if(!node)return
    const previous=document.activeElement instanceof HTMLElement?document.activeElement:null
    node.showModal()
    return ()=>{if(node.open)node.close();previous?.focus({preventScroll:true})}
  },[])
  return <dialog ref={dialog} className="source-dialog source-compare-dialog no-print" aria-label="Сопоставление оригиналов"
    onCancel={event=>{event.preventDefault();onClose()}} onClick={event=>{if(event.target===event.currentTarget)onClose()}}>
    <div className="source-dialog-inner">
      <header className="source-dialog-header"><h2>Сопоставление ТУ и ЗнП</h2><button type="button" className="secondary source-close" onClick={onClose} autoFocus>Закрыть ×</button></header>
      <div className="source-dialog-toolbar">
        <div className="horizontal">
          <button type="button" className={view==='original'?'':'secondary'} aria-pressed={view==='original'} onClick={()=>setView('original')}>Оригиналы</button>
          <button type="button" className={view==='text'?'':'secondary'} aria-pressed={view==='text'} onClick={()=>setView('text')}>Извлечённые цитаты</button>
        </div>
      </div>
      <div className="source-dialog-scroll source-compare-grid">
        {([{label:'Технические условия (ТУ)',target:tu},{label:'Задание на проектирование (ЗнП)',target:znp}]).map(side=>
          <section key={side.label} className="source-compare-side">
            <h3>{side.label}</h3>
            {view==='original'?<OriginalPage target={side.target}/>:<blockquote className="source-fragment-text">{side.target.quote||'Цитата не сохранена'}</blockquote>}
          </section>)}
      </div>
      <footer className="source-dialog-footer">Сопоставьте оригинальные формулировки, затем вернитесь к решению инженера. Esc — закрыть.</footer>
    </div>
  </dialog>
}
