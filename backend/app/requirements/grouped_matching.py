"""Group primary ZnP matching without changing atom-level retrieval or evidence."""
from __future__ import annotations

import json
import re
from collections import Counter

from app.core.config import settings
from app.requirements.compact_payload import ID_PROMPT, POOL_PROMPT, compact_fits, compact_request

GROUP_PROMPT = """Проверь положения одного раздела ЗнП на соответствие ТУ.
Каждый атом ЗнП имеет собственный ID, список ранжированных candidate_ids
и context_candidate_ids. Тексты ТУ переданы единожды в tu_candidates;
source_pool содержит исходные фрагменты, на которые указывают source_ids
и context_source_ids. Все полные тексты хранятся в text_pool; поле text_id
указывает на дословный текст соответствующего атома, ТУ или фрагмента.
section_path, source_ids и table_container_ids определяют собственный
контекст каждой строки. Совместное присутствие в запросе не доказывает
общность оборудования, таблицы или области применимости.
Сохраняй границы атомов и исходных цитат.
Рассмотри весь раздел как контекст, но для каждого атома связывай только
его собственные candidate_ids и context_candidate_ids. Не переноси
числа, условия, исключения, отрицания и оборудование из соседнего атома.
Верни строго JSON {"links": [ ... ]}, ровно один объект на каждый atom_id:
{"atom_id":"ID", "role":"technical|context|metadata|uncertain",
 "role_reason":"краткое объяснение", "search_more":false,
 "links":[{"requirement_id":"ID ТУ","relation":"supports|conflicts|partial",
 "tu_quote":"дословная непрерывная цитата ТУ",
 "znp_quote":"дословная непрерывная цитата именно этого атома ЗнП",
 "confidence":0.0,"reasoning":"краткое объяснение"}]}.
Цитата должна быть подстрокой и текста атома/ТУ, и одного его исходного
фрагмента (если он передан); znp_quote максимум 600 символов.
Для точной привязки предпочтительно верни tu_source_id и znp_source_id
из source_ids именно выбранного кандидата и текущего атома.
Если весь исходный фрагмент является подходящим коротким доказательством
(до 600 символов), цитату можно не повторять: сервер возьмёт её по ID.
Если нужен только отрывок длинного фрагмента, дополнительно верни
tu_quote/znp_quote как точную непрерывную подстроку указанного фрагмента.
context_source_ids и point_source_ids не дают права цитировать другой пункт.
Не склеивай цитаты из разных строк, не выдумывай ID.
Для каждого атома сначала прочитай его полный текст по text_id, затем
проверь ВСЕ существенные самостоятельные требования: числа, пределы,
категории, состав оборудования, обязательные и запрещённые решения.
Проверь все его разрешённые кандидаты, включая первый в ТОП-6. Не прекращай
поиск после одного совпадения. Не используй цитату соседнего атома.
supports — подтверждена именно та же техническая обязанность;
partial — доказана конкретная часть той же обязанности, остальные условия
не подтверждены; conflicts — несовместимые условия для того же объекта и
режима. Если нет конкретной общей обязанности, верни links: []. Общий ГОСТ,
слово «проект», сходная тематика или отсутствие сведений не являются partial.
Ссылка на ГОСТ без утверждения о соблюдении не доказывает соответствие.
Различай требуемый минимальный диапазон регулирования и допустимые пределы:
расширение первого само по себе не доказывает противоречие.
Роль metadata только для явно служебного текста; context — для чистого
заголовка или условия без самостоятельной обязанности. Если после заголовка
есть технические параметры, перечень оборудования или обязательные решения,
весь атом остаётся technical/uncertain. При сомнении выбери uncertain. Не объявляй технические условия метаданными
только потому, что подходящих ТУ нет. Для metadata/context без связей
верни пустой links и search_more=false. Если не хватает кандидатов для
технического положения, search_more=true. Не делай окончательный вывод
о полноте покрытия ТУ из ограниченного списка кандидатов.
"""

POINT_PROMPT = """
point_source_ids у кандидата ТУ указывают на полный доступный исходный пункт
и его контекст. Сначала прочитай его для определения оборудования и режима.
Не цитируй соседний текст как доказательство данного requirement_id.
Каждая связь по-прежнему требует цитату из собственного текста и source_ids.
"""


CONDITION_PROMPT = """
Проверка составного положения: сначала прочитай весь атом и исходный пункт ТУ,
затем последовательно проверь каждую самостоятельную характеристику, а не только
первое совпадение. Отдельно сопоставь тип оборудования, состав, режим, каждое
число с единицей и допуском, обязательные функции, запреты и исключения.
Проверь также кандидатов из context_candidate_ids: они самостоятельные требования,
а не только справочный текст. Найденное совпадение по типу или комплектности
не отменяет проверку других характеристик. Если одна характеристика совпадает,
а другая противоречит ТУ, верни ОБЕ отдельные связи с точными парными цитатами,
даже если requirement_id одинаков. Не смешивай разные объекты или режимы.
Поля review_parts — дословные части атома для контроля чтения, НЕ новые
самостоятельные требования. Учитывай общий контекст и зависимые условия.
Для technical/uncertain атома с review_parts добавь в его объект ответа
"part_checks":[{"part":1,"status":"linked|not_found|uncertain|context"}, ...].
Верни ровно одну отметку на каждый номер part. linked означает, что есть
хотя бы одна конкретная связь с цитатой из этой части, не полное соответствие.
not_found — проверены доступные кандидаты, сопоставимая связь не найдена;
uncertain — часть не удалось уверенно проверить; context — только пояснение
без самостоятельного технического условия. Не помечай технический параметр
как context. Не выдумывай цитаты ради заполнения списка. Даже без review_parts
проверяй все характеристики. search_more=true, если для оставшегося технического
условия нужны другие кандидаты ТУ; одно найденное совпадение не причина
остановиться. Не запрашивай новый поиск, если он заведомо не поможет.
"""


CONFLICT_FIRST_PROMPT = """
Начни с поиска технических ПРОТИВОРЕЧИЙ, затем ищи подтверждения.
Для каждого атома прочитай собственные тексты всех доступных кандидатов,
включая context_candidate_ids, а не только первый найденный фрагмент.
Сопоставляй характеристики одного и того же объекта и режима: числовые
значения, единицы, допуски, состав, типы оборудования, функции и ограничения.
Совпадение одной характеристики не компенсирует расхождение другой.
Верни отдельные связи с точными парными цитатами для каждого обнаруженного
различия и совпадения, в том числе несколько связей с одним requirement_id.
Если принадлежность различия одному объекту или режиму неясна, сохрани
релевантные цитаты как partial и объясни неопределённость. Отсутствие
параметра само по себе не противоречие. Не выдумывай связи и не цитируй
справочный родительский контекст вместо собственного текста требования.
search_more=true только когда для оставшегося технического условия
необходимо найти другие кандидаты, а не просто прочитать уже переданные.
"""


def review_parts(text):
    # Reading anchors only. No classification or verdict is made by this split.
    # Preserve the complete atom, including punctuation and all dependencies.
    parts = [part.strip() for part in re.split(
        r"[;•\r\n]+|(?<=[.!?])\s+(?=[А-ЯЁA-Z])", text) if part.strip()]
    return parts if len(parts) > 1 else []


def add_review_parts(payload):
    pool = payload["text_pool"]
    ids = {value: key for key, value in pool.items()}
    for atom in payload["znp_atoms"]:
        parts = review_parts(pool[atom["text_id"]])
        if parts:
            rows = []
            for index, part in enumerate(parts, 1):
                if part not in ids:
                    ref = f"t{len(pool)+1}"
                    ids[part] = ref
                    pool[ref] = part
                rows.append({"part": index, "text_id": ids[part]})
            atom["review_parts"] = rows
    return payload


def validate_part_checks(text, decision, source_links):
    """Check only response completeness and quote anchoring, never semantics."""
    parts = review_parts(text)
    if not parts or decision.get("role") in {"metadata", "context"}:
        return []
    raw = decision.get("part_checks")
    rows = [r for r in raw if isinstance(r, dict) and type(r.get("part")) is int] if isinstance(raw, list) else []
    counts = Counter(r["part"] for r in rows)
    by_part = {r["part"]: r.get("status") for r in rows if counts[r["part"]] == 1}

    def normalize(value):
        return " ".join(value.split()).casefold()

    quotes = [normalize(link["quote"]) for link in source_links
              if isinstance(link.get("quote"), str) and link["quote"].strip()]
    result = []
    for index, part in enumerate(parts, 1):
        status = by_part.get(index)
        if not isinstance(status, str) or status not in {"linked", "not_found", "uncertain", "context"}:
            status = "unreviewed"
        if status == "linked":
            normalized = normalize(part)
            if not any(q in normalized or normalized in q for q in quotes):
                status = "unreviewed"
        elif status == "context" and technical_content(part):
            status = "uncertain"
        result.append({"part": index, "text": part, "status": status})
    return result


def group_prompt(rows):
    return GROUP_PROMPT + (POINT_PROMPT if any(
        item.get("point_sources") for _, candidates, context in rows
        for item in [*candidates, *context]) else "")


ROLES = {"technical", "context", "metadata", "uncertain"}


def _number(value):
    match = re.match(r"^\s*(?:раздел\s+)?(\d+(?:\.\d+)*)(?=$|[\s.#):—–-])",
                     value or "", re.I)
    return tuple(map(int, match.group(1).split("."))) if match else ()


def table_containers(atom, fragments_by_id):
    return sorted({
        str(fragment.container_id or "unknown")
        for source in atom.sources
        if (fragment := (fragments_by_id or {}).get(source.get("fragment_id"))) is not None
        and getattr(fragment, "block_type", None) == "table_row"
    })


def _scope(atom, fragments_by_id):
    # A row's ordinal is not a section number. Prefer the actual heading path,
    # even when rows restart numbering or come from different tables.
    parts = [part.strip() for part in (atom.section_path or "").split(" / ")
             if part.strip()]
    for index, part in enumerate(parts):
        if re.match(r"^приложение\b", part, re.I):
            return ("appendix", *parts[:index + 1])
    for index, part in enumerate(parts):
        number = _number(part)
        if number:
            # Paths containing only 2.1 / 2.2 still belong to root 2.
            return ("numbered", *parts[:index], number[0])
    number = _number(atom.clause_number)
    if len(number) > 1 and not table_containers(atom, fragments_by_id):
        return ("numbered", *parts[:1], number[0])
    if parts:
        return ("heading", parts[0])
    return None


def _explicit_root_heading(atom):
    for part in (atom.section_path or "").split(" / "):
        if len(_number(part)) == 1:
            return part.strip()
    return None


def merge_related_groups(groups, fit_reason):
    """Coalesce adjacent packets without changing atom order or evidence permissions."""
    entries, rows, current = [], [], set()
    for block, items in groups:
        if not items:
            if entries:
                yield entries, rows
            yield block, items
            entries, rows, current = [], [], set()
            continue
        # A previous section may have been split into several packets. Only
        # candidates in the actual pending packet can reduce the next request.
        first = {c["requirement_id"] for c in items[0][1]}
        if entries and not current.intersection(first):
            yield entries, rows
            entries, rows, current = [], [], set()
        # Fill the unused room of the preceding related packet even if the
        # whole next section packet cannot fit. Preserve each row and rank.
        for entry, row in zip(block, items, strict=True):
            if rows and fit_reason([*rows, row]):
                yield entries, rows
                entries, rows, current = [], [], set()
            entries.append(entry)
            rows.append(row)
            current.update(c["requirement_id"] for c in row[1])
    if entries:
        yield entries, rows


def section_groups(atoms, fragments_by_id=None):
    """Group contiguous root sections, not their numbered children or tables.

    Unscoped material can share a request, without asserting a semantic
    parent. Original atom paths and warnings remain the source of truth.
    """
    group = []
    previous_scope = None
    root_heading = None
    for atom in atoms:
        scope = _scope(atom, fragments_by_id)
        heading = _explicit_root_heading(atom)
        # Unnumbered continuation/table rows inherit request placement only.
        if scope is None or (scope[0] == "heading" and previous_scope
                             and previous_scope[0] == "numbered"
                             and tuple(scope[1:]) == tuple(previous_scope[1:-1])):
            scope = previous_scope or ("unscoped",)
        if group and (scope != previous_scope or
                      (heading and root_heading and heading != root_heading)):
            yield group
            group = []
            root_heading = None
        group.append(atom)
        previous_scope = scope
        if heading:
            root_heading = heading
    if group:
        yield group


RANGE_PROMPT = """
Контракт доказательств v2: у владельца есть range_ids, каждый ID из
evidence_ranges обозначает [source_id, начало, конец] в исходной строке
source_pool[source_id] → text_pool[text_id] (границы полуоткрытые).
Предпочитай tu_range_id и znp_range_id из range_ids соответствующих
требования и атома. Для пары диапазонов цитаты не повторяй. При необходимости точного уточнения
факта можно передать уникальную дословную подстроку выбранного диапазона.
Для диапазонов
ограничение 600 символов не действует. Если нужно несколько доказательств,
верни несколько отдельных пар. Выбирай диапазон, содержащий сам факт,
а не название раздела. Перед решением прочитай целиком исходный фрагмент,
весь атом и контекст: отрицания, исключения, объект, условия и единицы
нельзя опускать выбором короткой части. Не считай весь длинный абзац
доказательством каждого требования автоматически. Если подходящего
диапазона нет, разрешены прежние точные цитаты с прежними ограничениями.
"""


def add_evidence_catalog(payload, fragments, documents, catalog):
    from app.requirements.evidence_ranges import source_candidates

    ranges = {}
    for side, owners in (
        ("tu", payload["tu_candidates"].items()),
        ("znp", ((row["id"], row) for row in payload["znp_atoms"])),
    ):
        document_id = documents.get(side)
        for owner_id, owner in owners:
            owner_sources = {}
            for sid in owner["source_ids"]:
                source = payload["source_pool"][sid]
                owner_sources[sid] = {
                    **source, "text": payload["text_pool"][source["text_id"]],
                }
            direct = {"id": owner_id, "sources": list(owner_sources.values())}
            owner["range_ids"] = []
            if not document_id:
                continue
            for entry in source_candidates(direct, side, document_id, fragments):
                parents = [sid for sid, source in owner_sources.items()
                           if source.get("fragment_id") == entry.fragment_id
                           and source.get("start_offset") == entry.parent_start
                           and source.get("end_offset") == entry.parent_end]
                if len(parents) != 1:
                    continue
                key = f"e{len(ranges) + 1}"
                ranges[key] = [parents[0], entry.start_offset - entry.parent_start,
                               entry.end_offset - entry.parent_start]
                catalog[key] = entry
                owner["range_ids"].append(key)
    payload["evidence_version"] = 2
    payload["evidence_ranges"] = ranges
    return payload


def _deduplicate_point_sources(payload):
    """Reuse richer source entries for identical read-only point context.

    Never merge direct or context source IDs: they carry provenance and
    evidence permissions. A full point entry may reference an existing
    entry only when every one of its original fields is preserved.
    """
    sources = payload["source_pool"]
    owners = [*payload["znp_atoms"], *payload["tu_candidates"].values()]
    protected = {sid for owner in owners
                 for field in ("source_ids", "context_source_ids")
                 for sid in owner.get(field, ())}
    by_fragment = {}
    for sid, source in sources.items():
        if sid in protected and source.get("fragment_id"):
            key = (source["fragment_id"], source["text_id"], source.get("page"))
            by_fragment.setdefault(key, []).append(sid)
    aliases = {}
    for sid, source in sources.items():
        if sid in protected or not source.get("fragment_id"):
            continue
        key = (source["fragment_id"], source["text_id"], source.get("page"))
        for target in by_fragment.get(key, ()):
            if all(k in sources[target] and sources[target][k] == v
                   for k, v in source.items()):
                aliases[sid] = target
                break
    if not aliases:
        return
    for owner in owners:
        if "point_source_ids" in owner:
            owner["point_source_ids"] = list(dict.fromkeys(
                aliases.get(sid, sid) for sid in owner["point_source_ids"]))
    for sid in aliases:
        del sources[sid]


def build_payload(rows, fragments_by_id=None, *, promote_points=False,
                  range_documents=None, range_catalog=None):
    """rows: (atom, ranked candidates, neighboring candidates)."""
    source_pool = {}
    source_keys = {}
    text_pool = {}
    text_keys = {}
    tu = {}
    atoms = []

    def text_ref(value):
        if value not in text_keys:
            tid = f"t{len(text_keys) + 1}"
            text_keys[value] = tid
            text_pool[tid] = value
        return text_keys[value]

    def refs(sources):
        ids = []
        for source in sources or []:
            key = json.dumps(source, ensure_ascii=False, sort_keys=True)
            if key not in source_keys:
                sid = f"s{len(source_keys) + 1}"
                source_keys[key] = sid
                source_pool[sid] = {
                    **{k: v for k, v in source.items() if k != "text"},
                    "text_id": text_ref(source.get("text", "")),
                }
            ids.append(source_keys[key])
        return list(dict.fromkeys(ids))

    for atom, candidates, context in rows:
        atoms.append({
            "id": atom.id, "clause_number": atom.clause_number,
            "text_id": text_ref(atom.text), "section_path": atom.section_path,
            "table_container_ids": table_containers(atom, fragments_by_id),
            "source_ids": refs(atom.sources),
            "context_source_ids": refs(atom.context_sources),
            "warnings": atom.warnings,
            "candidate_ids": [item["requirement_id"] for item in candidates],
            "context_candidate_ids": [item["requirement_id"] for item in context],
        })
        for item in [*candidates, *context]:
            rid = item["requirement_id"]
            if rid not in tu:
                tu[rid] = {
                    "clause_number": item["clause_number"],
                    "text_id": text_ref(item["text"]), "section_path": item.get("section_path"),
                    "source_ids": refs(item.get("sources")),
                    "context_source_ids": refs(item.get("context_sources")),
                    "warnings": item.get("warnings", []),
                    **({"point_source_ids": refs(item["point_sources"])} if item.get("point_sources") else {}),
                }
            elif promote_points and item.get("point_sources") and not tu[rid].get("point_source_ids"):
                # The same requirement may first appear as neighbouring context.
                # Upgrade only its context; original evidence permissions stay intact.
                tu[rid]["point_source_ids"] = refs(item["point_sources"])
    payload = {"phase": "matching", "znp_atoms": atoms,
               "tu_candidates": tu, "source_pool": source_pool, "text_pool": text_pool}
    _deduplicate_point_sources(payload)
    if range_documents is not None:
        add_evidence_catalog(payload, fragments_by_id or {}, range_documents,
                             {} if range_catalog is None else range_catalog)
    return payload


def resolve_source_quotes(reply, payload, *, range_catalog=None):
    """Resolve only the source IDs belonging to this atom and candidate.

    Legacy literal quotes stay supported. An invalid explicit source ID
    must not silently fall back to a different source or to a guessed quote.
    """
    from app.requirements.tools import _normalize_quote_text
    if not isinstance(reply, dict) or not isinstance(reply.get("links"), list):
        return reply
    atoms = {row["id"]: row for row in payload["znp_atoms"]}
    candidates = payload["tu_candidates"]
    sources, texts = payload["source_pool"], payload["text_pool"]
    for row in reply["links"]:
        if not isinstance(row, dict) or not isinstance(row.get("atom_id"), str):
            continue
        atom = atoms.get(row["atom_id"])
        if atom is None or not isinstance(row.get("links"), list):
            continue
        allowed = set(atom["candidate_ids"]) | set(atom["context_candidate_ids"])
        for link in row["links"]:
            if not isinstance(link, dict):
                continue
            # Only this resolver may attach typed server-owned ranges.
            link.pop("_resolved_ranges", None)
            rid = link.get("requirement_id")
            if not isinstance(rid, str) or rid not in allowed:
                continue
            owners = (("tu", candidates[rid]), ("znp", atom))
            explicit_ranges = any(side + "_range_id" in link for side, _ in owners)
            source_pair = (range_catalog is not None and all(
                side + "_source_id" in link and link.get(side + "_quote") is None
                for side, _ in owners))
            if explicit_ranges or source_pair:
                selected = []
                for side, owner in owners:
                    key = link.get(side + "_range_id")
                    if not explicit_ranges:
                        sid = link.get(side + "_source_id")
                        full = [k for k in owner.get("range_ids", [])
                                if payload["evidence_ranges"][k][0] == sid
                                and range_catalog[k].start_offset == range_catalog[k].parent_start
                                and range_catalog[k].end_offset == range_catalog[k].parent_end]
                        key = full[0] if len(full) == 1 else None
                    if (not isinstance(key, str) or key not in owner.get("range_ids", [])
                            or range_catalog is None or key not in range_catalog):
                        break
                    from app.requirements.evidence_ranges import narrow_range
                    entry = narrow_range(range_catalog[key], link.get(side + "_quote"))
                    if entry is None:
                        break
                    selected.append(entry)
                if len(selected) == 2:
                    link["_resolved_ranges"] = tuple(selected)
                    link["tu_quote"], link["znp_quote"] = (entry.text for entry in selected)
                    continue
                if explicit_ranges:
                    link["tu_quote"] = link["znp_quote"] = None
                    continue
                # Old source-ID-only replies with no verified catalogue
                # entry retain the original literal-quote contract.
            for side, owner in owners:
                key, quote_key = side + "_source_id", side + "_quote"
                if key not in link:
                    continue
                sid = link[key]
                if not isinstance(sid, str) or sid not in owner["source_ids"]:
                    link[quote_key] = None
                    continue
                text = texts[sources[sid]["text_id"]]
                quote = link.get(quote_key)
                if quote is None:
                    link[quote_key] = text if 0 < len(text.strip()) <= 600 else None
                elif (not isinstance(quote, str) or not quote.strip()
                      or _normalize_quote_text(quote) not in _normalize_quote_text(text)):
                    link[quote_key] = None
    return reply


def encode_payload(rows, fragments_by_id=None, *, promote_points=False):
    return json.dumps(build_payload(rows, fragments_by_id, promote_points=promote_points),
                      ensure_ascii=False, separators=(",", ":"))


def prepare_group_request(rows, fragments_by_id=None, *, promote_points=False, compact_format=False,
                          review_conditions=False, conflict_first=False, range_documents=None):
    prompt = group_prompt(rows)
    if range_documents is not None:
        prompt += RANGE_PROMPT
    if conflict_first:
        prompt += CONFLICT_FIRST_PROMPT
    if review_conditions:
        prompt += CONDITION_PROMPT
    payload = build_payload(rows, fragments_by_id, promote_points=promote_points,
                            range_documents=range_documents)
    if review_conditions:
        add_review_parts(payload)
    if not compact_format:
        return prompt, json.dumps(payload, ensure_ascii=False, separators=(",", ":")), None
    encoded, ids = compact_request(payload, records=True)
    return prompt + ID_PROMPT + POOL_PROMPT, encoded, ids


def fit_reason(rows, fragments_by_id=None, *, promote_points=False, compact_format=False,
               review_conditions=False, conflict_first=False, config=None, range_documents=None):
    """Conservative context reservation and estimated answer size, not atom caps.

    UTF-8 bytes overestimate token usage for the configured DeepSeek model.
    The actual tokenizer is deliberately not loaded or downloaded at runtime.
    """
    config = config if config is not None else settings
    if compact_format:
        prompt = (group_prompt(rows) + (RANGE_PROMPT if range_documents is not None else "")
                  + (CONFLICT_FIRST_PROMPT if conflict_first else "")
                  + (CONDITION_PROMPT if review_conditions else "") + ID_PROMPT + POOL_PROMPT)
        max_bytes = (config.requirements_grouped_context_tokens - len(prompt.encode("utf-8"))
                     - 256 - config.deepseek_max_tokens)
        payload = build_payload(rows, fragments_by_id, promote_points=promote_points,
                                range_documents=range_documents)
        if review_conditions:
            add_review_parts(payload)
        if not compact_fits(payload, max_bytes):
            return "context_budget"
    else:
        prompt, payload, _ = prepare_group_request(rows, fragments_by_id, promote_points=promote_points,
                                                   review_conditions=review_conditions, conflict_first=conflict_first,
                                                   range_documents=range_documents)
        reserved = (len(prompt.encode("utf-8")) + len(payload.encode("utf-8"))
                    + 256 + config.deepseek_max_tokens)
        if reserved > config.requirements_grouped_context_tokens:
            return "context_budget"
    # Allow a singleton to attempt the normal output limit. Longer responses
    # are handled by the existing truncation/checkpoint path.
    expected_output = 100 + sum(80 + 120 * min(1, len(candidates))
                                for _, candidates, _ in rows)
    if review_conditions:
        # Reserve checklist entries and possible additional evidence relations.
        expected_output += sum(100 * max(0, len(review_parts(atom.text))-1)
                               for atom, _, _ in rows)
    output_target = config.grouped_output_target
    if range_documents is not None:
        # Estimate the number of possible relations, not just atoms. This
        # is a scheduling heuristic, not a token/billing guarantee.
        expected_output = 160
        for atom, candidates, context in rows:
            pairs = len({item["requirement_id"] for item in [*candidates, *context]})
            parts = max(1, len(review_parts(atom.text)))
            possible = min(pairs * parts, max((pairs + 2) // 3, parts))
            expected_output += 100 + 110 * possible + 35 * parts
        output_target = min(output_target, int(config.deepseek_max_tokens * .8))
    if len(rows) > 1 and expected_output > output_target:
        return "output_budget"
    return None


def fits(rows, fragments_by_id=None):
    return fit_reason(rows, fragments_by_id) is None


_TECHNICAL_CONTENT = re.compile(
    r"\b(?:долж(?:ен|на|но|ны)|необходим\w*|обязательн\w*|"
    r"предусмотр\w*|обеспеч\w*|установить|запрещ\w*|"
    r"допуска\w*|не\s+менее|не\s+более)\b"
    r"|[<>≤≥±]\s*\d"
    r"|\d[\d.,]*\s*(?:%|(?:[км]?(?:вт|вар|ва|в)|гц|"
    r"т\s*/\s*ч|кг\s*/\s*ч|м[³3]\s*/\s*ч|мпа|кпа|бар|об\s*/\s*мин)\b)"
    r"|\b(?:гц|квт|мвт|кв|мвар|мва)\s*\|\s*[-−+<>≤≥±]?\s*\d"
    r"|\b(?:газов\w*\s+турбин\w*|паров\w*\s+турбин\w*|"
    r"кот[её]л[-\s]утилизатор\w*|турбогенератор\w*|трансформатор\w*)\b",
    re.IGNORECASE,
)


def technical_content(text):
    """Positive warning only: never classify a document as service text locally."""
    return bool(_TECHNICAL_CONTENT.search(text))


def split_reply(reply, expected_ids):
    """Missing/duplicate/malformed entries are retried separately, never skipped."""
    if not isinstance(reply, dict) or not isinstance(reply.get("links"), list):
        return {}
    expected = set(expected_ids)
    entries = [row for row in reply["links"] if isinstance(row, dict)
               and isinstance(row.get("atom_id"), str)]
    counts = Counter(row["atom_id"] for row in entries)
    result = {}
    for row in entries:
        aid = row["atom_id"]
        role = row.get("role")
        if (aid not in expected or counts[aid] != 1
                or not isinstance(role, str) or role not in ROLES
                or not isinstance(row.get("role_reason"), str)
                or not isinstance(row.get("links"), list)
                or not isinstance(row.get("search_more"), bool)):
            continue
        if role in {"metadata", "context"} and (row["links"] or row["search_more"]):
            # Inconsistent classification must not suppress technical matching.
            continue
        result[aid] = row
    return result


class AtomReply:
    """Reuse a single group future while exposing the existing per-atom interface."""
    def __init__(self, future, atom_id, group_size):
        self.future = future
        self.atom_id = atom_id
        self.group_size = group_size

    def result(self):
        return self.future.result().get(self.atom_id)
