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


def build_payload(rows, fragments_by_id=None, *, promote_points=False):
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
    return {"phase": "matching", "znp_atoms": atoms,
            "tu_candidates": tu, "source_pool": source_pool, "text_pool": text_pool}


def encode_payload(rows, fragments_by_id=None, *, promote_points=False):
    return json.dumps(build_payload(rows, fragments_by_id, promote_points=promote_points),
                      ensure_ascii=False, separators=(",", ":"))


def prepare_group_request(rows, fragments_by_id=None, *, promote_points=False, compact_format=False):
    prompt = group_prompt(rows)
    if not compact_format:
        return prompt, encode_payload(rows, fragments_by_id, promote_points=promote_points), None
    payload = build_payload(rows, fragments_by_id, promote_points=promote_points)
    encoded, ids = compact_request(payload, records=True)
    return prompt + ID_PROMPT + POOL_PROMPT, encoded, ids


def fit_reason(rows, fragments_by_id=None, *, promote_points=False, compact_format=False):
    """Conservative context reservation and estimated answer size, not atom caps.

    UTF-8 bytes overestimate token usage for the configured DeepSeek model.
    The actual tokenizer is deliberately not loaded or downloaded at runtime.
    """
    if compact_format:
        prompt = group_prompt(rows) + ID_PROMPT + POOL_PROMPT
        max_bytes = (settings.requirements_grouped_context_tokens - len(prompt.encode("utf-8"))
                     - 256 - settings.deepseek_max_tokens)
        if not compact_fits(build_payload(rows, fragments_by_id, promote_points=promote_points), max_bytes):
            return "context_budget"
    else:
        prompt, payload, _ = prepare_group_request(rows, fragments_by_id, promote_points=promote_points)
        reserved = (len(prompt.encode("utf-8")) + len(payload.encode("utf-8"))
                    + 256 + settings.deepseek_max_tokens)
        if reserved > settings.requirements_grouped_context_tokens:
            return "context_budget"
    # Allow a singleton to attempt the normal output limit. Longer responses
    # are handled by the existing truncation/checkpoint path.
    expected_output = 100 + sum(80 + 120 * min(1, len(candidates))
                                for _, candidates, _ in rows)
    if len(rows) > 1 and expected_output > settings.deepseek_max_tokens:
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
