import { render, screen } from '@testing-library/react'
import { expect, test } from 'vitest'
import { AdminBenchmarksPlaceholder } from '../src/admin/AdminBenchmarksPlaceholder'

test('renders the benchmarks placeholder empty state', () => {
  render(<AdminBenchmarksPlaceholder />)
  expect(screen.getByText('Бенчмарки скоро будут доступны')).toBeInTheDocument()
  expect(screen.getByRole('heading', {name: 'Бенчмарки'})).toBeInTheDocument()
})
