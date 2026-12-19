"""Offline diagnostic for a comparison export; never makes model requests.

Usage: PYTHONPATH=. python scripts/replay_condition_gates.py /path/to/requirements_diff.csv

Reuses persisted condition IDs and selected evidence; no new model judgments,
retrieval or source geometry are inferred. Reports aggregate transitions only.
"""
import argparse
from collections import Counter
import csv
import json
import sys

from app.requirements.coverage import TUObligation, coverage_scope_allows, validate_coverage_response
from app.requirements.schemas import TURequirement


def replay(rows, suffix):
    counts = Counter()
    for row in rows:
        details = json.loads(row["validation" + suffix])
        obligations = {o["id"]: o for o in details.get("obligations", [])}
        for check in details.get("obligation_coverage", []):
            counts["conditions"] += 1
            raw = obligations.get(check.get("obligation_id"))
            ids = check.get("evidence_ids")
            if not raw or not ids or not isinstance(check.get("model_covered"), bool) or not isinstance(
                    check.get("model_object_consistent"), bool):
                counts["not_replayable"] += 1
                continue
            obligation = TUObligation(**{**raw, "conditions": tuple(raw["conditions"]),
                                        "local_source_risks": tuple(raw.get("local_source_risks", []))})
            req = TURequirement(id=obligation.requirement_id, text=row["text"],
                                clause_number=row["clause"], category="other")
            catalog = [e for e in details.get("matches", [])
                       if e.get("relation") in {"supports", "partial"} and coverage_scope_allows(e)]
            if not set(ids).issubset({e["link_id"] for e in catalog}):
                counts["not_replayable"] += 1
                continue
            answer = dict(covered=check["model_covered"],
                          object_consistent=check["model_object_consistent"],
                          evidence_ids=ids, reasoning=check.get("reasoning", ""))
            result = validate_coverage_response(req, obligation, catalog, answer)
            counts["replayed"] += 1
            counts[check["status"] + " -> " + result["status"]] += 1
            counts.update("block:" + reason for reason in result.get("blocking_reasons", []))
    return dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("requirements_diff_csv")
    args = parser.parse_args()
    csv.field_size_limit(sys.maxsize)
    with open(args.requirements_diff_csv, encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    print(json.dumps({s: replay(rows, s) for s in ("9", "10")}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
