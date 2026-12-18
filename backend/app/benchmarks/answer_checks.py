"""Validate a decoded matching answer and extract its actual links."""
from __future__ import annotations

from dataclasses import dataclass

from app.requirements.grouped_matching import (
    split_reply,
    technical_content,
    validate_part_checks,
)

from .schema import RELATIONS


@dataclass(frozen=True)
class AnswerCheckResult:
    valid: bool
    actual_links: frozenset[tuple[str, str, str]]
    error: str | None
    technical_role_errors: int
    invalid_links: int


def _text_of(payload: dict, item: dict) -> str:
    text_id = item.get("text_id") if isinstance(item, dict) else None
    text = payload.get("text_pool", {}).get(text_id)
    return text if isinstance(text, str) else ""


def _quote_ok(payload: dict, item: dict, quote: object) -> bool:
    if not isinstance(quote, str) or not quote.strip():
        return False
    if quote not in _text_of(payload, item):
        return False
    refs = item.get("source_ids") if isinstance(item, dict) else None
    if not isinstance(refs, list) or not refs:
        return False
    sources = payload.get("source_pool", {})
    for source_id in refs:
        source = sources.get(source_id)
        if isinstance(source, dict) and quote in _text_of(payload, source):
            return True
    return False


def check_answer(payload: dict, decoded: dict) -> AnswerCheckResult:
    atoms = {
        atom.get("id"): atom
        for atom in payload.get("znp_atoms", [])
        if isinstance(atom, dict)
    }
    replies = split_reply(decoded, set(atoms))
    if set(replies) != set(atoms):
        return AnswerCheckResult(
            valid=False,
            actual_links=frozenset(),
            error="invalid_answer_rows",
            technical_role_errors=0,
            invalid_links=0,
        )
    valid = True
    actual_links: set[tuple[str, str, str]] = set()
    technical_role_errors = 0
    invalid_links = 0
    review_incomplete = False
    tu_candidates = payload.get("tu_candidates", {})
    for atom_id, reply in replies.items():
        atom = atoms[atom_id]
        atom_text = _text_of(payload, atom)
        if reply.get("role") in {"metadata", "context"} and technical_content(atom_text):
            technical_role_errors += 1
            valid = False
        allowed = set(atom.get("candidate_ids", [])) | set(atom.get("context_candidate_ids", []))
        exact_links: list[dict] = []
        for link in reply.get("links", []):
            if not isinstance(link, dict):
                invalid_links += 1
                valid = False
                continue
            requirement_id = link.get("requirement_id")
            relation = link.get("relation")
            target = tu_candidates.get(requirement_id) if isinstance(requirement_id, str) else None
            znp_quote = link.get("znp_quote")
            tu_quote = link.get("tu_quote")
            exact = (
                isinstance(requirement_id, str)
                and requirement_id in allowed
                and isinstance(target, dict)
                and isinstance(relation, str)
                and relation in RELATIONS
                and _quote_ok(payload, atom, znp_quote)
                and len(znp_quote) <= 600
                and _quote_ok(payload, target, tu_quote)
            )
            if not exact:
                invalid_links += 1
                valid = False
                continue
            exact_links.append({"quote": znp_quote})
            actual_links.add((atom_id, requirement_id, relation))
        if atom.get("review_parts"):
            checks = validate_part_checks(atom_text, reply, exact_links)
            if any(row["status"] in {"unreviewed", "uncertain"} for row in checks):
                review_incomplete = True
                valid = False
    if not valid:
        if technical_role_errors:
            error = "technical_role_error"
        elif invalid_links:
            error = "invalid_links"
        elif review_incomplete:
            error = "incomplete_part_checks"
        else:
            error = "invalid_answer"
    else:
        error = None
    return AnswerCheckResult(
        valid=valid,
        actual_links=frozenset(actual_links),
        error=error,
        technical_role_errors=technical_role_errors,
        invalid_links=invalid_links,
    )
