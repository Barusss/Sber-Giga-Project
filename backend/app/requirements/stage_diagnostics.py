"""Aggregate stage outcomes without exposing engineering source text."""
from collections import Counter


def requirement_stage_summary(response):
    counts = Counter()
    coverage_reasons = Counter()
    source_reasons = Counter()
    for item in response.checked_requirements:
        counts["requirements"] += 1
        details = item.validation_details or {}
        checks = details.get("obligation_coverage", [])
        matches = details.get("matches", [])
        if matches:
            counts["with_validated_links"] += 1
        else:
            counts["without_validated_links"] += 1
        counts["conditions"] += len(checks)
        for check in checks:
            if check.get("checked"):
                counts["conditions_checked"] += 1
            if check.get("status") == "fulfilled":
                counts["conditions_fulfilled"] += 1
            coverage_reasons.update(check.get("blocking_reasons") or [])
        if checks and all(c.get("status") == "fulfilled" for c in checks):
            counts["all_conditions_fulfilled"] += 1
        if details.get("contradiction_audit", {}).get("complete"):
            counts["contradiction_audit_complete"] += 1
        blocked = False
        for key in ("source_coverage", "tu_source_coverage"):
            if details.get(key + "_incomplete"):
                blocked = True
                source_reasons[key + ":" + details.get(key + "_block_reason", "unspecified")] += 1
        if blocked:
            counts["source_blocked"] += 1
        status = getattr(item.status, "value", item.status)
        counts["final_" + status] += 1
    return {"counts": dict(counts), "coverage_blocking_reasons": dict(coverage_reasons),
            "source_blocking_reasons": dict(source_reasons)}
