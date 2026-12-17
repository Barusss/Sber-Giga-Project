export type QueryUpdates = Record<string, string | null | undefined>

export function mergeQuery(
  current: URLSearchParams,
  updates: QueryUpdates,
): URLSearchParams {
  const next = new URLSearchParams(current)
  for (const [key, value] of Object.entries(updates)) {
    if (value === null || value === undefined || value === '') next.delete(key)
    else next.set(key, value)
  }
  return next
}
