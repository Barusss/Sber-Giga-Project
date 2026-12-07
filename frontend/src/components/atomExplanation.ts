import type {AnalysisTrace} from './AnalysisQuality'

export type AtomResult = NonNullable<AnalysisTrace['znp_atom_results']>[number]
type AtomTrace = NonNullable<AnalysisTrace['agent_runs']>[number]
export type AtomRole = 'primary' | 'recovered' | 'metadata' | 'uncertain' | 'unclassified'

const outcomeLabels: Record<string,string> = {
  accepted_links: 'Найдены связи с ТУ',
  no_links: 'Связи с ТУ не найдены',
  rejected_links: 'Предложенные связи отклонены',
  model_error: 'Ошибка основного запроса к DeepSeek',
  targeted_error: 'Ошибка дополнительного поиска',
  audit_error: 'Ошибка проверки противоречий',
  audit_uncertain: 'Проверка противоречий не дала однозначного ответа',
  model_skipped: 'Основной запрос пропущен после ошибки',
  request_limit: 'Достигнут лимит запросов',
  invalid_response: 'Ответ DeepSeek не удалось обработать',
  no_candidates: 'Поиск не нашёл кандидатов ТУ',
  not_checked: 'Основная проверка не завершена',
  secondary_source_candidate: 'Дополнительный источник',
}

const problemSteps: Record<string,string> = {
  llm_fallback: 'Основной запрос к DeepSeek завершился ошибкой.',
  matching_budget: 'Достигнут лимит запросов основного поиска.',
  invalid_response: 'Ответ DeepSeek не прошёл проверку формата или доказательств.',
  context_limit: 'Текст слишком длинный для автоматической проверки без обрезки источника.',
  targeted_error: 'Дополнительный поиск завершился ошибкой.',
  targeted_budget: 'Достигнут лимит запросов дополнительного поиска.',
  targeted_invalid_response: 'Ответ дополнительного поиска не удалось обработать.',
  audit_error: 'Проверка противоречий завершилась ошибкой.',
  audit_uncertain: 'Проверка противоречий оставила сомнения.',
}
const failedOutcomes = new Set(['model_error','targeted_error','audit_error','audit_uncertain',
  'model_skipped','request_limit','invalid_response','not_checked'])

export function explainAtom(atom:AtomResult, trace?:AnalysisTrace|null, run?:AtomTrace) {
  // Source recovery classifies source fragment IDs, not generated atom IDs.
  // Never infer a saved role from the visible text or from one of several sources.
  const sourceIds = [...new Set((atom.sources || []).map(s => s.fragment_id).filter(Boolean))]
  const fragmentId = sourceIds.length === 1 ? sourceIds[0] :
    sourceIds.length === 0 ? atom.fragment_id : undefined
  const recordedRole = fragmentId ? trace?.source_recovery?.roles?.[fragmentId] : undefined
  const outcome = run?.outcome || atom.outcome || ''
  const secondary = recordedRole === 'metadata' || recordedRole === 'uncertain' ||
    outcome === 'secondary_source_candidate' ||
    (recordedRole !== 'technical' && !atom.model_checked && atom.candidates_count === 0 &&
      (atom.warnings || []).includes('source_role_requires_review'))
  let role:AtomRole = 'primary'
  if (recordedRole === 'metadata') role = 'metadata'
  else if (recordedRole === 'uncertain') role = 'uncertain'
  else if (recordedRole === 'technical') role = 'recovered'
  else if (secondary) role = 'unclassified'

  const roleLabel = {
    primary:'Техническое положение · основной набор',
    recovered:'Техническое положение · найдено при классификации',
    metadata:'Служебный текст · по оценке модели',
    uncertain:'Дополнительный источник · роль не определена',
    unclassified:'Дополнительный источник · роль не сохранена',
  }[role]
  const roleDetail = {
    primary:'Выделено структурным алгоритмом для основного сопоставления ЗнП → ТУ.',
    recovered:'DeepSeek классифицировал исходный фрагмент как технический, после чего он включён в основной поиск.',
    metadata:'DeepSeek классифицировал фрагмент как служебный. Он не включён в обязательный основной поиск, но сохранён для дополнительного поиска и контроля противоречий.',
    uncertain:'DeepSeek не смог однозначно определить назначение фрагмента. Он сохранён для дополнительного поиска и требует уточнения роли.',
    unclassified:'Подтверждённая роль фрагмента отсутствует в сохранённой диагностике. Он сохранён как дополнительный источник; это не означает сбой основного поиска.',
  }[role]
  const problems = [...new Set((run?.steps || []).map(step => problemSteps[step.tool || '']).filter(Boolean))]
  if (failedOutcomes.has(outcome) && outcome !== 'not_checked' && !problems.length) {
    problems.push((outcomeLabels[outcome] || 'Есть ограничения проверки')+'.')
  }
  if (atom.error && !problems.length) problems.push('Есть ошибка проверки. Подробность сохранена в диагностике.')

  let title = ''
  let detail = ''
  let tone:'neutral'|'support'|'warning'|'conflict' = 'neutral'
  const hasLinks = atom.links.length > 0
  if (hasLinks) {
    title = 'Найдены связи с требованиями ТУ'
    detail = 'Ниже — проверенные связи. Они не являются итоговым решением по всему требованию.'
    if (atom.links.some(link => link.relation === 'conflicts')) {
      title = 'Обнаружены возможные противоречия с ТУ'
      detail = 'Откройте доказательства и связанные требования ТУ для проверки инженером.'
      tone = 'conflict'
    } else if (atom.links.some(link => link.relation === 'partial')) {
      title = 'Есть частичные подтверждения требований ТУ'
      detail = 'Часть условий или контекста требует уточнения; найденные связи показаны ниже.'
      tone = 'warning'
    } else if (atom.links.every(link => link.relation === 'supports')) {
      title = 'Найдены подтверждающие связи с ТУ'
      tone = 'support'
    }
    if (secondary) detail += ' Связи найдены у дополнительного источника; его роль и доказательства следует рассматривать отдельно.'
  } else if (role === 'metadata') {
    title = 'Служебный текст — основная сверка не требуется'
    detail = 'Фрагмент сохранён для дополнительного поиска. Отсутствие связи не является ошибкой.'
  } else if (role === 'uncertain' || role === 'unclassified') {
    title = role === 'uncertain' ? 'Нужно уточнить назначение фрагмента' : 'Назначение фрагмента не подтверждено'
    detail = 'Основной поиск для дополнительного источника не обязателен. Пока нет проверенных связей с ТУ; это не вывод о несоответствии.'
    tone = 'warning'
  } else if (problems.length || failedOutcomes.has(outcome)) {
    title = problems[0]?.replace(/\.$/,'') || outcomeLabels[outcome] || 'Основная проверка не завершена'
    detail = 'Проверенных связей пока нет. Причина или ограничение указаны в диагностике; это не вывод о несоответствии.'
    tone = 'warning'
  } else if (outcome === 'rejected_links' || (atom.proposed_links ?? 0) > 0) {
    title = 'Предложенные связи не прошли проверку'
    detail = 'Модель предложила соответствия, но сервер не принял доказательства. Причины отклонения доступны в диагностике.'
    tone = 'warning'
  } else if (outcome === 'no_candidates') {
    title = 'Поиск не нашёл кандидатов ТУ'
    detail = 'Для основного сопоставления не было подходящих кандидатов. Отсутствие связи не означает несоответствие.'
  } else if (atom.model_checked || atom.targeted_checked || atom.audit_checked) {
    title = 'Проверенных связей с ТУ не найдено'
    detail = 'В рассмотренных кандидатах доказательства не найдены. Это не означает, что во всём документе нет соответствий.'
  } else {
    title = 'Основная проверка не подтверждена'
    detail = 'В сохранённом результате нет сведений о завершённом сопоставлении. Причину нельзя определить по этим данным.'
    tone = 'warning'
  }

  const primarySearch = secondary
    ? 'Основной поиск: не предусмотрен для дополнительного источника.'
    : atom.model_checked
      ? 'Основной поиск: получен и обработан ответ DeepSeek.'
      : outcome === 'no_candidates'
        ? 'Основной поиск: кандидаты ТУ не найдены; запрос не требовался.'
        : 'Основной поиск: нет обработанного ответа DeepSeek.'
  return {role, roleLabel, roleDetail, secondary, title, detail, tone, problems,
    primarySearch, canRecheck: role !== 'metadata' || hasLinks}
}
