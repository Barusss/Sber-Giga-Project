import { normalizeApiError } from '../api/errors'

type ErrorMessageProps = {
  error: unknown
  onRetry?: () => void
  retrying?: boolean
}

export function ErrorMessage({error}: ErrorMessageProps) {
  const normalized = normalizeApiError(error)
  return (
    <div className="error-message" role="alert">
      <p className="error-message-text">{normalized.message}</p>
    </div>
  )
}
