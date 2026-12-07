"""Group primary ZnP matching without changing atom-level retrieval or evidence."""
from __future__ import annotations

import json
import re
from collections import Counter

GROUP_PROMPT = """Проверь положения одного раздела ЗнП на соответствие ТУ.
Каждый атом ЗнП имеет собственный ID, список ранжированных candidate_ids
и context_candidate_ids. Тексты ТУ переданы единожды в tu_candidates;
source_pool содержит исходные фрагменты, на которые указывают source_ids
и context_source_ids. Сохраняй границы атомов и исходных цитат.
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
Роль metadata только для явно служебного текста; context — для заголовков
и условий, смысл которых раскрывается в других положениях. При сомнении
выбери uncertain или technical. Не объявляй технические условия метаданными
только потому, что подходящих ТУ нет. Для metadata/context без связей
верни пустой links и search_more=false. Если не хватает кандидатов для
технического положения, search_more=true. Не делай окончательный вывод
о полноте покрытия ТУ из ограниченного списка кандидатов.
"""

MAX_ATOMS = 8
MAX_INPUT_BYTES = 48_000
ROLES = {"technical", "context", "metadata", "uncertain"}


def _number(atom):
    match = re.match(r"^(\d+(?:\.\d+)*)(?=$|[\s.#)])", atom.clause_number)
    return tuple(map(int, match.group(1).split("."))) if match else ()


def _scope(atom):
    """Use explicit structural scope, never just the first number globally."""
    path = (atom.section_path or "").strip()
    number = _number(atom)
    if not path:
        return None
    parts = path.split(" / ")
    if number:
        # Use the actual ancestor heading for this numbered section, if known.
        for index, part in enumerate(parts):
            match = re.match(r"^\s*(?:раздел\s+)?(\d+)(?=$|[.\s)])", part, re.I)
            if match and int(match.group(1)) == number[0]:
                return (tuple(parts[:index + 1]), number[0])
        return (tuple(parts), number[0])
    return (tuple(parts), None)


def section_groups(atoms, fragments_by_id=None):
    """Contiguous groups; numbering resets and unknown scope are boundaries."""
    group = []
    previous_number = ()
    previous_scope = None
    for atom in atoms:
        scope, number = _scope(atom), _number(atom)
        if scope is not None and fragments_by_id is not None:
            fragments = [fragments_by_id.get(source.get("fragment_id"))
                         for source in atom.sources]
            table_ids = {getattr(fragment, "container_id", None)
                         for fragment in fragments
                         if getattr(fragment, "block_type", None) == "table_row"}
            if None in table_ids or len(table_ids) > 1:
                scope = None
            else:
                scope = (scope, tuple(sorted(table_ids)))
        if group and (scope is None or scope != previous_scope
                      or (number and previous_number and number < previous_number)
                      or len(group) >= MAX_ATOMS):
            yield group
            group = []
        group.append(atom)
        previous_scope, previous_number = scope, number
    if group:
        yield group


def build_payload(rows):
    """rows: (atom, ranked candidates, neighboring candidates)."""
    source_pool = {}
    source_keys = {}
    tu = {}
    atoms = []

    def refs(sources):
        ids = []
        for source in sources or []:
            key = json.dumps(source, ensure_ascii=False, sort_keys=True)
            if key not in source_keys:
                sid = f"s{len(source_keys) + 1}"
                source_keys[key] = sid
                source_pool[sid] = source
            ids.append(source_keys[key])
        return list(dict.fromkeys(ids))

    for atom, candidates, context in rows:
        atoms.append({
            "id": atom.id, "clause_number": atom.clause_number,
            "text": atom.text, "section_path": atom.section_path,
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
                    "text": item["text"], "section_path": item.get("section_path"),
                    "source_ids": refs(item.get("sources")),
                    "context_source_ids": refs(item.get("context_sources")),
                    "warnings": item.get("warnings", []),
                }
    return {"phase": "matching", "znp_atoms": atoms,
            "tu_candidates": tu, "source_pool": source_pool}


def encode_payload(rows):
    return json.dumps(build_payload(rows), ensure_ascii=False)


def fits(rows):
    return len(encode_payload(rows).encode("utf-8")) <= MAX_INPUT_BYTES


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
    def __init__(self, future, atom_id):
        self.future = future
        self.atom_id = atom_id

    def result(self):
        return self.future.result().get(self.atom_id)
