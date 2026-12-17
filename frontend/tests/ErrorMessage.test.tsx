import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, test, vi } from 'vitest'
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

test('renders a retry button when onRetry is provided and calls it once', async () => {
  const user = userEvent.setup()
  const onRetry = vi.fn()
  render(<ErrorMessage error={new Error('boom')} onRetry={onRetry} />)
  const button = screen.getByRole('button', { name: 'Повторить' })
  expect(button).toHaveAttribute('type', 'button')
  await user.click(button)
  expect(onRetry).toHaveBeenCalledTimes(1)
})

test('shows a disabled retrying button and ignores clicks while retrying', async () => {
  const user = userEvent.setup()
  const onRetry = vi.fn()
  render(<ErrorMessage error={new Error('boom')} onRetry={onRetry} retrying />)
  const button = screen.getByRole('button', { name: 'Повторяем…' })
  expect(button).toBeDisabled()
  await user.click(button)
  expect(onRetry).not.toHaveBeenCalled()
})
