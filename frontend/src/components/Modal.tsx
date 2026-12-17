import { useEffect, useId, useRef } from 'react'
import type { ReactNode } from 'react'

type ModalProps = {
  title: string
  onClose: () => void
  children: ReactNode
}

export function Modal({title, onClose, children}: ModalProps) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const titleId = useId()

  useEffect(() => {
    const node = dialogRef.current
    if (!node) return
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
    if (!node.open) node.showModal()
    return () => {
      if (node.open) node.close()
      previous?.focus({preventScroll: true})
    }
  }, [])

  return (
    <dialog
      ref={dialogRef}
      className="modal"
      aria-labelledby={titleId}
      onCancel={event => { event.preventDefault(); onClose() }}
      onClick={event => { if (event.target === event.currentTarget) onClose() }}
    >
      <div className="modal-inner">
        <header className="modal-header">
          <h2 id={titleId}>{title}</h2>
          <button type="button" className="secondary modal-close" onClick={onClose} aria-label="Закрыть окно">
            Закрыть ×
          </button>
        </header>
        {children}
      </div>
    </dialog>
  )
}
