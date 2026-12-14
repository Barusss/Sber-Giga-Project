"""Read-only, packet-scoped native tools for the focused matching experiment.

The LLM supplies existing local IDs, never arbitrary document paths or texts.
The numerical verifier supplies hints, not a semantic compliance verdict.
"""
from __future__ import annotations

import json
from time import perf_counter

from app.requirements.tools import tool_verify_engineering_params

MAX_PAIRS = 6


def _definition(name, description):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "additionalProperties": False,
                       "properties": {
                           "atom_id": {"type": "string", "description": "ID атома ЗнП из пакета"},
                           "requirement_ids": {"type": "array", "minItems": 1, "maxItems": MAX_PAIRS,
                                               "items": {"type": "string"},
                                               "description": "Допустимые ID ТУ этого атома"},
                       }, "required": ["atom_id", "requirement_ids"]},
    }}


MATCHING_TOOLS = [
    _definition("get_candidate_context",
                "Прочитать дословный текст выбранного атома ЗнП, требования ТУ и их исходные "
                "фрагменты без необходимости вручную раскрывать ссылки компактного пакета. "
                "Используй при составных или неоднозначных положениях."),
    _definition("verify_params",
                "Сравнить извлечённые числа, единицы, допуски и нормативные коды ТУ и ЗнП "
                "существующим числовым анализатором. Результат — подсказки для смысловой "
                "проверки, не доказательство соответствия или противоречия."),
]

TOOL_PROMPT = """
При необходимости используй доступные функции. Для составного положения,
где нужно проверить несколько самостоятельных характеристик, полезно
прочитать конкретные кандидаты через get_candidate_context и проверить
числа и допуски через verify_params. Выбирай только относящиеся к атому ID.
Параметры разных объектов могут отличаться закономерно, а числовой инструмент
не понимает все смысловые ограничения, поэтому решай по полным текстам
и режимам. Не ограничивайся подсказками числового инструмента: проверь
словесные требования к типам, составу и функциям оборудования.
Вызовы инструментов передавай через штатный tool_calls API, не через текст
JSON. За один раунд можно вызвать несколько функций. После инструментов
верни итоговый JSON основного задания. Не возвращай вымышленные доказательства.
"""


def expand_records(payload):
    pool = payload.get("record_pool", {})
    def expand(value):
        if isinstance(value, dict):
            if set(value) == {"record_ref"}:
                return expand(pool[value["record_ref"]])
            return {k: expand(v) for k, v in value.items()}
        if isinstance(value, list):
            return [expand(v) for v in value]
        return value
    return expand({k: v for k, v in payload.items() if k != "record_pool"})


class MatchingTools:
    """Use exactly the candidates and original source permissions of one packet."""

    def __init__(self, compact_payload):
        self.payload = expand_records(compact_payload)
        self.atoms = {row["id"]: row for row in self.payload["znp_atoms"]}
        self.requirements = self.payload["tu_candidates"]
        self.texts = self.payload["text_pool"]
        self.sources = self.payload["source_pool"]

    def text(self, row):
        return self.texts[row["text_id"]]

    def _checked_pairs(self, args):
        if not isinstance(args, dict) or set(args) != {"atom_id", "requirement_ids"}:
            raise ValueError("invalid_arguments")
        aid, rids = args["atom_id"], args["requirement_ids"]
        if (not isinstance(aid, str) or not isinstance(rids, list)
                or not 1 <= len(rids) <= MAX_PAIRS
                or not all(isinstance(rid, str) for rid in rids)
                or len(set(rids)) != len(rids)):
            raise ValueError("invalid_arguments")
        atom = self.atoms.get(aid)
        if atom is None:
            raise ValueError("unknown_atom")
        allowed = set(atom["candidate_ids"] + atom["context_candidate_ids"])
        if any(rid not in allowed or rid not in self.requirements for rid in rids):
            raise ValueError("candidate_outside_atom_scope")
        return atom, [(rid, self.requirements[rid]) for rid in rids]

    def get_candidate_context(self, atom, pairs):
        # Keep each original fragment only once in the tool result, while
        # separating quote sources from contextual sources.
        source_pool = {}
        def read(row):
            result = {"clause_number": row["clause_number"], "text": self.text(row)}
            for key in ("section_path", "warnings", "source_ids", "context_source_ids", "point_source_ids"):
                if key in row:
                    result[key] = row[key]
            for key in ("source_ids", "context_source_ids", "point_source_ids"):
                for sid in row.get(key, []):
                    if sid not in source_pool:
                        source = self.sources[sid]
                        source_pool[sid] = {**{k: v for k, v in source.items() if k != "text_id"},
                                            "text": self.text(source)}
            return result
        return {"atom_id": atom["id"], "znp": read(atom),
                "tu": [{"requirement_id": rid, **read(req)} for rid, req in pairs],
                "source_pool": source_pool,
                "note": "point_source_ids и context_source_ids поясняют контекст; цитаты должны относиться к собственному тексту и source_ids."}

    def verify_params(self, atom, pairs):
        return {"atom_id": atom["id"], "comparisons": [
            {"requirement_id": rid, "clause_number": req["clause_number"],
             "analysis": tool_verify_engineering_params(self.text(req), self.text(atom))}
            for rid, req in pairs],
            "note": "Числовые подсказки требуют проверки общего объекта и режима. "
                    "Отсутствие найденного расхождения не доказывает соответствие; "
                    "словесные функции анализатор не проверяет."}

    def execute(self, name, arguments):
        started = perf_counter()
        args = None
        try:
            if name not in ("get_candidate_context", "verify_params"):
                raise ValueError("unknown_tool")
            try:
                args = json.loads(arguments)
            except (TypeError, ValueError):
                raise ValueError("invalid_json_arguments") from None
            atom, pairs = self._checked_pairs(args)
            handler = self.get_candidate_context if name == "get_candidate_context" else self.verify_params
            output = handler(atom, pairs)
            report = {"tool": name, "success": True, "atom_id": atom["id"],
                      "requirement_ids": [rid for rid, _ in pairs]}
        except ValueError as exc:
            output = {"error": str(exc)}
            report = {"tool": name, "success": False, "error": str(exc)}
        except Exception as exc:
            # Do not expose source text or implementation details in errors.
            output = {"error": "execution_failed"}
            report = {"tool": name, "success": False, "error": type(exc).__name__}
        report["elapsed_ms"] = round((perf_counter() - started) * 1000, 3)
        return output, report
