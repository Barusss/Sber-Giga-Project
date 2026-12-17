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
  if (typeof error === 'object' && error !== null) {
    const candidate = error as {message?: unknown; name?: unknown}
    if (typeof candidate.message === 'string' && candidate.message) return candidate.message
    if (typeof candidate.name === 'string' && candidate.name) return candidate.name
  }
  try {
    return JSON.stringify(error) ?? String(error)
  } catch {
    return String(error)
  }
}

function errorName(error: unknown): string {
  if (typeof error !== 'object' || error === null) return ''
  const name = (error as {name?: unknown}).name
  return typeof name === 'string' ? name : ''
}

export function normalizeApiError(error: unknown): ApiError {
  if (error instanceof ApiError) return error
  const detail = rawDetail(error)
  const name = errorName(error)
  if (name === 'TimeoutError') {
    return new ApiError(
      'timeout',
      'Сервер не ответил вовремя. Повторите попытку.',
      detail,
      {retryable: true},
    )
  }
  if (name === 'AbortError') {
    return new ApiError('aborted', 'Запрос отменён.', detail, {retryable: false})
  }
  if (error instanceof TypeError && /failed to fetch|networkerror|load failed/i.test(error.message)) {
    return new ApiError(
      'network',
      'Не удалось связаться с сервером. Проверьте, что backend запущен, и повторите попытку.',
      detail,
      {retryable: true},
    )
  }
  return new ApiError(
    'unknown',
    'Не удалось выполнить запрос. Повторите попытку.',
    detail,
    {retryable: false},
  )
}
