import {useEffect,useState} from 'react'
import {request} from '../api/client'
import './comparison-mode.css'

export type ComparisonMode = 'standard'|'expert'
type Limits = Record<ComparisonMode,{max_output_tokens:number;token_budget:number;tools_available:boolean}>

export function ComparisonModeControl({projectId,mode,onMode,tools,onTools,disabled}:{
  projectId:string;mode:ComparisonMode;onMode:(mode:ComparisonMode)=>void
  tools:boolean;onTools:(value:boolean)=>void;disabled:boolean
}) {
  const [limits,setLimits] = useState<Limits|null>(null)
  const [failed,setFailed] = useState(false)
  useEffect(() => {
    let active = true
    setLimits(null);setFailed(false)
    request<Limits>(`/projects/${projectId}/operations/comparison-profiles`)
      .then(value => {if(active)setLimits(value)})
      .catch(() => {if(active)setFailed(true)})
    return () => {active=false}
  },[projectId])
  return <section className="panel comparison-mode" aria-label="Режим проверки">
    <strong>Глубина проверки</strong>
    <div className="comparison-mode-options">
      <button type="button" className="secondary comparison-mode-option" aria-pressed={mode==='standard'}
        disabled={disabled} onClick={() => onMode('standard')}>
        <strong>Стандартная</strong><small>Основная сверка с полным релевантным контекстом</small>
      </button>
      <button type="button" className="secondary comparison-mode-option" aria-pressed={mode==='expert'}
        disabled={disabled || !limits} onClick={() => onMode('expert')}>
        <strong>Экспертная</strong><small>Углублённый анализ · выше расход и время</small>
      </button>
    </div>
    {mode==='expert' && <>
      <p className="workspace-analysis-note">Экспертная проверка может обнаружить больше сложных несоответствий, но не гарантирует точность. На крупных разделах возможна остановка по лимиту.</p>
    </>}
      <label className="comparison-mode-tools"><input type="checkbox" checked={tools} disabled={disabled}
        onChange={e=>onTools(e.target.checked)}/> Дополнительные инструменты поиска недостающих доказательств{mode==='expert'?' и первичного сопоставления':''} (экспериментально; возможны дополнительные запросы)</label>
    {limits ? <p className="muted">Лимит генерации на запрос: {limits[mode].max_output_tokens.toLocaleString('ru-RU')} токенов.
      Бюджет операции: {limits[mode].token_budget.toLocaleString('ru-RU')} токенов.
      Это ограничение расхода, а не прогноз цены.</p> :
      <small className="muted">{failed?'Лимиты недоступны. Экспертный режим отключён до обновления страницы.':'Получаем лимиты проверки…'}</small>}
  </section>
}
