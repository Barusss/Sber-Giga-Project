export type ApiErrorKind =
  | 'network' | 'timeout' | 'aborted'
  | 'unauthorized' | 'forbidden' | 'not_found'
  | 'server' | 'http' | 'unknown'

export class ApiError extends Error {
  readonly kind: ApiErrorKind
  readonly status?: number
  readonly detail: string
  readonly retryable: boolean

  constructor(kind: ApiErrorKind, message: string, detail: string, options: {status?: number; retryable?: boolean} = {}) {
    super(message)
    this.name = 'ApiError'
    this.kind = kind
    this.status = options.status
    this.detail = detail
    this.retryable = options.retryable ?? false
  }
}

function rawDetail(error: unknown): string {
  if (error instanceof Error) return error.message || error.name
  if (typeof error === 'string') return error
  try {
    return JSON.stringify(error) ?? String(error)
  } catch {
    return String(error)
  }
}

export function normalizeApiError(error: unknown): ApiError {
  if (error instanceof ApiError) return error
  return new ApiError(
    'unknown',
    'Не удалось выполнить запрос. Повторите попытку.',
    rawDetail(error),
    {retryable: false},
  )
}
