// User-facing vocabulary. Keep machine keys in the API and raw diagnostics.
const phaseLabels: Record<string,string> = {
  matching:'Сопоставление ЗнП с ТУ', targeted:'Дополнительный поиск по ЗнП',
  coverage:'Подтверждение условий ТУ', contradictions:'Проверка возможных противоречий',
  atomization:'Выделение отдельных требований', source_recovery:'Уточнение пропущенных фрагментов',
  reading:'Чтение документов', preparing:'Подготовка документов', embedding:'Подбор похожих положений',
  verifying:'Сопоставление требований', audit:'Проверка возможных противоречий',
  persisting:'Подготовка замечаний', snapshot:'Сохранение результата', other:'Другой этап',
}
const reasonLabels: Record<string,string> = {
  invalid_relation:'Модель указала неизвестный вид соответствия',
  missing_quotes:'Модель не привела цитаты из обоих документов',
  tu_quote_not_in_clause:'Цитата ТУ не найдена в указанном требовании',
  znp_quote_not_in_atom:'Цитата ЗнП не найдена в указанном положении',
  znp_quote_not_atomic:'Цитата ЗнП объединяет разные исходные фрагменты',
  tu_quote_not_in_source:'Цитата ТУ не подтверждена исходным фрагментом',
  znp_quote_not_in_source:'Цитата ЗнП не подтверждена исходным фрагментом',
  structural_metadata_not_obligation:'Текст может быть заголовком или служебным сведением',
  insufficient_obligation_evidence:'Цитата недостаточна для автоматического подтверждения условия',
  invalid_link_shape:'Ответ модели имеет неверную структуру',
  unknown_candidate:'Модель указала положение вне переданного списка',
  duplicate_link:'Повтор уже принятого сопоставления',
  limit:'Достигнут лимит запросов',
  truncated:'Ответ модели не поместился в лимит длины',
  invalid_response:'Ответ модели не удалось обработать',
  model_unavailable:'Модель недоступна',
  context_limit:'Текст превышает допустимый размер запроса',
  technical:'Техническое требование', metadata:'Служебные сведения',
  context:'Контекст требования', uncertain:'Назначение текста неясно',
  disabled_by_config:'Этап отключён в настройках',
  no_candidates:'Поиск не нашёл подходящих положений',
  lexical:'Поиск по словам и параметрам', semantic:'Поиск по смысловому сходству',
}
const blockLabels: Record<string,string> = {
  paragraph:'Абзац', heading:'Заголовок', table_row:'Строка таблицы',
  table:'Таблица', text:'Текст', page:'Страница', list_item:'Пункт списка',
}
export const phaseLabel = (key:string) => phaseLabels[key] || 'Другой этап'
export const reasonLabel = (key:string) => reasonLabels[key] || 'Причина не расшифрована (см. технические данные)'
export const blockLabel = (key:string) => blockLabels[key] || 'Другой фрагмент'
export const channelLabel = (key:string) => reasonLabels[key] || 'Другой способ поиска'
