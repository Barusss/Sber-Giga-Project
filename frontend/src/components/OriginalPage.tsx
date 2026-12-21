import {useEffect,useRef,useState} from 'react'
import {API,json,request} from '../api/client'
import type {SourceTarget} from './sourceLocation'

type Preview = {
  filename:string;page:number;page_count:number;anchor_page:number|null;converted:boolean;
  highlight:'quote'|'fragment'|'none';rectangles:number[][];image:string
}

export function OriginalPage({target}:{target:SourceTarget}){
  const [preview,setPreview]=useState<Preview|null>(null)
  const [page,setPage]=useState<number|undefined>()
  const [zoom,setZoom]=useState(100)
  const [loading,setLoading]=useState(true)
  const [error,setError]=useState('')
  const [retry,setRetry]=useState(0)
  const mark=useRef<HTMLSpanElement>(null)
  const imageScroll=useRef<HTMLDivElement>(null)
  const docId=target.documentId
  const fragmentId=target.fragmentId
  const quote=target.quote
  useEffect(()=>{
    if(!docId){setLoading(false);setError('Источник не сохранён.');return}
    const controller=new AbortController()
    let active=true
    setLoading(true);setError('')
    request<Preview>('/documents/'+encodeURIComponent(docId)+'/preview',{
      ...json('POST',{fragment_id:fragmentId||null,quote:quote.length<=32000?quote:'',page:page??null}),
      signal:controller.signal,
    }).then(data=>{if(active)setPreview(data)})
      .catch(e=>{if(active){setPreview(null);setError(e instanceof Error?e.message:String(e))}})
      .finally(()=>{if(active)setLoading(false)})
    return ()=>{active=false;controller.abort()}
  },[docId,fragmentId,quote,page,retry])
  const original=docId?API+'/documents/'+encodeURIComponent(docId)+'/original':''
  function jump(){
    const anchor=mark.current,container=imageScroll.current
    if(!anchor||!container)return
    container.scrollTop+=anchor.getBoundingClientRect().top-container.getBoundingClientRect().top-container.clientHeight/3
    container.scrollLeft+=anchor.getBoundingClientRect().left-container.getBoundingClientRect().left-container.clientWidth/3
  }
  return <section className="original-page">
    <div className="original-page-tools">
      {preview&&<>
        <strong className="original-filename">{preview.filename}</strong>
        <button type="button" className="secondary" disabled={loading||preview.page===1} onClick={()=>setPage(preview.page-1)} aria-label="Предыдущая страница">‹</button>
        <span>Стр. {preview.page} / {preview.page_count}</span>
        <button type="button" className="secondary" disabled={loading||preview.page===preview.page_count} onClick={()=>setPage(preview.page+1)} aria-label="Следующая страница">›</button>
        <button type="button" className="secondary" disabled={loading||page===undefined} onClick={()=>setPage(undefined)}>К источнику</button>
        <label>Масштаб <select value={zoom} onChange={e=>setZoom(Number(e.target.value))}>
          {[75,100,125,150,200].map(n=><option key={n} value={n}>{n}%</option>)}
        </select></label>
        {preview.rectangles.length>0&&<button type="button" className="secondary" onClick={jump}>К выделению</button>}
      </>}
      {original&&<a href={original+(!preview?.converted&&preview?'#page='+preview.page:'')} target="_blank" rel="noopener noreferrer">Открыть файл ↗</a>}
    </div>
    {loading?<p role="status" className="muted">Загружается изображение страницы…</p>:
     error?<div className="source-warning">Предпросмотр недоступен. {error} <button type="button" className="secondary" onClick={()=>setRetry(n=>n+1)}>Повторить</button></div>:
     preview&&<>
       <p className="original-page-note">{preview.converted?'Предпросмотр DOCX (оформление может отличаться от Word). ':''}
        {preview.highlight==='quote'?'Выделена дословная цитата.':preview.highlight==='fragment'?'Выделена область исходного фрагмента, не точная цитата.':preview.anchor_page?'Страница без выделения.':'Однозначное место цитаты не найдено. Страница показана без выделения.'}
       </p>
       <div className="original-image-scroll" ref={imageScroll}>
         <div className="original-image" style={{width:zoom+'%'}}>
           <img src={'data:image/png;base64,'+preview.image} alt={'Оригинальная страница '+preview.page} onLoad={jump}/>
           {preview.rectangles.map(([x0,y0,x1,y1],i)=><span key={i} ref={i===0?mark:undefined}
             aria-hidden="true" className={'original-mark '+preview.highlight} style={{left:x0*100+'%',top:y0*100+'%',width:(x1-x0)*100+'%',height:(y1-y0)*100+'%'}}/>)}
         </div>
       </div>
     </>}
  </section>
}
