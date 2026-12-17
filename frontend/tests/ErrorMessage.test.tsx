import { render, screen } from '@testing-library/react'
import { expect, test } from 'vitest'
import { ApiError } from '../src/api/errors'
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

test('shows technical details inside a closed details block', () => {
  render(<ErrorMessage error={new Error('boom')} />)
  const summary = screen.getByText('Технические детали')
  const details = summary.closest('details')
  expect(details).not.toBeNull()
  expect(details).not.toHaveAttribute('open')
  expect(details).toHaveTextContent('boom')
})

test('hides technical details when they duplicate the message', () => {
  render(<ErrorMessage error={new ApiError('http', 'Поле обязательно', 'Поле обязательно')} />)
  expect(screen.queryByText('Технические детали')).not.toBeInTheDocument()
})

test('keeps long multiline technical details in a pre block', () => {
  const detail = 'stack line 1\nstack line 2\n' + 'x'.repeat(200)
  const { container } = render(<ErrorMessage error={new ApiError('unknown', 'Понятное сообщение', detail)} />)
  const pre = container.querySelector('pre')
  expect(pre).not.toBeNull()
  expect(pre?.textContent).toBe(detail)
})
