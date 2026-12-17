const KEY = 'expertise.admin.token'
type Listener = () => void
const listeners = new Set<Listener>()

export function subscribeAdminAuth(listener: Listener): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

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
  for (const listener of listeners) listener()
}
