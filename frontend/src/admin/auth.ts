const KEY = 'expertise.admin.token'

export function getAdminToken(): string {
  return sessionStorage.getItem(KEY) ?? ''
}

export function hasAdminToken(): boolean {
  return getAdminToken().trim().length > 0
}

export function saveAdminToken(token: string): void {
  const trimmed = token.trim()
  if (trimmed) sessionStorage.setItem(KEY, trimmed)
  else sessionStorage.removeItem(KEY)
}

export function clearAdminToken(): void {
  sessionStorage.removeItem(KEY)
}
