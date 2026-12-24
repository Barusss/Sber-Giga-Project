# Каталог экспериментов

| Эксперимент | SHA | Дата UTC | Модель и режим | Корпус и полнота | Оценка |
|---|---|---|---|---|---|
| Standard финальный | `3c245d03a327a9367effb6347a02b2d53b669be3` | 2026-12-23T08:49:33.756020+00:00 — 2026-12-23T09:00:58.281761+00:00 | deepseek-flash, thinking off, grouped, source recovery, parallelism 100 | H01–H10, 10/10, 188 позиций | Независимая разметка, строгие итоги и HITL |
| Standard предыдущий | `8912be1762c5ab0057f8e0511327b6aa1867bd71` | 2026-12-23T07:34:51.979845+00:00 — 2026-12-23T07:43:33.944441+00:00 | deepseek-flash, сохранённая конфигурация expanded-evaluation | H01–H10, 9/10 завершено, 176 оценены | Та же разметка для общих 176 |
| Expert финальный | `3c245d03a327a9367effb6347a02b2d53b669be3` | 2026-12-23T09:03:03.733168+00:00 | deepseek-flash, tools-independent, thinking off, max_tokens 6000 | s01, 4 положения, ответ получен | 6/6 ID+relation, 0/6 точных цитат, 0 вызовов |
| Tool Calling контроль подготовлен, не выполнен | `3c245d03a327a9367effb6347a02b2d53b669be3` | 2026-12-23, dry-run | deepseek-flash, thinking off, max_tokens 5000, без повторов | 2 существующих кейса, 4 HTTP максимум | N/A, новые HTTP 0, резерв 48 953/50 000 токенов |
| Offline replay | `3c245d03a327a9367effb6347a02b2d53b669be3` | N/A | Без модели, повторная валидация | 30 выбранных partial и 19 позиций противоречий | Сохранённые ответы, не новый платный прогон |

## Исторические серии

Для серий ниже SHA и дата не подтверждены сохранёнными сводками. Модель и ограничения указываются только там, где они записаны. Метрики разных серий не объединяются в прямое сравнение.

| Серия | Модель / режим | Корпус | Полнота |
|---|---|---|---|
| tools6 | deepseek-flash, thinking disabled | matching-011, 10.5 | DeepSeekResponseError; новых HTTP 1, повторно использовано 0 |
| tools7 | deepseek-flash, thinking disabled | matching-011, 10.5 | DeepSeekResponseError; новых HTTP 1, повторно использовано 1 |
| tools8 | deepseek-flash, thinking disabled | matching-011, 10.5 | semantic/structural check failed; новых HTTP 1, повторно использовано 0 |
| matching-benchmark-stage1-results | N/A, conflict-first, thinking, tools-independent | 9 пакетов | 25/27 ответов |
| matching-benchmark-stage2-results | N/A, thinking | 2 пакетов | 1/2 ответов |
| matching-benchmark-stage3-results | N/A, plain | 9 пакетов | 9/9 ответов |
| matching-benchmark-stage4-results | N/A, checklist, unpooled | 9 пакетов | 17/18 ответов |
| matching-benchmark-stage5-results | N/A, checklist, tools-native, tools-thinking, tools-thinking-independent | 4 пакетов | 10/10 ответов |

Источники — соответствующие `summary.json` и `plan.json` из исторических архивов. Статус answered означает получение ответа, а не семантический успех. При возобновлении расход новых запросов отделён от повторно использованных.
