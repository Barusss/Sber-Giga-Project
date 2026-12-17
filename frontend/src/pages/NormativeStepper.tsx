import type { NormativeStepId } from './normativeProgress'

type NormativeStepperProps = {
  step: NormativeStepId
  progress?: {checked: number; total: number} | null
}

const STEPS: Array<{id: NormativeStepId; label: string}> = [
  {id: 'document', label: 'Выбор документа'},
  {id: 'extract', label: 'Извлечение ссылок'},
  {id: 'check', label: 'Проверка в Росстандарте'},
  {id: 'result', label: 'Результат'},
]

export function NormativeStepper({step, progress}: NormativeStepperProps) {
  const activeIndex = STEPS.findIndex(item => item.id === step)
  return (
    <ol className="normative-stepper" aria-label="Этапы проверки нормативов">
      {STEPS.map((item, index) => {
        const state = index === activeIndex ? 'current' : index < activeIndex ? 'done' : 'upcoming'
        return (
          <li
            key={item.id}
            aria-current={state === 'current' ? 'step' : undefined}
            data-state={state}
          >
            <span className="normative-step-number" aria-hidden="true">{index + 1}</span>
            <span className="normative-step-label">{item.label}</span>
            {item.id === 'check' && state === 'current' && progress && (
              <small>Проверено {progress.checked} из {progress.total}</small>
            )}
          </li>
        )
      })}
    </ol>
  )
}
