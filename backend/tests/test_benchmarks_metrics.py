"""Metrics for links, task success, tool calling and latency."""
import json

import pytest

from app.benchmarks.metrics import (
    LinkComparison,
    ToolCallStats,
    aggregate_latency,
    compare_links,
    evaluate_tool_calls,
    latency_stats,
    percentile,
    task_success,
)
from app.benchmarks.replay import ReplayOutcome, reconstruct_packet, replay_case
from app.benchmarks.schema import (
    ExpectedLink,
    ExpectedResult,
    ExpectedToolCall,
    parse_dataset,
)
from benchmark_fixtures import make_case, make_dataset, make_payload


def expected_result(*links, forbidden=(), mode="exact"):
    return ExpectedResult(
        tools=[],
        links=[ExpectedLink(*link) for link in links],
        forbidden_links=[ExpectedLink(*link) for link in forbidden],
        link_mode=mode,
    )


def outcome(*, execution_error=None, structural_valid=True):
    return ReplayOutcome(
        execution_error=execution_error,
        structural_valid=structural_valid,
        actual_links=frozenset({("A1", "R1", "supports")}),
        requested_calls=0,
        valid_wrapper_calls=0,
        tool_reports=[],
        actual_tool_calls=[],
        decoded_answer_present=True,
        answer_error=None,
    )


def test_compare_links_exact_match_and_mismatches():
    expected = expected_result(("A1", "R1", "supports"))
    matched = compare_links(expected, frozenset({("A1", "R1", "supports")}))
    assert matched.link_match is True
    assert matched.missing_links == []
    assert matched.extra_links == []
    assert matched.forbidden_links_found == []

    missing = compare_links(expected, frozenset())
    assert missing.link_match is False
    assert missing.missing_links == [("A1", "R1", "supports")]

    extra = compare_links(expected, frozenset({("A1", "R1", "supports"), ("A1", "R2", "partial")}))
    assert extra.link_match is False
    assert extra.extra_links == [("A1", "R2", "partial")]

    relation = compare_links(expected, frozenset({("A1", "R1", "partial")}))
    assert relation.link_match is False
    assert relation.missing_links == [("A1", "R1", "supports")]
    assert relation.extra_links == [("A1", "R1", "partial")]


def test_compare_links_subset_allows_extra_but_rejects_missing_and_forbidden():
    expected = expected_result(
        ("A1", "R1", "supports"),
        forbidden=[("A1", "R2", "conflicts")],
        mode="subset",
    )
    ok = compare_links(
        expected,
        frozenset({("A1", "R1", "supports"), ("A1", "R3", "partial")}),
    )
    assert ok.link_match is True
    assert ok.extra_links == [("A1", "R3", "partial")]
    assert ok.forbidden_links_found == []

    missing = compare_links(expected, frozenset({("A1", "R3", "partial")}))
    assert missing.link_match is False
    assert missing.missing_links == [("A1", "R1", "supports")]

    forbidden = compare_links(
        expected,
        frozenset({("A1", "R1", "supports"), ("A1", "R2", "conflicts")}),
    )
    assert forbidden.link_match is False
    assert forbidden.forbidden_links_found == [("A1", "R2", "conflicts")]


def test_task_success_requires_no_error_structural_valid_and_link_match():
    comparison = LinkComparison(True, [], [], [])
    assert task_success(outcome(), comparison) is True
    assert task_success(outcome(execution_error="invalid_tool_call_wrapper"), comparison) is False
    assert task_success(outcome(structural_valid=False), comparison) is False
    failed = LinkComparison(False, [("A1", "R1", "supports")], [], [])
    assert task_success(outcome(), failed) is False


def test_reasoning_and_confidence_do_not_affect_task_success():
    payload = make_payload()
    from benchmark_fixtures import make_local_answer_content, default_answer_rows
    import json

    rows = default_answer_rows(payload)
    rows[0]["confidence"] = 0.7
    rows[0]["reasoning"] = "Любое пояснение"
    rows[0]["links"][0]["confidence"] = 0.9
    rows[0]["links"][0]["reasoning"] = "Пояснение"
    content = make_local_answer_content(payload, rows=rows)
    case = parse_dataset(make_dataset(make_case(
        payload=payload,
        responses=[{"role": "assistant", "content": content}],
    ))).cases[0]
    result = replay_case(case)
    comparison = compare_links(case.expected, result.actual_links)
    assert comparison.link_match is True
    assert task_success(result, comparison) is True
    assert json.loads(content)["links"][0]["atom_id"]


def expected_tools(*specs):
    return ExpectedResult(
        tools=[ExpectedToolCall(name=name, arguments=args) for name, args in specs],
        links=[],
    )


def tool_outcome(
    calls=(),
    reports=(),
    *,
    requested=None,
    valid=None,
    expected_calls=None,
):
    return ReplayOutcome(
        execution_error=None,
        structural_valid=True,
        actual_links=frozenset(),
        requested_calls=len(calls) if requested is None else requested,
        valid_wrapper_calls=len(calls) if valid is None else valid,
        tool_reports=list(reports),
        actual_tool_calls=list(calls),
        decoded_answer_present=True,
        answer_error=None,
    )


def raw_call(call_id, args_json, name="get_candidate_context"):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": args_json},
    }


def local_args(ids, requirement_ids=None):
    return json.dumps({
        "atom_id": ids.forward["znp-1"],
        "requirement_ids": requirement_ids or [ids.forward["tu-1"]],
    })


def test_evaluate_tool_calls_empty_case_has_null_percentages():
    stats = evaluate_tool_calls(
        tool_outcome(),
        ExpectedResult(tools=[], links=[]),
        reconstruct_packet(make_payload()).ids,
    )
    assert stats == ToolCallStats(
        requested_calls=0,
        expected_calls=0,
        valid_calls=0,
        executed_calls=0,
        execution_successes=0,
        matched_any_calls=0,
        successful_matching_calls=0,
        unexpected_calls=0,
        missing_expected_calls=0,
        call_validity_percent=None,
        execution_rate_percent=None,
        tool_accuracy_percent=None,
    )


def test_evaluate_tool_calls_single_successful_match():
    packet = reconstruct_packet(make_payload())
    call = raw_call("call_1", local_args(packet.ids))
    outcome = tool_outcome([call], [{"tool": "get_candidate_context", "success": True}])
    expected = expected_tools((
        "get_candidate_context",
        {"atom_id": "znp-1", "requirement_ids": ["tu-1"]},
    ))
    stats = evaluate_tool_calls(outcome, expected, packet.ids)
    assert stats.requested_calls == 1
    assert stats.expected_calls == 1
    assert stats.valid_calls == 1
    assert stats.executed_calls == 1
    assert stats.execution_successes == 1
    assert stats.matched_any_calls == 1
    assert stats.successful_matching_calls == 1
    assert stats.unexpected_calls == 0
    assert stats.missing_expected_calls == 0
    assert stats.call_validity_percent == 100.0
    assert stats.execution_rate_percent == 100.0
    assert stats.tool_accuracy_percent == 100.0


def test_evaluate_tool_calls_is_order_independent_for_calls_and_requirement_ids():
    packet = reconstruct_packet(make_payload())
    ids = packet.ids
    calls = [
        raw_call("call_1", local_args(ids, [ids.forward["tu-2"], ids.forward["tu-1"]]), name="verify_params"),
        raw_call("call_2", local_args(ids, [ids.forward["tu-1"]]), name="get_candidate_context"),
    ]
    reports = [
        {"tool": "verify_params", "success": True},
        {"tool": "get_candidate_context", "success": True},
    ]
    expected = expected_tools(
        ("get_candidate_context", {"atom_id": "znp-1", "requirement_ids": ["tu-1"]}),
        ("verify_params", {"atom_id": "znp-1", "requirement_ids": ["tu-1", "tu-2"]}),
    )
    stats = evaluate_tool_calls(tool_outcome(calls, reports), expected, ids)
    assert stats.matched_any_calls == 2
    assert stats.successful_matching_calls == 2
    assert stats.tool_accuracy_percent == 100.0


def test_evaluate_tool_calls_extra_and_missing_calls():
    packet = reconstruct_packet(make_payload())
    ids = packet.ids
    ok = raw_call("call_1", local_args(ids))
    extra = raw_call("call_2", local_args(ids, [ids.forward["tu-2"]]), name="verify_params")
    expected_one = expected_tools((
        "get_candidate_context",
        {"atom_id": "znp-1", "requirement_ids": ["tu-1"]},
    ))
    stats = evaluate_tool_calls(
        tool_outcome([ok, extra], [
            {"tool": "get_candidate_context", "success": True},
            {"tool": "verify_params", "success": True},
        ]),
        expected_one,
        ids,
    )
    assert stats.matched_any_calls == 1
    assert stats.unexpected_calls == 1
    assert stats.missing_expected_calls == 0
    assert stats.tool_accuracy_percent == 100.0

    mismatched = evaluate_tool_calls(
        tool_outcome([extra], [{"tool": "verify_params", "success": True}]),
        expected_one,
        ids,
    )
    assert mismatched.matched_any_calls == 0
    assert mismatched.unexpected_calls == 1
    assert mismatched.missing_expected_calls == 1
    assert mismatched.tool_accuracy_percent == 0.0

    missing = evaluate_tool_calls(tool_outcome(), expected_one, ids)
    assert missing.missing_expected_calls == 1
    assert missing.unexpected_calls == 0
    assert missing.requested_calls == 0
    assert missing.expected_calls == 1
    assert missing.tool_accuracy_percent == 0.0


def test_evaluate_tool_calls_invalid_wrapper_has_zero_validity_and_execution():
    packet = reconstruct_packet(make_payload())
    ids = packet.ids
    expected = expected_tools((
        "get_candidate_context",
        {"atom_id": "znp-1", "requirement_ids": ["tu-1"]},
    ))
    outcome = tool_outcome(requested=2, valid=0)
    stats = evaluate_tool_calls(outcome, expected, ids)
    assert stats.requested_calls == 2
    assert stats.valid_calls == 0
    assert stats.executed_calls == 0
    assert stats.call_validity_percent == 0.0
    assert stats.execution_rate_percent == 0.0
    assert stats.tool_accuracy_percent == 0.0


def test_evaluate_tool_calls_execution_failure_keeps_signature_match():
    packet = reconstruct_packet(make_payload())
    ids = packet.ids
    call = raw_call("call_1", local_args(ids))
    outcome = tool_outcome(
        [call],
        [{"tool": "get_candidate_context", "success": False, "error": "unknown_atom"}],
    )
    expected = expected_tools((
        "get_candidate_context",
        {"atom_id": "znp-1", "requirement_ids": ["tu-1"]},
    ))
    stats = evaluate_tool_calls(outcome, expected, ids)
    assert stats.call_validity_percent == 100.0
    assert stats.matched_any_calls == 1
    assert stats.successful_matching_calls == 0
    assert stats.missing_expected_calls == 0
    assert stats.unexpected_calls == 0
    assert stats.execution_rate_percent == 0.0
    assert stats.tool_accuracy_percent == 0.0


def test_evaluate_tool_calls_no_expected_tools_with_call_has_null_accuracy():
    packet = reconstruct_packet(make_payload())
    call = raw_call("call_1", local_args(packet.ids))
    outcome = tool_outcome([call], [{"tool": "get_candidate_context", "success": True}])
    stats = evaluate_tool_calls(outcome, ExpectedResult(tools=[], links=[]), packet.ids)
    assert stats.requested_calls == 1
    assert stats.valid_calls == 1
    assert stats.executed_calls == 1
    assert stats.matched_any_calls == 0
    assert stats.successful_matching_calls == 0
    assert stats.unexpected_calls == 1
    assert stats.missing_expected_calls == 0
    assert stats.tool_accuracy_percent is None
    assert stats.call_validity_percent == 100.0
    assert stats.execution_rate_percent == 100.0


def test_evaluate_tool_calls_invalid_json_arguments_do_not_match_or_crash():
    packet = reconstruct_packet(make_payload())
    call = raw_call("call_1", "not-json")
    outcome = tool_outcome(
        [call],
        [{"tool": "get_candidate_context", "success": False, "error": "invalid_json_arguments"}],
    )
    expected = expected_tools((
        "get_candidate_context",
        {"atom_id": "znp-1", "requirement_ids": ["tu-1"]},
    ))
    stats = evaluate_tool_calls(outcome, expected, packet.ids)
    assert stats.matched_any_calls == 0
    assert stats.successful_matching_calls == 0
    assert stats.call_validity_percent == 100.0
    assert stats.execution_rate_percent == 0.0
    assert stats.tool_accuracy_percent == 0.0


def test_percentile_r7_exact_values_and_no_mutation():
    assert percentile([120], 0.5) == 120
    assert percentile([100, 120, 140], 0.5) == 120
    assert percentile([100, 200], 0.5) == 150
    assert percentile([10, 20], 0.95) == 19.5

    original = [140, 100, 120, 200]
    snapshot = list(original)
    assert percentile(original, 0.5) == percentile(sorted(original), 0.5)
    assert percentile(original, 0.95) == percentile(sorted(original), 0.95)
    assert original == snapshot


def test_percentile_rejects_out_of_range_q():
    with pytest.raises(ValueError):
        percentile([1], 1.1)
    with pytest.raises(ValueError):
        percentile([1], -0.1)


def test_latency_stats_empty_single_and_insufficient_samples():
    assert latency_stats([]) == {
        "count": 0,
        "p50": None,
        "p95": None,
        "min": None,
        "median": None,
        "max": None,
        "insufficient_samples": True,
        "warning": "Нет измерений latency.",
    }
    single = latency_stats([5])
    assert single["count"] == 1
    assert single["p50"] == 5.0
    assert single["p95"] == 5.0
    assert single["min"] == 5.0
    assert single["median"] == 5.0
    assert single["max"] == 5.0
    assert single["insufficient_samples"] is True
    assert single["warning"] == "Мало измерений: p95 неустойчив (меньше 20)."

    nineteen = latency_stats([float(v) for v in range(1, 20)])
    assert nineteen["insufficient_samples"] is True
    assert nineteen["warning"] == "Мало измерений: p95 неустойчив (меньше 20)."

    twenty = latency_stats([float(v) for v in range(1, 21)])
    assert twenty["insufficient_samples"] is False
    assert twenty["warning"] is None


def test_latency_stats_median_min_max_p50_p95():
    stats = latency_stats([100.0, 200.0])
    assert stats["count"] == 2
    assert stats["min"] == 100.0
    assert stats["median"] == 150.0
    assert stats["p50"] == 150.0
    assert stats["p95"] == 195.0
    assert stats["max"] == 200.0
    assert stats["insufficient_samples"] is True
    assert stats["warning"] == "Мало измерений: p95 неустойчив (меньше 20)."


def test_aggregate_latency_reports_provider_only_from_saved_values():
    result = aggregate_latency(
        local_samples=[1.1, 1.2],
        provider_samples=[1000.0, None, 2000.0],
    )
    assert result["local"]["count"] == 2
    assert result["local"]["p50"] == 1.15
    assert result["local"]["p95"] == 1.195
    assert result["local"]["min"] == 1.1
    assert result["local"]["max"] == 1.2

    provider = result["provider"]
    assert provider["count"] == 2
    assert provider["p50"] == 1500.0
    assert provider["p95"] == 1950.0
    assert provider["min"] == 1000.0
    assert provider["median"] == 1500.0
    assert provider["max"] == 2000.0
    assert provider["insufficient_samples"] is True
    assert provider["warning"] == "Мало измерений: p95 неустойчив (меньше 20)."
    assert 1.1 not in [
        provider["p50"],
        provider["p95"],
        provider["min"],
        provider["median"],
        provider["max"],
    ]


def test_aggregate_latency_without_provider_values_has_distinct_warning():
    result = aggregate_latency(
        local_samples=[1.1],
        provider_samples=[None, None],
    )
    assert result["local"]["count"] == 1
    assert result["provider"] == {
        "count": 0,
        "p50": None,
        "p95": None,
        "min": None,
        "median": None,
        "max": None,
        "insufficient_samples": True,
        "warning": "Нет сохранённых измерений provider latency.",
    }


def test_aggregate_latency_does_not_mix_local_and_provider_statistics():
    result = aggregate_latency(local_samples=[1000.0], provider_samples=[])
    assert result["local"]["p50"] == 1000.0
    assert result["provider"]["count"] == 0
    assert result["provider"]["p50"] is None

    provider_many = aggregate_latency(
        local_samples=[1.1],
        provider_samples=[float(v) for v in range(1, 21)],
    )
    assert provider_many["provider"]["count"] == 20
    assert provider_many["provider"]["insufficient_samples"] is False
    assert provider_many["provider"]["warning"] is None
    assert provider_many["local"]["count"] == 1