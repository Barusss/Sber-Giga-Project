"""Metrics for links, task success, tool calling and latency."""
import pytest

from app.benchmarks.metrics import LinkComparison, compare_links, task_success
from app.benchmarks.replay import ReplayOutcome, replay_case
from app.benchmarks.schema import ExpectedLink, ExpectedResult, parse_dataset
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