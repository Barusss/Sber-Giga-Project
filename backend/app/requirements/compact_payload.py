"""Lossless compact request format v2; aliases never escape model boundaries."""
from __future__ import annotations

import json
from collections import Counter

ID_FIELDS = frozenset({
    "id", "job_id", "atom_id", "claim_id", "requirement_id", "obligation_id", "link_id",
    "fragment_id", "document_id", "clause_id", "candidate_ids",
    "context_candidate_ids", "evidence_ids", "uncertain_ids", "obligation_ids", "allowed_evidence_ids",
})
SHARED_FIELDS = frozenset({
    "tu_requirement", "requirement", "obligation", "evidence", "znp_candidates",
    "candidates", "source_fragments", "context_sources", "requirements",
    "range_sources", "evidence_ranges", "range_ids", "section_path", "warnings",
    "conditions", "obligations", "mismatches", "point_source_ids", "context_source_ids", "source_ids",
})

ID_PROMPT = """
Все идентификаторы заданий, требований, атомов и доказательств в этом запросе
локальные (i1, i2 и т. д.). Возвращай именно переданные идентификаторы,
не восстанавливай UUID и не заменяй ими технические обозначения. Для каждого
задания разрешены только его собственные кандидаты и доказательства.
"""
POOL_PROMPT = """
record_pool содержит общие неизменённые объекты, массивы и строки.
{"record_ref":"r1"} означает полное значение record_pool["r1"].
Раскрой ссылки, в том числе вложенные, перед проверкой каждого задания.
Ссылки на text_pool сохраняют прежний смысл. Общий пул не расширяет список
разрешённых доказательств отдельного задания. Не возвращай ссылки на record_pool
вместо требуемого ответа.
"""


def encode_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class LocalIds:
    """Map only structural identifiers; leave text, clause numbers and equipment IDs intact."""

    def __init__(self):
        self.forward = {}
        self.reverse = {}

    def alias(self, value):
        if not isinstance(value, str):
            return value
        if value not in self.forward:
            key = f"i{len(self.forward) + 1}"
            self.forward[value] = key
            self.reverse[key] = value
        return self.forward[value]

    def _walk(self, value, convert):
        if isinstance(value, list):
            return [self._walk(v, convert) for v in value]
        if not isinstance(value, dict):
            return value
        result = {}
        for key, item in value.items():
            if key == "text_pool":
                result[key] = item
            elif key == "tu_candidates" and isinstance(item, dict):
                result[key] = {convert(k): self._walk(v, convert) for k, v in item.items()}
            elif key in ID_FIELDS:
                result[key] = [convert(v) for v in item] if isinstance(item, list) else convert(item)
            else:
                result[key] = self._walk(item, convert)
        return result

    def encode(self, payload):
        return self._walk(payload, self.alias)

    def decode(self, response):
        # Unknown aliases cannot be interpreted as genuine original IDs.
        return self._walk(response, lambda value: self.reverse.get(value)
                          if isinstance(value, str) else None)


def pool_records(payload):
    """Intern repeated complete records/arrays, not just their long text fields.

    Only actual repeated structures are pooled. A unique source remains inline,
    and no technical text, order, candidate or permission is removed.
    """
    counts = Counter()
    # Objects stay alive and immutable throughout this call. Reuse signatures
    # between counting and packing instead of serializing each subtree twice.
    signatures = {}

    def signature(value):
        key = id(value)
        if key not in signatures:
            signatures[key] = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return signatures[key]

    def collect(value, eligible=False):
        if eligible and isinstance(value, (dict, list, str)) and value:
            key = signature(value)
            if len(key) >= 80:
                counts[key] += 1
                # A repeated parent will be emitted once. Its children count
                # again only when also used outside that record.
                if counts[key] > 1:
                    return
        if isinstance(value, dict):
            for k, v in value.items():
                if k != "text_pool":
                    collect(v, k in SHARED_FIELDS)
        elif isinstance(value, list):
            for item in value:
                collect(item, eligible)

    collect(payload)
    records, keys = {}, {}

    def pack(value, eligible=False):
        if eligible and isinstance(value, (dict, list, str)) and value:
            key = signature(value)
            if counts[key] > 1:
                if key not in keys:
                    ref = f"r{len(keys) + 1}"
                    keys[key] = ref
                    records[ref] = children(value, eligible)
                return {"record_ref": keys[key]}
        return children(value, eligible)

    def children(value, eligible):
        if isinstance(value, dict):
            return {k: (v if k == "text_pool" else pack(v, k in SHARED_FIELDS))
                    for k, v in value.items()}
        if isinstance(value, list):
            return [pack(item, eligible) for item in value]
        return value

    result = pack(payload)
    if records:
        result["record_pool"] = records
    return result


def compact_fits(payload, max_bytes):
    """Exact fit decision; skip record pooling when the plain encoding fits.

    compact_request always chooses the smaller of plain and pooled encodings.
    The fast path therefore preserves all batch boundaries and fingerprints.
    """
    encoded = LocalIds().encode(payload)
    if len(encode_json(encoded).encode("utf-8")) <= max_bytes:
        return True
    return len(encode_json(pool_records(encoded)).encode("utf-8")) <= max_bytes


def compact_request(payload, *, records=False):
    ids = LocalIds()
    encoded = ids.encode(payload)
    plain = encode_json(encoded)
    if records:
        pooled = encode_json(pool_records(encoded))
        if len(pooled.encode("utf-8")) < len(plain.encode("utf-8")):
            return pooled, ids
    return plain, ids
