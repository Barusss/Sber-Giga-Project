"""Read-only interpretation of saved verification data, independent of human decisions."""
from collections import Counter

OUTCOMES = ("substantiated", "probable", "partial", "contradiction", "no_evidence", "incomplete")


def _grounded(link):
    # Retrieval-only candidates and rejected/review-only links do not establish relevance.
    return (link.get("relation") in {"supports", "partial"}
            and link.get("proposed_relation") != "conflicts"
            and link.get("coverage_scope_consistent", link.get("scope_consistent")) is not False
            and all(link.get(k) for k in ("link_id", "tu_quote", "quote", "tu_fragment_id", "fragment_id")))


def _condition_relevant(c):
    reasons = c.get("blocking_reasons") or []
    return (not {"object_mismatch", "link_scope_or_relation_invalid", "invalid_evidence_ids",
                 "technical_action_target_mismatch", "different_technical_subject",
                 "approval_party_mismatch", "approval_not_obtained"}.intersection(reasons)
            and (c.get("obligation_param_check") or {}).get("comparison_status") != "mismatch")


def classify_assessment(item, *, run_incomplete=False):
    """Classify automatic evidence without promoting a stored verdict or inventing confidence."""
    auto = item.get("automatic_status") or (
        None if item.get("is_confirmed_by_human") else item.get("status"))
    d = item.get("validation_details") or {}
    conditions = d.get("obligation_coverage") or []
    matches = d.get("matches") or []
    audit = d.get("contradiction_audit") or {}
    targeted = d.get("targeted_diagnostics") or {}
    valid_ids = {m["link_id"] for m in matches if _grounded(m)}
    partial_ids = {m["link_id"] for m in matches if _grounded(m) and m["relation"] == "partial"}
    selected = {i for c in conditions
                if c.get("checked") is True and (c.get("status") == "fulfilled" or
                    (c.get("model_covered") is True and c.get("model_object_consistent") is True))
                and _condition_relevant(c)
                for i in c.get("evidence_ids", []) if i in valid_ids}
    # Coverage rejects full satisfaction, not necessarily every selected
    # citation. A grounded partial link explicitly selected for the same
    # object remains relevant, without covering an entire obligation.
    selected.update(i for c in conditions
                    if c.get("checked") is True and c.get("model_covered") is False
                    and c.get("model_object_consistent") is True and _condition_relevant(c)
                    for i in c.get("evidence_ids", []) if i in partial_ids)
    covered = sum(c.get("checked") is True and c.get("status") == "fulfilled"
                  and _condition_relevant(c) and not c.get("blocking_reasons")
                  and bool(c.get("evidence_ids"))
                  and set(c["evidence_ids"]) <= valid_ids for c in conditions)

    reasons = list(dict.fromkeys(r for c in conditions for r in c.get("blocking_reasons", [])))
    # Historical runs from before the hard-party fix can carry the same mismatch
    # only in diagnostics. Never present those as positive recommendations.
    party_mismatch = any("approval_party_mismatch" in (
        c.get("blocking_reasons", []) + c.get("semantic_diagnostics", [])) for c in conditions)
    hard_conflict = (party_mismatch or bool(audit.get("confirmed")) or
                     any(m.get("relation") == "conflicts" for m in matches)
                     or "approval_not_obtained" in reasons)
    suspected = bool(audit.get("uncertain_atom_ids")) or any(
        m.get("proposed_relation") == "conflicts" and m.get("relation") != "conflicts"
        for m in matches)
    # Modern snapshots have local stage diagnostics. An unrelated unfinished
    # request or ordinary retrieval pagination must not hide verified evidence.
    local_diagnostics = ("matching_pending_atom_ids" in d and "targeted_diagnostics" in d
                         and "contradiction_audit" in d and "obligation_coverage" in d)
    incomplete = ((run_incomplete and not local_diagnostics) or not auto or bool(d.get("model_error"))
                  or bool(d.get("matching_pending_atom_ids"))
                  or bool(d.get("condition_review_incomplete"))
                  or bool(d.get("source_coverage_incomplete") or d.get("tu_source_coverage_incomplete"))
                  or bool(d.get("partial_result"))
                  or (not local_diagnostics and bool(d.get("comparison_partial_result")))
                  or (auto != "fulfilled" and (bool(d.get("targeted_incomplete"))
                      or bool(targeted.get("skip_reason")) or bool(targeted.get("unchecked_candidates")) or any(
                      p.get("status") in {"failed", "invalid_response", "deferred", "budget_deferred", "pending"} for p in targeted.get("pairs", []))))
                  or audit.get("complete") is False
                  or any(c.get("checked") is not True for c in conditions))
    # Do not call a failed/missing execution a clean search. A legacy record
    # without conditions and verified provenance has insufficient diagnostics.
    if hard_conflict:
        outcome = "contradiction"
        if party_mismatch and "approval_party_mismatch" not in reasons:
            reasons.append("approval_party_mismatch")
        if "conflict_detected" not in reasons:
            reasons.append("conflict_detected")
    elif incomplete or suspected:
        outcome = "incomplete"
        reasons.append("possible_conflict" if suspected else "analysis_incomplete")
    elif auto == "fulfilled" and conditions and covered == len(conditions):
        outcome = "substantiated"
    elif covered and covered < len(conditions):
        outcome = "partial"
    elif conditions and all(
        c.get("checked") is True and _condition_relevant(c) and
        (c.get("status") == "fulfilled" or
         (c.get("model_covered") is True and c.get("model_object_consistent") is True))
        and bool(c.get("evidence_ids")) and set(c["evidence_ids"]) <= valid_ids
        for c in conditions
    ) and not any(r in {"object_mismatch", "link_scope_or_relation_invalid", "invalid_evidence_ids"}
                  or r.startswith("parameter:") and r not in {"parameter:unparsed", "parameter:object_scope_unknown"}
                  for r in reasons):
        outcome = "probable"
        reasons.append("semantic_review_required")
    elif selected:
        outcome = "partial"
        reasons.append("insufficient_coverage")
    elif conditions and all(c.get("checked") is True for c in conditions) and d.get("pipeline"):
        outcome = "no_evidence"
        reasons.append("no_grounded_evidence")
    else:
        outcome = "incomplete"
        reasons.append("insufficient_diagnostics")
    return {"outcome": outcome, "reasons": list(dict.fromkeys(reasons)),
            "covered_conditions": covered, "total_conditions": len(conditions),
            "relevant_evidence_count": len(selected)}


def assessment_counts(items):
    counts = Counter(item["assessment"]["outcome"] for item in items)
    return {key: counts[key] for key in OUTCOMES}


def with_assessments(result):
    """Enrich API snapshots, never mutate an immutable stored run."""
    if result is None:
        return None
    trace = result.get("trace_info") or {}
    incomplete = trace.get("assessment_state") == "incomplete" or bool(trace.get("partial_result"))
    return {**result, "checked_requirements": [
        {**item, "assessment": classify_assessment(item, run_incomplete=incomplete)}
        for item in result.get("checked_requirements", [])
    ]}
