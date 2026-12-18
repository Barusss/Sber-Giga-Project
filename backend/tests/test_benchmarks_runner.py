"""Runner tests for per-case benchmark results and aggregation."""
import json
import time

import pytest

from app.benchmarks import runner
from app.benchmarks.runner import run_case
from app.benchmarks.schema import parse_dataset
from benchmark_fixtures import make_case, make_dataset, make_local_answer_content, make_payload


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