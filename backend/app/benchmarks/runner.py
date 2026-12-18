"""Benchmark runner: per-case replay, latency samples and report assembly."""
from __future__ import annotations

from dataclasses import asdict
import time

from app.requirements.compact_payload import LocalIds

from .metrics import (
    aggregate_results,
    compare_links,
    evaluate_tool_calls,
    latency_stats,
    task_success,
)
from .replay import ReplayError, reconstruct_packet, replay_case
from .schema import BenchmarkCase, BenchmarkDataset


def _link_rows(links) -> list[dict]:
    rows = []
    for atom_id, requirement_id, relation in sorted(links):
        rows.append({
            "atom_id": atom_id,
            "requirement_id": requirement_id,
            "relation": relation,
        })
    return rows


def _expected_link_rows(expected) -> list[dict]:
    return [
        {
            "atom_id": link.atom_id,
            "requirement_id": link.requirement_id,
            "relation": link.relation,
        }
        for link in expected.links
    ]


def _validate_latency_repeats(latency_repeats: int) -> None:
    if (
        isinstance(latency_repeats, bool)
        or not isinstance(latency_repeats, int)
        or latency_repeats < 1
    ):
        raise ValueError("latency_repeats must be >= 1")


def run_case(case: BenchmarkCase, *, latency_repeats: int = 5) -> dict:
    _validate_latency_repeats(latency_repeats)
    outcome = None
    samples: list[float] = []
    for _ in range(latency_repeats):
        started = time.perf_counter()
        current = replay_case(case)
        finished = time.perf_counter()
        if outcome is None:
            outcome = current
        samples.append(round((finished - started) * 1000, 3))

    comparison = compare_links(case.expected, outcome.actual_links)
    success = task_success(outcome, comparison)
    try:
        ids = reconstruct_packet(case.payload).ids
    except ReplayError:
        ids = LocalIds()
    tool_stats = evaluate_tool_calls(outcome, case.expected, ids)
    stats = latency_stats(samples)
    latency = {
        "samples": samples,
        "p50": stats["p50"],
        "p95": stats["p95"],
        "min": stats["min"],
        "median": stats["median"],
        "max": stats["max"],
    }
    if outcome.execution_error is not None:
        error = outcome.execution_error
    elif outcome.answer_error is not None:
        error = outcome.answer_error
    elif not outcome.structural_valid:
        error = "invalid_answer"
    else:
        error = None
    return {
        "case_id": case.case_id,
        "task_success": success,
        "structural_valid": outcome.structural_valid,
        "link_match": comparison.link_match,
        "link_mode": case.expected.link_mode,
        "error": error,
        "expected_links": _expected_link_rows(case.expected),
        "actual_links": _link_rows(outcome.actual_links),
        "missing_links": _link_rows(comparison.missing_links),
        "extra_links": _link_rows(comparison.extra_links),
        "forbidden_links_found": _link_rows(comparison.forbidden_links_found),
        "tool_calling": asdict(tool_stats),
        "tool_reports": list(outcome.tool_reports),
        "latency_ms": latency,
    }


def run_dataset(dataset: BenchmarkDataset, *, latency_repeats: int = 5) -> dict:
    _validate_latency_repeats(latency_repeats)
    case_results = [
        run_case(case, latency_repeats=latency_repeats)
        for case in dataset.cases
    ]
    aggregate = aggregate_results(
        case_results,
        provider_latency_samples=[case.provider_latency_ms for case in dataset.cases],
    )
    return {
        "schema_version": dataset.schema_version,
        "dataset_id": dataset.dataset_id,
        "case_count": len(dataset.cases),
        "latency_repeats": latency_repeats,
        "task_success": aggregate["task_success"],
        "tool_calling": aggregate["tool_calling"],
        "latency": aggregate["latency"],
        "cases": case_results,
    }