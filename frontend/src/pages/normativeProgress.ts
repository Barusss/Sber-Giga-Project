export type NormativeStepId = 'document' | 'extract' | 'check' | 'result'

export type NormativeStepInput = {
  selectedDocId: string
  extracting: boolean
  checking: boolean
  references: {codes: string[]} | null
  report: unknown | null
}

export function normativeStep(input: NormativeStepInput): NormativeStepId {
  const {selectedDocId, extracting, checking, references, report} = input
  if (!selectedDocId) return 'document'
  if (extracting) return 'extract'
  if (checking) return 'check'
  if (report != null) return 'result'
  if (references && references.codes.length > 0) return 'check'
  return 'extract'
}
