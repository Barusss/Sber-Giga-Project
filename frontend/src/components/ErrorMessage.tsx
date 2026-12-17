import { normalizeApiError } from '../api/errors'

type ErrorMessageProps = {
  error: unknown
  onRetry?: () => void
  retrying?: boolean
}

export function ErrorMessage({error, onRetry, retrying = false}: ErrorMessageProps) {
  const normalized = normalizeApiError(error)
  return (
    <div className="error-message" role="alert">
      <p className="error-message-text">{normalized.message}</p>
      {onRetry && (
        <div className="error-message-actions">
          <button
            type="button"
            className="secondary"
            disabled={retrying}
            onClick={() => { if (!retrying) onRetry() }}
          >
            {retrying ? 'Повторяем…' : 'Повторить'}
          </button>
        </div>
      )}
      {normalized.detail && normalized.detail !== normalized.message && (
        <details className="error-message-details">
          <summary>Технические детали</summary>
          <pre>{normalized.detail}</pre>
        </details>
      )}
    </div>
  )
}
