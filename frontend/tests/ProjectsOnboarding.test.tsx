import { render, screen } from '@testing-library/react'
import { expect, test } from 'vitest'
import { ProjectsOnboarding } from '../src/pages/ProjectsOnboarding'

test('renders the four onboarding steps with a region label', () => {
  render(<ProjectsOnboarding/>)
  expect(screen.getByRole('region', {name: 'Как начать работу'})).toBeInTheDocument()
  for (const step of ['Создайте проект', 'Загрузите ТУ и ЗнП', 'Запустите сверку', 'Проверьте результат']) {
    expect(screen.getByText(step)).toBeInTheDocument()
  }
})
