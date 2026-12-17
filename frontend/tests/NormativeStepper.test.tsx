import { render, screen, within } from '@testing-library/react'
import { expect, test } from 'vitest'
import { NormativeStepper } from '../src/pages/NormativeStepper'

const labels = ['Выбор документа', 'Извлечение ссылок', 'Проверка в Росстандарте', 'Результат']

function stepItems() {
  return screen.getAllByRole('listitem')
}

test('renders all four step labels', () => {
  render(<NormativeStepper step="document" />)
  expect(screen.getByRole('list', {name: 'Этапы проверки нормативов'})).toBeInTheDocument()
  for (const label of labels) expect(screen.getByText(label)).toBeInTheDocument()
})

test('marks only the current step with aria-current and sets data states', () => {
  render(<NormativeStepper step="check" />)
  const items = stepItems()
  const current = items.filter(item => item.getAttribute('aria-current') === 'step')
  expect(current).toHaveLength(1)
  expect(current[0]).toHaveTextContent('Проверка в Росстандарте')
  expect(items[0]).toHaveAttribute('data-state', 'done')
  expect(items[1]).toHaveAttribute('data-state', 'done')
  expect(items[2]).toHaveAttribute('data-state', 'current')
  expect(items[3]).toHaveAttribute('data-state', 'upcoming')
})

test('marks all previous steps done for the result step', () => {
  render(<NormativeStepper step="result" />)
  const items = stepItems()
  expect(items.slice(0, 3).map(item => item.getAttribute('data-state'))).toEqual(['done', 'done', 'done'])
  expect(items[3]).toHaveAttribute('data-state', 'current')
  expect(items[3]).toHaveAttribute('aria-current', 'step')
})

test('shows check progress only inside the current check step', () => {
  const { rerender } = render(<NormativeStepper step="check" progress={{checked: 3, total: 10}} />)
  const items = stepItems()
  expect(within(items[2]).getByText('Проверено 3 из 10')).toBeInTheDocument()

  rerender(<NormativeStepper step="check" progress={null} />)
  expect(screen.queryByText('Проверено 3 из 10')).not.toBeInTheDocument()

  rerender(<NormativeStepper step="extract" progress={{checked: 3, total: 10}} />)
  expect(screen.queryByText('Проверено 3 из 10')).not.toBeInTheDocument()
})
