"""Benchmark metrics: task success, link comparison, tool calling, latency."""
from __future__ import annotations

from dataclasses import dataclass

from .replay import ReplayOutcome
from .schema import ExpectedResult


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