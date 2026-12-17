import { useEffect, useId, useRef } from 'react'
import type { ReactNode, RefObject } from 'react'

type ModalProps = {
  title: string
  onClose: () => void
  children: ReactNode
  initialFocusRef?: RefObject<HTMLElement | null>
  dismissible?: boolean
}

export function Modal({title, onClose, children, initialFocusRef, dismissible = true}: ModalProps) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const previousFocus = useRef<HTMLElement | null>(
    document.activeElement instanceof HTMLElement ? document.activeElement : null,
  )
  const titleId = useId()

  useEffect(() => {
    const node = dialogRef.current
    if (!node) return
    if (!node.open) node.showModal()
    initialFocusRef?.current?.focus({preventScroll: true})
    return () => {
      if (node.open) node.close()
      previousFocus.current?.focus({preventScroll: true})
    }
  }, [])

  return (
    <dialog
      ref={dialogRef}
      className="modal"
      aria-labelledby={titleId}
      onCancel={event => { event.preventDefault(); if (dismissible) onClose() }}
      onClick={event => { if (dismissible && event.target === event.currentTarget) onClose() }}
    >
      <div className="modal-inner">
        <header className="modal-header">
          <h2 id={titleId}>{title}</h2>
          <button type="button" className="secondary modal-close" onClick={onClose}
            disabled={!dismissible} aria-label="Закрыть окно">
            Закрыть ×
          </button>
        </header>
        {children}
      </div>
    </dialog>
  )
}
