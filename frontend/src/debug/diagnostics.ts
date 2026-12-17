export type DiagnosticStatus = 'running' | 'success' | 'error'
export type DiagnosticKind = 'operation' | 'polling'

export type DiagnosticStep = {
  at: number
  message: string
}

export type DiagnosticEntry = {
  id: number
  kind: DiagnosticKind
  title: string
  detail: string
  history: DiagnosticStep[]
  status: DiagnosticStatus
  startedAt: number
  updatedAt: number
}

const MAX_ENTRIES = 100
let sequence = 0
let entries: DiagnosticEntry[] = []
const listeners = new Set<() => void>()

function publish() {
  for (const listener of listeners) listener()
}

function change(id: number, status: DiagnosticStatus, message: string) {
  const now = Date.now()
  entries = entries.map(entry => entry.id === id ? {
    ...entry,
    status,
    detail: message,
    updatedAt: now,
    history: [...entry.history, {at: now, message}]
  } : entry)
  publish()
}

export function beginDiagnostic(
  title: string,
  detail = '',
  options: {polling?: boolean} = {},
) {
  const id = ++sequence
  const now = Date.now()
  const entry: DiagnosticEntry = {
    id, kind: options.polling ? 'polling' : 'operation', title, detail,
    history: [{at: now, message: detail || 'Начало операции'}],
    status: 'running', startedAt: now, updatedAt: now
  }
  entries = [entry, ...entries].slice(0, MAX_ENTRIES)
  publish()

  return {
    step: (message: string) => change(id, 'running', message),
    success: (message: string) => change(id, 'success', message),
    error: (message: string) => change(id, 'error', message),
  }
}

export function subscribeDiagnostics(listener: () => void) {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

export function getDiagnostics() {
  return entries
}

export type DiagnosticGroup = DiagnosticEntry & {count: number}

function sameEvent(left: DiagnosticEntry, right: DiagnosticEntry): boolean {
  return left.title === right.title
    && left.status === right.status
    && left.detail === right.detail
    && left.kind === right.kind
}

export function groupDiagnostics(entries: DiagnosticEntry[]): DiagnosticGroup[] {
  const groups: DiagnosticGroup[] = []
  for (const entry of entries) {
    const previous = groups[groups.length - 1]
    if (previous && sameEvent(previous, entry)) {
      const newest = entry.updatedAt > previous.updatedAt ? entry : previous
      groups[groups.length - 1] = {
        ...previous,
        count: previous.count + 1,
        updatedAt: Math.max(previous.updatedAt, entry.updatedAt),
        history: newest.history,
      }
    } else {
      groups.push({...entry, count: 1})
    }
  }
  return groups
}

export function clearDiagnostics() {
  // Running operations remain visible so their final status is not lost.
  entries = entries.filter(entry => entry.status === 'running')
  publish()
}
