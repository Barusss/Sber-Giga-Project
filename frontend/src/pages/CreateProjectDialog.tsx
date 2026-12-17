import { useRef, useState } from 'react'
import { Project, json, request } from '../api/client'
import { ErrorMessage } from '../components/ErrorMessage'
import { Modal } from '../components/Modal'

type CreateProjectDialogProps = {
  onClose: () => void
  onCreated: (project: Project) => void
}

export function CreateProjectDialog({onClose, onCreated}: CreateProjectDialogProps) {
  const [name, setName] = useState('')
  const [creating, setCreating] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const submitting = useRef(false)
  const nameRef = useRef<HTMLInputElement>(null)

  async function create(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (submitting.current || !name.trim()) return
    submitting.current = true
    setCreating(true)
    setError(null)
    try {
      const created = await request<Project>('/projects', json('POST', {name: name.trim()}))
      onCreated(created)
    } catch (e) {
      setError(e)
    } finally {
      submitting.current = false
      setCreating(false)
    }
  }

  return (
    <Modal title="Новый проект" onClose={onClose}
      initialFocusRef={nameRef} dismissible={!creating}>
      {error != null && <ErrorMessage error={error} />}
      <form onSubmit={create} className="workspace-create-form">
        <label>Название проекта
          <input ref={nameRef} required maxLength={180} value={name} placeholder="Название проекта"
            onChange={e => setName(e.target.value)}/>
        </label>
        <button disabled={creating || !name.trim()} type="submit">
          {creating ? 'Создаём…' : 'Создать и открыть'}
        </button>
      </form>
    </Modal>
  )
}
