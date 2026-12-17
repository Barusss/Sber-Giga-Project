import { render, screen } from '@testing-library/react'
import { expect, test } from 'vitest'
import { ErrorMessage } from '../src/components/ErrorMessage'

test('renders the user-friendly message with alert role and no retry button', () => {
  render(<ErrorMessage error={new Error('boom')} />)
  const alert = screen.getByRole('alert')
  expect(alert).toHaveClass('error-message')
  expect(alert).toHaveTextContent('Не удалось выполнить запрос. Повторите попытку.')
  expect(screen.queryByRole('button', { name: 'Повторить' })).not.toBeInTheDocument()
})

test('normalizes network failures', () => {
  render(<ErrorMessage error={new TypeError('Failed to fetch')} />)
  expect(screen.getByRole('alert')).toHaveTextContent(
    'Не удалось связаться с сервером. Проверьте, что backend запущен, и повторите попытку.',
  )
})
