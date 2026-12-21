"""Benchmark metrics: task success, link comparison, tool calling, latency."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import math

from app.requirements.compact_payload import LocalIds

from .replay import ReplayOutcome
from .schema import ExpectedResult
from .tool_calls import normalize_expected_call, normalize_tool_call


@dataclass(frozen=True)
class LinkComparison:
    link_match: bool
    missing_links: list[tuple[str, str, str]]
    extra_links: list[tuple[str, str, str]]
    forbidden_links_found: list[tuple[str, str, str]]


def _links(links: list) -> set[tuple[str, str, str]]:
    return {(link.atom_id, link.requirement_id, link.relation) for link in links}


def compare_links(
    expected: ExpectedResult,
    actual: frozenset[tuple[str, str, str]],
) -> LinkComparison:
    expected_set = _links(expected.links)
    forbidden_set = _links(expected.forbidden_links)
    actual_set = set(actual)
    missing = sorted(expected_set - actual_set)
    extra = sorted(actual_set - expected_set)
    forbidden_found = sorted(actual_set & forbidden_set)
    if expected.link_mode == "subset":
        link_match = expected_set <= actual_set and not forbidden_found
    else:
        link_match = actual_set == expected_set and not forbidden_found
    return LinkComparison(
        link_match=link_match,
        missing_links=missing,
        extra_links=extra,
        forbidden_links_found=forbidden_found,
    )


def task_success(outcome: ReplayOutcome, comparison: LinkComparison) -> bool:
    return (
        outcome.execution_error is None
        and outcome.structural_valid
        and comparison.link_match
    )


@dataclass(frozen=True)
class ToolCallStats:
    requested_calls: int
    expected_calls: int
    valid_calls: int
    executed_calls: int
    execution_successes: int
    matched_any_calls: int
    successful_matching_calls: int
    unexpected_calls: int
    missing_expected_calls: int
    call_validity_percent: float | None
    execution_rate_percent: float | None
    tool_accuracy_percent: float | None


def _percent(numerator: int, denominator: int) -> float | None:
    if denominator == 0:
        return None
    return round(100 * numerator / denominator, 2)


def evaluate_tool_calls(
    outcome: ReplayOutcome,
    expected: ExpectedResult,
    ids: LocalIds,
) -> ToolCallStats:
    requested_calls = outcome.requested_calls
    expected_calls = len(expected.tools)
    valid_calls = outcome.valid_wrapper_calls
    executed_calls = len(outcome.tool_reports)
    execution_successes = sum(
        1 for report in outcome.tool_reports
        if isinstance(report, dict) and report.get("success") is True
    )
    remaining_expected = Counter(normalize_expected_call(tool) for tool in expected.tools)
    matched_any_calls = 0
    successful_matching_calls = 0
    for index, call in enumerate(outcome.actual_tool_calls):
        function = call.get("function") if isinstance(call, dict) else None
        if not isinstance(function, dict):
            continue
        signature = normalize_tool_call(
            function.get("name"),
            function.get("arguments"),
            id_map=ids.reverse,
        )
        if signature is None or remaining_expected[signature] <= 0:
            continue
        remaining_expected[signature] -= 1
        matched_any_calls += 1
        if index < len(outcome.tool_reports):
            report = outcome.tool_reports[index]
            if isinstance(report, dict) and report.get("success") is True:
                successful_matching_calls += 1
    return ToolCallStats(
        requested_calls=requested_calls,
        expected_calls=expected_calls,
        valid_calls=valid_calls,
        executed_calls=executed_calls,
        execution_successes=execution_successes,
        matched_any_calls=matched_any_calls,
        successful_matching_calls=successful_matching_calls,
        unexpected_calls=requested_calls - matched_any_calls,
        missing_expected_calls=expected_calls - matched_any_calls,
        call_validity_percent=_percent(valid_calls, requested_calls),
        execution_rate_percent=_percent(execution_successes, requested_calls),
        tool_accuracy_percent=_percent(successful_matching_calls, expected_calls),
    )


LOW_SAMPLE_WARNING = "Мало измерений: p95 неустойчив (меньше 20)."
EMPTY_LATENCY_WARNING = "Нет измерений latency."
EMPTY_PROVIDER_WARNING = "Нет сохранённых измерений provider latency."
_INSUFFICIENT_THRESHOLD = 20


def percentile(samples: list[float], q: float) -> float | None:
    if not 0 <= q <= 1:
        raise ValueError("q must be between 0 and 1")
    if not samples:
        return None
    ordered = sorted(samples)
    rank = (len(ordered) - 1) * q
    lower = math.floor(rank)
    upper = math.ceil(rank)
    value = ordered[lower] + (ordered[upper] - ordered[lower]) * (rank - lower)
    return round(value, 3)


def latency_stats(samples: list[float]) -> dict:
    ordered = sorted(samples)
    count = len(ordered)
    if count == 0:
        return {
            "count": 0,
            "p50": None,
            "p95": None,
            "min": None,
            "median": None,
            "max": None,
            "insufficient_samples": True,
            "warning": EMPTY_LATENCY_WARNING,
        }
    p50 = percentile(ordered, 0.5)
    p95 = percentile(ordered, 0.95)
    insufficient = count < _INSUFFICIENT_THRESHOLD
    return {
        "count": count,
        "p50": p50,
        "p95": p95,
        "min": round(ordered[0], 3),
        "median": p50,
        "max": round(ordered[-1], 3),
        "insufficient_samples": insufficient,
        "warning": LOW_SAMPLE_WARNING if insufficient else None,
    }


def aggregate_latency(
    local_samples: list[float],
    provider_samples: list[float | None],
) -> dict:
    provider_values = [value for value in provider_samples if value is not None]
    provider = latency_stats(provider_values)
    if provider["count"] == 0:
        provider["warning"] = EMPTY_PROVIDER_WARNING
    return {
        "local": latency_stats(local_samples),
        "provider": provider,
    }


_TOOL_COUNTERS = (
    "requested_calls",
    "expected_calls",
    "valid_calls",
    "executed_calls",
    "execution_successes",
    "matched_any_calls",
    "successful_matching_calls",
    "unexpected_calls",
    "missing_expected_calls",
)


def aggregate_results(
    case_results: list[dict],
    *,
    provider_latency_samples: list[float | None] | None = None,
) -> dict:
    total = len(case_results)
    passed = sum(1 for case in case_results if case.get("task_success") is True)
    tool_totals = {name: 0 for name in _TOOL_COUNTERS}
    no_tool_cases_with_calls = 0
    local_samples: list[float] = []
    for case in case_results:
        tool = case.get("tool_calling", {})
        for name in _TOOL_COUNTERS:
            tool_totals[name] += int(tool.get(name, 0) or 0)
        if tool.get("expected_calls", 0) == 0 and tool.get("requested_calls", 0) > 0:
            no_tool_cases_with_calls += 1
        local_samples.extend(case.get("latency_ms", {}).get("samples", []))
    tool_calling = {
        **tool_totals,
        "no_tool_cases_with_calls": no_tool_cases_with_calls,
        "call_validity_percent": _percent(
            tool_totals["valid_calls"],
            tool_totals["requested_calls"],
        ),
        "execution_rate_percent": _percent(
            tool_totals["execution_successes"],
            tool_totals["requested_calls"],
        ),
        "tool_accuracy_percent": _percent(
            tool_totals["successful_matching_calls"],
            tool_totals["expected_calls"],
        ),
    }
    return {
        "task_success": {
            "total": total,
            "passed": passed,
            "percent": _percent(passed, total),
        },
        "tool_calling": tool_calling,
        "latency": aggregate_latency(
            local_samples,
            list(provider_latency_samples or []),
        ),
    }

def assisted_review_metrics(result: dict, reference: dict | None = None) -> dict:
    """Report recommendation coverage separately from independently judged quality.

    A reference maps requirement IDs to an expected automatic outcome and,
    for positive predictions, a reviewer assessment of the actual cited evidence.
    An unlabelled or unevaluated case cannot count as a successful task.
    """
    from app.requirements.assessment import OUTCOMES, assessment_counts, with_assessments

    items = with_assessments(result)["checked_requirements"]
    positive = {"substantiated", "probable", "partial"}
    counts = assessment_counts(items)
    total = len(items)
    proposed = sum(counts[k] for k in positive)
    decided = sum(bool(i.get("is_confirmed_by_human")) and i.get("status") != "needs_review"
                  for i in items)
    metrics = {
        "total": total, "assessment_counts": counts,
        "proposed_evidence_rate": proposed / total if total else None,
        "engineer_decision_count": decided,
        "reference_cases": 0, "evaluated_cases": 0, "task_success": None,
        "false_confirmations": None, "false_confirmation_rate": None,
    }
    if reference is None:
        return metrics
    if not isinstance(reference, dict) or any(
        not isinstance(label, dict) or label.get("outcome") not in OUTCOMES
        for label in reference.values()
    ):
        raise ValueError("Reference must map requirement IDs to annotated outcomes")
    ids = [i["requirement"]["id"] for i in items]
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate requirement IDs")
    metrics["reference_cases"] = len(reference)
    evaluated = successes = confirmations = false_confirmations = 0
    for i, rid in zip(items, ids):
        label = reference.get(rid)
        if label is None:
            continue
        actual = i["assessment"]["outcome"]
        relevant = label.get("evidence_relevant")
        if actual in positive and not isinstance(relevant, bool):
            continue
        evaluated += 1
        successes += actual == label["outcome"] and (actual not in positive or relevant is True)
        if actual == "substantiated":
            confirmations += 1
            false_confirmations += label["outcome"] != "substantiated" or relevant is not True
    metrics.update(evaluated_cases=evaluated,
                   task_success=successes / len(reference) if reference and evaluated == len(reference) else None,
                   false_confirmations=false_confirmations if evaluated else None,
                   false_confirmation_rate=false_confirmations / confirmations if confirmations else None)
    return metrics
