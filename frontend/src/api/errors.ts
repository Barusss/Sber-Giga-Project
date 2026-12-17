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

function serializeDetail(detail: unknown): string {
  if (detail === null || detail === undefined) return ''
  if (typeof detail === 'string') return detail.trim()
  try {
    return JSON.stringify(detail) ?? String(detail)
  } catch {
    return String(detail)
  }
}

export function createHttpError(status: number, statusText: string, backendDetail: unknown): ApiError {
  const technical = serializeDetail(backendDetail) || `${status} ${statusText}`.trim()
  if (status === 401) {
    return new ApiError(
      'unauthorized',
      'Сессия недействительна. Войдите в систему повторно.',
      technical,
      {status, retryable: false},
    )
  }
  if (status === 403) {
    return new ApiError(
      'forbidden',
      'Недостаточно прав для этого действия.',
      technical,
      {status, retryable: false},
    )
  }
  if (status === 404) {
    return new ApiError(
      'not_found',
      'Запрошенные данные не найдены. Обновите страницу и повторите попытку.',
      technical,
      {status, retryable: false},
    )
  }
  if (status >= 500 && status <= 599) {
    return new ApiError(
      'server',
      'Сервер не смог выполнить запрос. Повторите попытку позже.',
      technical,
      {status, retryable: true},
    )
  }
  const backendText = typeof backendDetail === 'string' ? backendDetail.trim() : ''
  const message = backendText || 'Не удалось выполнить запрос. Проверьте введённые данные и повторите попытку.'
  return new ApiError('http', message, technical, {status, retryable: false})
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
