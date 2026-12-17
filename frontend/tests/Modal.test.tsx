import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { expect, test, vi } from 'vitest'
import { Modal } from '../src/components/Modal'

test('renders title and children inside an open dialog labelled by the title', () => {
  render(<Modal title="Новый проект" onClose={() => undefined}><p>Содержимое</p></Modal>)
  const dialog = screen.getByRole('dialog', {name: 'Новый проект'})
  expect(dialog.tagName).toBe('DIALOG')
  expect(dialog).toHaveAttribute('open')
  expect(screen.getByRole('heading', {name: 'Новый проект'})).toBeInTheDocument()
  expect(screen.getByText('Содержимое')).toBeInTheDocument()
})

test('calls onClose on cancel event', () => {
  const onClose = vi.fn()
  render(<Modal title="Новый проект" onClose={onClose}><p>Содержимое</p></Modal>)
  fireEvent(screen.getByRole('dialog'), new Event('cancel', {cancelable: true}))
  expect(onClose).toHaveBeenCalledTimes(1)
})

test('closes on backdrop click but not on clicks inside the content', () => {
  const onClose = vi.fn()
  render(<Modal title="Новый проект" onClose={onClose}><div data-testid="content">Содержимое</div></Modal>)
  fireEvent.click(screen.getByTestId('content'))
  expect(onClose).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('dialog'))
  expect(onClose).toHaveBeenCalledTimes(1)
})

test('returns focus to the opener after unmount', async () => {
  const user = userEvent.setup()
  function Harness() {
    const [open, setOpen] = useState(false)
    return (
      <>
        <button type="button" onClick={() => setOpen(true)}>Открыть окно</button>
        {open && (
          <Modal title="Окно" onClose={() => setOpen(false)}>
            <button type="button" onClick={() => setOpen(false)}>Готово</button>
          </Modal>
        )}
      </>
    )
  }
  render(<Harness/>)
  const opener = screen.getByRole('button', {name: 'Открыть окно'})
  await user.click(opener)
  expect(screen.getByRole('dialog', {name: 'Окно'})).toHaveAttribute('open')
  await user.click(screen.getByRole('button', {name: 'Готово'}))
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  expect(opener).toHaveFocus()
})
