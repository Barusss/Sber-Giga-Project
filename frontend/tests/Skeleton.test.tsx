import { render, screen } from '@testing-library/react'
import { expect, test } from 'vitest'
import { Skeleton } from '../src/components/Skeleton'

test('renders requested rows and columns and exposes the label', () => {
  const { container } = render(<Skeleton rows={2} columns={3} label="Загружаем проекты…" />)
  const status = screen.getByRole('status', {name: 'Загружаем проекты…'})
  expect(status).toHaveTextContent('Загружаем проекты…')
  const grid = container.querySelector('.skeleton-grid')
  expect(grid).toHaveAttribute('aria-hidden', 'true')
  expect(grid?.querySelectorAll('.skeleton-cell')).toHaveLength(6)
})
