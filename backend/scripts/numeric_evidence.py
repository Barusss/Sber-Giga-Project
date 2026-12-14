"""Offline numeric evidence index for a compact matching packet.

Hints are not links or verdicts. Only own, source-backed quotes are indexed;
the original packet remains authoritative, including nonnumeric requirements.
No provider or database access in this module.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.requirements.matching_tools import expand_records
from app.requirements.tools import (
    _UNIT_SRC, _NUMBER_VALUE_RE, _canonical_unit, _verification_text,
    _verification_quantities, _verification_ranges, _verification_tolerances,
    _verification_lifetimes,
)

MAX_HINT_QUOTE_CHARS = 600
MAX_HINT_BYTES = 60_000
# Existing absolute-tolerance parser recognizes the percent sign, but for
# relative tolerances the physical unit can follow it. Extract only that
# unit for indexing; do not infer the numerical interval here.
_RELATIVE_UNIT = re.compile(
    r"(?<![\w.,])" + _NUMBER_VALUE_RE + r"\s*±\s*" + _NUMBER_VALUE_RE
    + r"\s*%\s*(?P<unit>" + _UNIT_SRC + r")(?![\w])"
)

HINT_PROMPT = """
numeric_evidence_hints — вспомогательный локальный индекс дословных числовых
строк, а не новые требования или готовые связи. Для каждого атома сначала
проверь числовые строки из znp_rows и соответствующие строки разрешённых
кандидатов из tu_rows по candidate_rows (индексы с нуля). Единица измерения
сама по себе не доказывает общность параметра, объекта или режима.
Если утверждаешь числовое совпадение или различие, обе выбранные цитаты
должны содержать доказательство именно этого утверждения, а не только
обозначение оборудования или другие числа из того же пункта. Если точная
цитата не найдена, не приписывай вывод другому требованию. Индекс неполон:
продолжай проверять все исходные кандидаты, словесные характеристики,
таблицы и условия по исходному пакету. Не принимай hints за разрешение
на цитирование вне source_ids; не возвращай индексы вместо цитат.
"""


def numeric_units(text):
    normalized = _verification_text(text)
    extracted = (
        _verification_quantities(normalized)
        + _verification_ranges(normalized)
        + _verification_tolerances(normalized)
        + _verification_lifetimes(normalized)
    )
    units = {row["unit"] for row in extracted if row.get("unit")}
    units.update(_canonical_unit(m.group("unit"))
                 for m in _RELATIVE_UNIT.finditer(normalized))
    return sorted(units - {"house_number", "1"})


def quote_sources(payload, item, quote):
    if not isinstance(quote, str) or not quote.strip():
        return []
    texts = payload["text_pool"]
    if quote not in texts[item["text_id"]]:
        return []
    return [sid for sid in item.get("source_ids", [])
            if quote in texts[payload["source_pool"][sid]["text_id"]]]


def numeric_rows(payload, item):
    rows = []
    seen = set()
    for line in payload["text_pool"][item["text_id"]].splitlines():
        quote = line.strip()
        # A long or reconstructed row remains in the original packet. It
        # is deliberately not represented as a source-backed hint.
        if not quote or len(quote) > MAX_HINT_QUOTE_CHARS or quote in seen:
            continue
        units = numeric_units(quote)
        if not units:
            continue
        sources = quote_sources(payload, item, quote)
        if not sources:
            continue
        seen.add(quote)
        rows.append({"quote": quote, "units": units, "source_id": sources[0]})
    return rows


def build_numeric_hints(compact_payload):
    payload = expand_records(compact_payload)
    requirements = payload["tu_candidates"]
    cached = {}
    tu_rows = {}
    atoms = []
    pairs_seen = 0
    pairs_with_shared_units = 0
    for atom in payload["znp_atoms"]:
        own = numeric_rows(payload, atom)
        units = {unit for row in own for unit in row["units"]}
        matches = {}
        # Scan the existing full ranked/context set, without changing its
        # order, adding candidates or searching other atoms' scopes.
        for rid in dict.fromkeys(atom["candidate_ids"] + atom["context_candidate_ids"]):
            pairs_seen += 1
            if rid not in cached:
                cached[rid] = numeric_rows(payload, requirements[rid])
            indexes = [i for i, row in enumerate(cached[rid])
                       if units.intersection(row["units"])]
            if indexes:
                pairs_with_shared_units += 1
                tu_rows[rid] = cached[rid]
                matches[rid] = indexes
        if own:
            atoms.append({"atom_id": atom["id"], "znp_rows": own, "candidate_rows": matches})
    return {"atoms": atoms, "tu_rows": tu_rows,
            "scan": {"atoms_seen": len(payload["znp_atoms"]),
                     "atoms_without_numeric_rows": len(payload["znp_atoms"]) - len(atoms),
                     "pairs_seen": pairs_seen, "requirements_seen": len(cached),
                     "pairs_with_shared_units": pairs_with_shared_units}}


def augment_packet(encoded):
    original = json.loads(encoded)
    if "numeric_evidence_hints" in original:
        raise ValueError("Numeric evidence hints already present.")
    hints = build_numeric_hints(original)
    hint_json = json.dumps(hints, ensure_ascii=False, separators=(",", ":"))
    hint_bytes = len(hint_json.encode("utf-8"))
    if hint_bytes > MAX_HINT_BYTES:
        raise ValueError("Numeric evidence hints exceed byte budget; no request permitted.")
    # Keep the original JSON fields, IDs and pools intact. No source or
    # hint truncation to fit the budget.
    updated = encoded.rstrip()[:-1] + ',"numeric_evidence_hints":' + hint_json + "}"
    check = json.loads(updated)
    if check.pop("numeric_evidence_hints") != hints or check != original:
        raise ValueError("Numeric evidence augmentation changed original packet.")
    return updated, hints, hint_bytes


def audit_quote_pairs(compact_payload, answer):
    """Audit the proposed quote pair, not the full clauses.

    Unit gaps are REVIEW flags only: conversion, qualitative obligations,
    equipment designations and context may require an engineer's judgment.
    No numeric flag can establish a semantic supports/conflicts verdict.
    """
    payload = expand_records(compact_payload)
    atoms = {row["id"]: row for row in payload["znp_atoms"]}
    findings = []
    for row in answer["links"]:
        aid = row["atom_id"]
        atom = atoms.get(aid)
        allowed = set(atom["candidate_ids"] + atom["context_candidate_ids"]) if atom else set()
        for index, link in enumerate(row["links"]):
            rid = link.get("requirement_id")
            finding = {"atom_id": aid, "link_index": index, "requirement_id": rid,
                       "relation": link.get("relation"), "issues": []}
            issues = finding["issues"]
            candidate = payload["tu_candidates"].get(rid)
            if rid not in allowed or candidate is None:
                issues.append("candidate_outside_scope")
            # Scope and source provenance are independent checks. A foreign
            # but known candidate can also carry a fabricated quote.
            tu_quote, znp_quote = link.get("tu_quote"), link.get("znp_quote")
            if candidate is not None and not quote_sources(payload, candidate, tu_quote):
                issues.append("tu_quote_not_in_own_source")
            if atom is not None and not quote_sources(payload, atom, znp_quote):
                issues.append("znp_quote_not_in_own_source")
            if not issues:
                tu_units = numeric_units(tu_quote)
                znp_units = numeric_units(znp_quote)
                finding.update(tu_units=tu_units, znp_units=znp_units)
                if tu_units and not znp_units and link.get("relation") == "partial":
                    # A partial link may document equipment presence without
                    # claiming that its numerical specification is covered.
                    finding["notices"] = ["partial_numeric_omission"]
                elif bool(tu_units) != bool(znp_units):
                    issues.append("numeric_evidence_one_sided")
                elif tu_units and not set(tu_units).intersection(znp_units):
                    issues.append("numeric_evidence_units_disjoint")
            findings.append(finding)
    return findings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True, help="Saved actual request-1.json")
    parser.add_argument("--response", type=Path, help="Saved raw response-1.json with local IDs")
    parser.add_argument("--out", type=Path, required=True, help="New private output JSON")
    args = parser.parse_args()
    request = json.loads(args.request.read_text(encoding="utf-8-sig"))
    encoded = request["messages"][1]["content"]
    updated, hints, size = augment_packet(encoded)
    result = {"hint_bytes": size, "original_bytes": len(encoded.encode("utf-8")),
              "augmented_bytes": len(updated.encode("utf-8")), "hints": hints}
    if args.response:
        response = json.loads(args.response.read_text(encoding="utf-8-sig"))
        answer = json.loads(response["choices"][0]["message"]["content"])
        result["findings"] = audit_quote_pairs(json.loads(encoded), answer)
    with args.out.open("x", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2)
    print(json.dumps({"hint_bytes": size, "atoms_with_numeric_rows": len(hints["atoms"]),
                      "scan": hints["scan"],
                      "links_reviewed": len(result.get("findings", [])),
                      "flagged_links": sum(bool(f["issues"]) for f in result.get("findings", [])),
                      "http_attempts": 0}, ensure_ascii=False))


if __name__ == "__main__":
    main()
