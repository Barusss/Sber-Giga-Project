"""Runner tests for per-case benchmark results and aggregation."""
import json
from pathlib import Path
import socket
import time

import pytest

from app.benchmarks.metrics import aggregate_results
from app.benchmarks.runner import run_case, run_dataset
from app.benchmarks.schema import parse_dataset
from benchmark_fixtures import (
    make_answer_content,
    make_case,
    make_dataset,
    make_local_answer_content,
    make_payload,
)


def build_case(**overrides):
    return parse_dataset(make_dataset(make_case(**overrides))).cases[0]


def test_run_case_collects_requested_number_of_latency_samples():
    case = build_case()
    one = run_case(case, latency_repeats=1)
    assert len(one["latency_ms"]["samples"]) == 1
    assert all(value >= 0 for value in one["latency_ms"]["samples"])
    three = run_case(case, latency_repeats=3)
    assert len(three["latency_ms"]["samples"]) == 3
    assert all(value >= 0 for value in three["latency_ms"]["samples"])


def test_run_case_quality_metrics_do_not_depend_on_latency_repeats():
    case = build_case()
    one = run_case(case, latency_repeats=1)
    three = run_case(case, latency_repeats=3)
    for key in (
        "case_id",
        "task_success",
        "structural_valid",
        "link_match",
        "link_mode",
        "error",
        "expected_links",
        "actual_links",
        "missing_links",
        "extra_links",
        "forbidden_links_found",
        "tool_calling",
    ):
        assert one[key] == three[key], key
    assert one["task_success"] is True


def test_run_case_uses_first_outcome_and_measured_latency_samples(monkeypatch):
    ticks = iter([
        10.0, 10.001,
        20.0, 20.0025,
        30.0, 30.002,
    ])
    monkeypatch.setattr(time, "perf_counter", lambda: next(ticks))
    result = run_case(build_case(), latency_repeats=3)
    latency = result["latency_ms"]
    assert latency["samples"] == [1.0, 2.5, 2.0]
    assert latency["p50"] == 2.0
    assert latency["p95"] == 2.45
    assert latency["min"] == 1.0
    assert latency["median"] == 2.0
    assert latency["max"] == 2.5


def test_run_case_execution_error_returns_failed_result_without_raising():
    payload = make_payload()
    responses = [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "call_1", "type": "bad", "function": {}}],
        },
        {"role": "assistant", "content": make_local_answer_content(payload)},
    ]
    case = build_case(payload=payload, responses=responses)
    result = run_case(case, latency_repeats=2)
    assert result["task_success"] is False
    assert result["structural_valid"] is False
    assert result["error"] == "invalid_tool_call_wrapper"
    assert result["tool_reports"] == []
    assert len(result["latency_ms"]["samples"]) == 2


def test_run_case_provider_latency_is_not_part_of_local_samples(monkeypatch):
    ticks = iter([0.001, 0.002, 0.003, 0.004])
    monkeypatch.setattr(time, "perf_counter", lambda: next(ticks))
    case = build_case(provider_latency_ms=1234.5)
    result = run_case(case, latency_repeats=2)
    assert result["latency_ms"]["samples"] == [1.0, 1.0]
    assert 1234.5 not in result["latency_ms"]["samples"]


def test_run_case_rejects_non_positive_repeats():
    with pytest.raises(ValueError, match="latency_repeats must be >= 1"):
        run_case(build_case(), latency_repeats=0)
    with pytest.raises(ValueError, match="latency_repeats must be >= 1"):
        run_case(build_case(), latency_repeats=-1)


def test_run_case_reports_specific_answer_check_error():
    payload = make_payload()
    answer = json.loads(make_answer_content(payload))
    answer["links"][0]["links"][0]["znp_quote"] = "нет такого текста"
    content = make_local_answer_content(payload, rows=answer["links"])
    case = build_case(
        payload=payload,
        responses=[{"role": "assistant", "content": content}],
    )
    result = run_case(case, latency_repeats=1)
    assert result["structural_valid"] is False
    assert result["task_success"] is False
    assert result["error"] == "invalid_links"


def test_run_case_result_shape_matches_contract():
    payload = make_payload()
    result = run_case(build_case(payload=payload), latency_repeats=1)
    assert set(result) == {
        "case_id",
        "task_success",
        "structural_valid",
        "link_match",
        "link_mode",
        "error",
        "expected_links",
        "actual_links",
        "missing_links",
        "extra_links",
        "forbidden_links_found",
        "tool_calling",
        "tool_reports",
        "latency_ms",
    }
    assert result["expected_links"] == [
        {"atom_id": "znp-1", "requirement_id": "tu-1", "relation": "conflicts"},
    ]
    assert result["actual_links"] == result["expected_links"]
    assert result["missing_links"] == []
    assert result["extra_links"] == []
    assert result["forbidden_links_found"] == []
    assert result["link_mode"] == "exact"
    assert result["error"] is None
    assert set(result["latency_ms"]) == {
        "samples",
        "p50",
        "p95",
        "min",
        "median",
        "max",
    }
    assert result["tool_calling"]["requested_calls"] == 0
    assert result["tool_calling"]["call_validity_percent"] is None
    assert result["tool_calling"]["execution_rate_percent"] is None
    assert result["tool_calling"]["tool_accuracy_percent"] is None
    json.dumps(result)


def synthetic_case_result(
    case_id,
    *,
    success=True,
    tool_calling=None,
    samples=None,
):
    counters = {
        "requested_calls": 0,
        "expected_calls": 0,
        "valid_calls": 0,
        "executed_calls": 0,
        "execution_successes": 0,
        "matched_any_calls": 0,
        "successful_matching_calls": 0,
        "unexpected_calls": 0,
        "missing_expected_calls": 0,
        "call_validity_percent": None,
        "execution_rate_percent": None,
        "tool_accuracy_percent": None,
    }
    counters.update(tool_calling or {})
    return {
        "case_id": case_id,
        "task_success": success,
        "tool_calling": counters,
        "latency_ms": {"samples": list(samples or [1.0])},
    }


def test_aggregate_results_task_success_counts_and_percent():
    results = [
        synthetic_case_result("case-1", success=True),
        synthetic_case_result("case-2", success=False),
    ]
    report = aggregate_results(results)
    assert report["task_success"] == {"total": 2, "passed": 1, "percent": 50.0}


def test_aggregate_results_sums_tool_counters_and_recomputes_percentages():
    results = [
        synthetic_case_result(
            "case-1",
            tool_calling={
                "requested_calls": 1,
                "expected_calls": 2,
                "valid_calls": 1,
                "executed_calls": 1,
                "execution_successes": 1,
                "matched_any_calls": 1,
                "successful_matching_calls": 1,
                "unexpected_calls": 0,
                "missing_expected_calls": 1,
            },
        ),
        synthetic_case_result(
            "case-2",
            tool_calling={
                "requested_calls": 3,
                "expected_calls": 1,
                "valid_calls": 0,
                "executed_calls": 0,
                "execution_successes": 0,
                "matched_any_calls": 0,
                "successful_matching_calls": 0,
                "unexpected_calls": 3,
                "missing_expected_calls": 1,
            },
        ),
    ]
    tool_calling = aggregate_results(results)["tool_calling"]
    assert tool_calling == {
        "requested_calls": 4,
        "expected_calls": 3,
        "valid_calls": 1,
        "executed_calls": 1,
        "execution_successes": 1,
        "matched_any_calls": 1,
        "successful_matching_calls": 1,
        "unexpected_calls": 3,
        "missing_expected_calls": 2,
        "no_tool_cases_with_calls": 0,
        "call_validity_percent": 25.0,
        "execution_rate_percent": 25.0,
        "tool_accuracy_percent": 33.33,
    }


def test_aggregate_results_null_percentages_and_no_tool_cases_with_calls():
    empty = aggregate_results([
        synthetic_case_result("case-1"),
        synthetic_case_result("case-2"),
    ])
    assert empty["task_success"]["percent"] == 100.0
    assert empty["tool_calling"]["call_validity_percent"] is None
    assert empty["tool_calling"]["execution_rate_percent"] is None
    assert empty["tool_calling"]["tool_accuracy_percent"] is None
    assert empty["tool_calling"]["no_tool_cases_with_calls"] == 0

    calls_without_expected = aggregate_results([
        synthetic_case_result("case-1", tool_calling={
            "requested_calls": 2,
            "expected_calls": 0,
            "valid_calls": 2,
            "executed_calls": 2,
            "execution_successes": 2,
            "matched_any_calls": 0,
            "successful_matching_calls": 0,
            "unexpected_calls": 2,
            "missing_expected_calls": 0,
        }),
        synthetic_case_result("case-2", tool_calling={
            "requested_calls": 1,
            "expected_calls": 1,
            "valid_calls": 1,
            "executed_calls": 1,
            "execution_successes": 1,
            "matched_any_calls": 1,
            "successful_matching_calls": 1,
            "unexpected_calls": 0,
            "missing_expected_calls": 0,
        }),
    ])
    assert calls_without_expected["tool_calling"]["no_tool_cases_with_calls"] == 1
    assert calls_without_expected["tool_calling"]["tool_accuracy_percent"] == 100.0
    assert calls_without_expected["tool_calling"]["call_validity_percent"] == 100.0


def test_aggregate_results_flattens_local_samples_and_keeps_provider_separate():
    results = [
        synthetic_case_result("case-1", samples=[1.0, 2.0]),
        synthetic_case_result("case-2", samples=[3.0]),
    ]
    report = aggregate_results(results, provider_latency_samples=[100.0, None, 200.0])
    assert report["latency"]["local"]["count"] == 3
    assert report["latency"]["local"]["min"] == 1.0
    assert report["latency"]["local"]["max"] == 3.0
    assert report["latency"]["local"]["p50"] == 2.0
    assert report["latency"]["local"]["p95"] == 2.9
    provider = report["latency"]["provider"]
    assert provider["count"] == 2
    assert provider["min"] == 100.0
    assert provider["max"] == 200.0
    assert provider["p50"] == 150.0
    assert provider["p95"] == 195.0
    assert provider["warning"] == "Мало измерений: p95 неустойчив (меньше 20)."

    without_provider = aggregate_results(results)
    assert without_provider["latency"]["provider"] == {
        "count": 0,
        "p50": None,
        "p95": None,
        "min": None,
        "median": None,
        "max": None,
        "insufficient_samples": True,
        "warning": "Нет сохранённых измерений provider latency.",
    }
    assert without_provider["latency"]["local"]["count"] == 3


def parse_fixture_dataset(*cases):
    return parse_dataset(make_dataset(*cases))


def test_run_dataset_builds_report_with_expected_top_level_fields():
    dataset = parse_fixture_dataset(make_case("case-1"))
    result = run_dataset(dataset, latency_repeats=3)
    assert set(result) == {
        "schema_version",
        "dataset_id",
        "case_count",
        "latency_repeats",
        "task_success",
        "tool_calling",
        "latency",
        "cases",
    }
    assert result["schema_version"] == 1
    assert result["dataset_id"] == "synthetic-private-001"
    assert result["case_count"] == 1
    assert result["latency_repeats"] == 3
    assert result["task_success"] == {"total": 1, "passed": 1, "percent": 100.0}
    assert result["latency"]["local"]["count"] == 3
    assert len(result["cases"]) == 1
    assert result["cases"][0]["case_id"] == "case-1"


def test_run_dataset_two_cases_flattens_latency_and_preserves_order():
    dataset = parse_fixture_dataset(make_case("case-2"), make_case("case-1"))
    result = run_dataset(dataset, latency_repeats=2)
    assert result["case_count"] == 2
    assert len(result["cases"]) == 2
    assert [case["case_id"] for case in result["cases"]] == ["case-2", "case-1"]
    assert result["latency"]["local"]["count"] == 4
    assert result["task_success"] == {"total": 2, "passed": 2, "percent": 100.0}
    assert result["tool_calling"]["no_tool_cases_with_calls"] == 0


def test_run_dataset_has_no_token_cost_or_usage_fields():
    result = run_dataset(parse_fixture_dataset(make_case()), latency_repeats=1)

    def all_keys(value):
        if isinstance(value, dict):
            for key, item in value.items():
                yield key
                yield from all_keys(item)
        elif isinstance(value, list):
            for item in value:
                yield from all_keys(item)

    for key in all_keys(result):
        lowered = key.lower()
        assert "saved_usage" not in lowered
        assert "token" not in lowered
        assert "cost" not in lowered


def test_run_dataset_reports_provider_latency_from_cases_only():
    dataset = parse_fixture_dataset(
        make_case("case-1", provider_latency_ms=1234.5),
        make_case("case-2"),
    )
    result = run_dataset(dataset, latency_repeats=2)
    assert result["latency"]["local"]["count"] == 4
    assert result["latency"]["provider"]["count"] == 1
    assert result["latency"]["provider"]["p50"] == 1234.5
    assert result["latency"]["provider"]["warning"] == (
        "Мало измерений: p95 неустойчив (меньше 20)."
    )
    assert 1234.5 not in [
        sample for case in result["cases"] for sample in case["latency_ms"]["samples"]
    ]


def test_run_dataset_never_uses_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("network access is forbidden")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    result = run_dataset(parse_fixture_dataset(make_case()), latency_repeats=1)
    assert result["case_count"] == 1
    assert result["task_success"]["passed"] == 1


def test_benchmark_sources_do_not_reference_network_database_or_provider_clients():
    benchmarks_dir = Path(__file__).resolve().parents[1] / "app" / "benchmarks"
    forbidden_tokens = (
        "import httpx",
        "from httpx",
        "import requests",
        "from requests",
        "DeepSeekClient",
        "SessionLocal",
        "settings.database_url",
    )
    for path in sorted(benchmarks_dir.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        for token in forbidden_tokens:
            assert token not in source, f"{path.name} references {token}"