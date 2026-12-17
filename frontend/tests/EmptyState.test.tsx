import { render, screen } from '@testing-library/react'
import { expect, test } from 'vitest'
import { EmptyState } from '../src/components/EmptyState'

test('renders title and description as an h2 by default', () => {
  render(<EmptyState title="Проектов пока нет" description="Создайте первый проект." />)
  const heading = screen.getByRole('heading', {name: 'Проектов пока нет', level: 2})
  expect(heading).toBeInTheDocument()
  expect(screen.getByText('Создайте первый проект.')).toBeInTheDocument()
  expect(screen.queryByRole('button')).not.toBeInTheDocument()
})

test('renders an h3 when headingLevel is 3', () => {
  render(<EmptyState title="Реестр пока пуст" description="Добавьте норматив." headingLevel={3} />)
  expect(screen.getByRole('heading', {name: 'Реестр пока пуст', level: 3})).toBeInTheDocument()
})

test('renders the provided action', () => {
  render(
    <EmptyState
      title="Проектов пока нет"
      description="Создайте первый проект."
      action={<button type="button">Создать первый проект</button>}
    />,
  )
  expect(screen.getByRole('button', {name: 'Создать первый проект'})).toBeInTheDocument()
})
