"""Shared project comparison pipeline, independent of the HTTP entry point."""
from dataclasses import asdict, replace
from typing import Callable
import logging
import re
from time import perf_counter
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.documents.parser import TABLE_REVIEW, requires_pdf_layout_review, has_local_pdf_layout_markers
from app.core.models import (
    Chunk,
    Document,
    DocumentKind,
    Finding,
    Fragment,
    Project,
    RequirementCategory as DBRequirementCategory,
    RequirementStatus as DBRequirementStatus,
    RequirementVerification,
    RequirementAnalysis,
    ReviewStatus as FindingReviewStatus,
    TURequirement as DBTURequirement,
)
from app.ai import diagnostics
from app.ai.deepseek import DeepSeekError
from app.requirements.atomization import atomize_fragments, atomize_document
from app.requirements.source_coverage import (
    source_coverage_ledger, source_coverage_summary,
    apply_source_coverage_guard, tu_clause_sources,
)
from app.requirements.semantic_atomization import semantic_atomize, atomization_workload
from app.requirements.source_recovery import (
    source_candidates, planned_candidates, review_candidates, local_recovery_roles,
    grouped_recovery_batches, review_grouped_candidates,
)
from app.requirements.budget_planning import plan_full_run
from app.requirements.grouped_matching import section_groups
from app.requirements.preview_selection import select_technical_preview
from app.requirements.tools import _list_items
from app.requirements.llm_tracking import TrackedRequirementsLLM
from app.requirements.coverage import build_obligations
from app.core.config import settings
from app.requirements.znp_first import ZnPFirstAgent
from app.requirements.extraction import (
    Clause,
    extract_clauses,
    is_service_clause,
    _with_suffix,
)
from app.requirements.schemas import (
    requirement_stats,
    AnalyzeProjectRequirementsRequest,
    CheckRequirementsResponse,
    RequirementCategory,
    RequirementCheckItem,
    RequirementStatus,
    TURequirement,
    ZNPClause,
)
from app.requirements.tools import classify_requirement_category
from app.requirements.storage import (
    finding_matches as _finding_matches,
    finding_in_pair as _finding_in_pair,
    requirement_key as _requirement_key,
    accepted_requirement_ids as _accepted_requirement_ids,
    best_verification as _best_verification,
    deduplicate_requirements as _deduplicate_requirements,
)

logger = logging.getLogger("app.requirements.router")


def _safe_deepseek_error_code(error: object) -> str:
    """Return only a fixed diagnostic label, never provider or document content."""
    if not isinstance(error, str):
        return "unknown"
    status = re.search(r"\bHTTP\s+([1-5]\d\d)\b", error)
    if status is not None:
        return "HTTP_" + status.group(1)
    for name in (
        "ConnectError", "ConnectTimeout", "ReadTimeout", "ReadError",
        "WriteTimeout", "WriteError", "PoolTimeout", "RemoteProtocolError",
    ):
        if re.search(r"\b" + name + r"\b", error):
            return name
    descriptions = (
        ("truncated", "response_truncated"),
        ("invalid json", "invalid_json"),
        ("malformed", "malformed_response"),
        ("empty content", "empty_response"),
        ("did not finish", "incomplete_response"),
        ("not configured", "not_configured"),
    )
    lower = error.casefold()
    for phrase, label in descriptions:
        if phrase in lower:
            return label
    return "unspecified"


def _report_failed_ai_comparison(
    trace: dict, ledger: TrackedRequirementsLLM | None, *,
    mode: str,
) -> str:
    """Log only error category and numeric progress; no prompts or document data."""
    failure_kind = trace.get("model_failure_kind")
    error_text = next(
        (
            step.get("reason")
            for run in reversed(trace.get("agent_runs") or [])
            for step in reversed(run.get("steps") or [])
            if step.get("tool") == "llm_fallback"
        ),
        None,
    )
    code = _safe_deepseek_error_code(trace.get("model_failure_reason") or error_text)
    if code == "unspecified":
        if failure_kind == "DeepSeekConnectionError":
            code = "connection_setup_failed"
        elif failure_kind == "DeepSeekResponseError":
            code = "response_error"
        elif failure_kind == "DeepSeekAPIError":
            code = "request_or_http_error"
    usage = ledger.trace() if ledger is not None else (trace.get("llm_usage") or {})
    successes = usage.get("responses_by_phase") or {}
    errors = usage.get("errors_by_phase") or {}
    attempts = usage.get("attempted_by_phase") or {}
    failed_phases = [name for name, count in errors.items() if count]
    phase = ",".join(sorted(failed_phases)) if failed_phases else "unknown"
    checked_atoms = sum(
        bool(run.get("model_checked"))
        for run in trace.get("agent_runs") or []
    )
    logger.error(
        "DeepSeek comparison failure mode=%s type=%s code=%s phase=%s "
        "calls=%d responses=%d errors=%d checked_znp=%d "
        "validated_links=%d",
        mode,
        failure_kind or "unknown",
        code,
        phase,
        sum(attempts.values()),
        sum(successes.values()),
        sum(errors.values()),
        checked_atoms,
        int(trace.get("validated_links") or 0),
    )
    return (
        f"type={failure_kind or 'unknown'}, code={code}, phase={phase}, "
        f"responses={sum(successes.values())}"
    )


def _extract_clauses_from_doc(db: Session, doc: Document) -> list[Clause]:
    """Extract atomic clauses from fragments; chunks are only a legacy fallback."""
    fragments = db.scalars(
        select(Fragment)
        .where(Fragment.document_id == doc.id)
        .order_by(Fragment.page, Fragment.position)
    ).all()
    if fragments:
        return extract_clauses(fragments)

    chunks = db.scalars(
        select(Chunk)
        .where(Chunk.document_id == doc.id)
        .order_by(Chunk.position)
        .options(selectinload(Chunk.sources))
    ).all()
    clauses: list[Clause] = []
    for idx, chunk in enumerate(chunks, start=1):
        fragment_id = chunk.sources[0].fragment_id if chunk.sources else None
        clause_number = (chunk.section_path or f"п. {idx}")[:32]
        clauses.append(
            Clause(
                clause_number=clause_number,
                text=chunk.text,
                page=chunk.page_start,
                fragment_id=fragment_id,
                fragment_ids=[fragment_id] if fragment_id else [],
                section_path=chunk.section_path,
                fragment_text=chunk.text,
            )
        )
    return clauses


def _attach_provenance(
    items: list[RequirementCheckItem],
    tu_requirements: list[TURequirement],
    znp_clauses: list[ZNPClause],
) -> None:
    """Copy fragment provenance from source clauses into check items."""
    tu_by_id = {requirement.id: requirement for requirement in tu_requirements}
    znp_by_id = {clause.id: clause for clause in znp_clauses}
    for item in items:
        tu_clause = tu_by_id.get(item.requirement.id)
        if tu_clause is not None:
            item.tu_fragment_id = tu_clause.fragment_id
            item.tu_page = tu_clause.page
            item.tu_fragment_text = tu_clause.fragment_text
        if item.matched_clause is not None:
            znp_clause = znp_by_id.get(item.matched_clause.id)
            if znp_clause is not None:
                item.znp_fragment_id = znp_clause.fragment_id
                item.znp_page = znp_clause.page
                item.znp_fragment_text = znp_clause.fragment_text


def _normalize_ws(value: str) -> str:
    return " ".join(value.split()).casefold()


def _fragment_for_quote(
    quote: str | None,
    clause: Clause | None,
    fragments_by_id: dict[str, Fragment],
) -> Fragment | None:
    """Find the fragment containing the quote, or the first for an absent quote."""
    if clause is None:
        return None
    candidates = [
        fragments_by_id[fragment_id]
        for fragment_id in clause.fragment_ids
        if fragment_id in fragments_by_id
    ]
    if not candidates:
        return None
    needle = _normalize_ws(quote) if quote else ""
    if needle:
        for fragment in candidates:
            if needle in _normalize_ws(fragment.text):
                return fragment
        return None
    return candidates[0]


def _shorten_to_fragment(quote: str | None, fragment: Fragment | None) -> str | None:
    if not quote or fragment is None:
        return quote
    if len(quote) <= len(fragment.text):
        return quote
    shortened = quote[:len(fragment.text)]
    return shortened.rsplit(" ", 1)[0] or shortened


def _apply_quote_provenance(
    items: list[RequirementCheckItem],
    tu_clauses: dict[str, Clause],
    znp_clauses: dict[str, Clause],
    fragments_by_id: dict[str, Fragment],
    znp_document_id: str | None = None,
    *,
    znp_owners=None,
) -> None:
    from app.requirements.evidence_ranges import restore_public_pair

    for item in items:
        details = item.validation_details or {}
        display_id = details.get("display_link_id")
        display_pair = None
        display_has_range = False
        invalid_links = set()
        for link in details.get("matches", []):
            if "evidence_ranges" not in link:
                continue
            owner = (znp_owners or {}).get(link.get("atom_id"))
            pair = (restore_public_pair(link["evidence_ranges"], item.requirement, owner,
                                        fragments_by_id, znp_document_id) if owner is not None else None)
            if pair and (pair[0].text != link.get("tu_quote") or pair[1].text != link.get("quote")):
                pair = None
            if not pair:
                invalid_links.add(link.get("link_id"))
                link["relation"] = "partial"
                link["warnings"] = list(dict.fromkeys([*link.get("warnings", []),
                                                       "evidence_range_invalidated"]))
            if display_id is not None and link.get("link_id") == display_id:
                display_has_range, display_pair = True, pair
        if invalid_links:
            for condition in details.get("obligation_coverage", []):
                if invalid_links.intersection(condition.get("evidence_ids", [])):
                    condition["status"] = "needs_review"
                    condition["checked"] = False
                    condition["selected_blocking_warnings"] = list(dict.fromkeys([
                        *condition.get("selected_blocking_warnings", []), "evidence_range_invalidated"]))
            details["local_obligations_covered"] = all(
                row["status"] == "fulfilled" for row in details.get("obligation_coverage", []))
            if item.status == RequirementStatus.fulfilled:
                item.status = RequirementStatus.needs_review
                item.reasoning = "Исходный диапазон изменился; требуется повторная проверка доказательства."
        tu_clause = tu_clauses.get(item.requirement.id)
        tu_fragment = (fragments_by_id.get(display_pair[0].fragment_id) if display_pair
                       else None if display_has_range
                       else _fragment_for_quote(item.tu_quote, tu_clause, fragments_by_id))
        if tu_fragment is not None:
            item.tu_fragment_id = tu_fragment.id
            item.tu_page = tu_fragment.page
            item.tu_fragment_text = tu_fragment.text
            item.tu_quote = _shorten_to_fragment(item.tu_quote, tu_fragment)
        elif tu_clause is not None and item.tu_quote:
            item.tu_quote = None
            item.tu_fragment_id = None
            item.tu_page = None
            item.tu_fragment_text = None
            if item.status == RequirementStatus.fulfilled:
                item.status = RequirementStatus.needs_review
                item.reasoning = "Требует проверки: цитата ТУ не привязана к одному исходному фрагменту."

        if item.matched_clause is None:
            continue
        znp_clause = znp_clauses.get(item.matched_clause.id)
        znp_fragment = (fragments_by_id.get(display_pair[1].fragment_id) if display_pair
                        else None if display_has_range
                        else _fragment_for_quote(item.znp_quote, znp_clause, fragments_by_id))
        if znp_fragment is not None:
            item.znp_fragment_id = znp_fragment.id
            item.znp_page = znp_fragment.page
            item.znp_fragment_text = znp_fragment.text
            item.znp_quote = _shorten_to_fragment(item.znp_quote, znp_fragment)
        elif item.znp_quote and not (item.validation_details or {}).get("items"):
            item.znp_quote = None
            item.znp_fragment_id = None
            item.znp_page = None
            item.znp_fragment_text = None
            if item.status == RequirementStatus.fulfilled:
                item.status = RequirementStatus.needs_review
                item.reasoning = "Требует проверки: цитата ЗнП не привязана к одному исходному фрагменту."

    for item in items:
        details = item.validation_details or {}
        list_items = details.get("items")
        if not isinstance(list_items, list):
            continue
        first_evidence = None
        for list_item in list_items:
            validated = []
            proposed_evidence = list_item.get("evidence", [])
            for evidence in proposed_evidence:
                clause = znp_clauses.get(evidence.get("clause_id"))
                if clause is None:
                    continue
                quote = evidence.get("quote") or ""
                fragment = next((fragments_by_id[fragment_id] for fragment_id in clause.fragment_ids
                    if fragment_id in fragments_by_id
                    and fragments_by_id[fragment_id].document_id == znp_document_id
                    and _normalize_ws(quote) in _normalize_ws(fragments_by_id[fragment_id].text)), None)
                if fragment is None or not quote.strip():
                    continue
                validated_entry = {"document_id": fragment.document_id, "fragment_id": fragment.id,
                    "page": fragment.page, "clause_number": clause.clause_number, "quote": quote}
                validated.append(validated_entry)
                if first_evidence is None:
                    first_evidence = (validated_entry, clause, fragment)
            list_item["evidence"] = validated
            if not validated or len(validated) != len(proposed_evidence):
                list_item["status"] = "needs_review"
        if any(entry.get("status") != "fulfilled" for entry in list_items):
            if item.status == RequirementStatus.fulfilled:
                item.status = RequirementStatus.needs_review
            count = sum(entry.get("status") == "fulfilled" for entry in list_items)
            prefix = "Требует проверки."
            if item.status == RequirementStatus.missing:
                prefix = "Соответствие не установлено."
            explanation = f"{prefix} Подтверждено элементов: {count} из {len(list_items)}."
            if item.reasoning and "цитата ТУ не привязана" in item.reasoning:
                explanation = item.reasoning + " " + explanation
            item.reasoning = explanation
        if first_evidence:
            entry, clause, fragment = first_evidence
            item.matched_clause = ZNPClause(id="source", clause_number=clause.clause_number, text=clause.text,
                fragment_id=fragment.id, page=fragment.page, fragment_text=fragment.text)
            item.znp_quote = entry["quote"]
            item.znp_fragment_id = fragment.id
            item.znp_page = fragment.page
            item.znp_fragment_text = fragment.text
        else:
            item.matched_clause = None
            item.znp_quote = None
            item.znp_fragment_id = None
            item.znp_page = None
            item.znp_fragment_text = None


def _clause_from_atom(atom) -> Clause:
    first = atom.sources[0]
    return Clause(
        clause_number=atom.clause_number,
        text=atom.text,
        page=first.page,
        fragment_id=first.fragment_id,
        fragment_ids=[source.fragment_id for source in atom.sources],
        section_path=atom.section_path,
        fragment_text=first.text,
        warnings=atom.warnings,
    )


def _disambiguate_tu_numbers(document_id, items, *, existing=()):
    """Preserve distinct source occurrences when their persisted keys collide.

    Keep the first occurrence and all non-colliding keys unchanged. Reserve
    original keys before assigning suffixes so an existing label is not stolen.
    Source atom IDs, text, offsets and warnings remain untouched.
    """
    def key(item):
        return _requirement_key(document_id, item.clause_number, item.text)

    used = {key(item) for item in existing}
    reserved = used | {key(item) for item in items}
    result = []
    for item in items:
        original = item
        suffix = 2
        if key(item) in used:
            while True:
                item = replace(original, clause_number=_with_suffix(
                    original.clause_number, f"#{suffix}",
                ))
                if key(item) not in reserved and key(item) not in used:
                    break
                suffix += 1
        used.add(key(item))
        result.append(item)
    return result


def prepare_tu_sources(db: Session, document: Document):
    clauses = [clause for clause in _extract_clauses_from_doc(db, document)
               if not is_service_clause(clause.text)]
    fragments = db.scalars(select(Fragment).where(
        Fragment.document_id == document.id
    ).order_by(Fragment.page, Fragment.position)).all()
    if not fragments:
        return _disambiguate_tu_numbers(document.id, clauses), {}, None
    structural = atomize_document(document, fragments,
                                  merge_numbered_children=not requires_pdf_layout_review(document))
    if requires_pdf_layout_review(document) and structural:
        structural = _disambiguate_tu_numbers(document.id, structural)
        clauses = [_clause_from_atom(atom) for atom in structural
                   if not is_service_clause(atom.text)]
    else:
        clauses = _disambiguate_tu_numbers(document.id, clauses)
    atoms, ledger = tu_clause_sources(document, fragments, clauses, structural)
    return clauses, atoms, ledger


def _znp_schema(clause_id: str, clause: Clause, atom=None) -> ZNPClause:
    return ZNPClause(
        id=clause_id,
        clause_number=clause.clause_number,
        text=clause.text,
        fragment_id=clause.fragment_id,
        page=clause.page,
        fragment_text=clause.fragment_text,
        section_path=clause.section_path,
        sources=[asdict(source) for source in atom.sources] if atom else [],
        context_sources=[asdict(source) for source in atom.context_sources] if atom else [],
        warnings=list(atom.warnings) if atom else [],
    )


def _analyze_test_subset(
    tu_doc: Document,
    znp_doc: Document,
    tu_raw: list[Clause],
    db: Session,
    agent: ZnPFirstAgent,
    progress_callback: Callable[[str, int, int, str | None], None] | None,
    preview_znp_source_id: str | None = None,
) -> CheckRequirementsResponse:
    """Read-only preview; source-selected diagnostics retain the full TU pool.

    Restrict source inputs BEFORE DeepSeek atomization. Keep every child atom
    of those ten source clauses so splitting cannot silently drop evidence.
    """
    config = getattr(agent.ai, "config", settings)
    selected_tu = select_technical_preview(tu_raw, limit=10)
    diagnostics.record(
        "comparison.preview_selected", tu_count=len(selected_tu),
        targeted_disabled=True,
    )
    znp_fragments = db.scalars(
        select(Fragment).where(Fragment.document_id == znp_doc.id)
        .order_by(Fragment.page, Fragment.position)
    ).all()
    original_atoms = atomize_fragments(znp_doc.id, znp_fragments)
    source_atoms = select_technical_preview(original_atoms, limit=10)
    if preview_znp_source_id:
        source_atoms = [atom for atom in original_atoms if any(
            source.fragment_id == preview_znp_source_id for source in atom.sources
        )]
        if len(source_atoms) != 1:
            raise HTTPException(422, "Diagnostic source must identify exactly one ZnP atom in this document")
        # Keep the complete TU search pool: selecting the atom must never
        # preselect the expected TU match or alter candidate ranking.
        selected_tu = tu_raw
    if not selected_tu or not source_atoms:
        raise HTTPException(
            422, "Test mode needs eligible technical TU and ZnP clauses; "
                 "legal preambles and standards lists are excluded",
        )

    # One candidate batch per ZnP atom. Coverage budget reflects the ACTUAL
    # number of selected obligations, rather than 15 fixed requests for any
    # input. Nontechnical legal catalogs are excluded before paid work.
    override = getattr(agent, "grouped_matching_override", None)
    agent.grouped_matching = (config.requirements_grouped_matching_enabled
                              if override is None else override)
    agent.batch_stages = agent.grouped_matching and (
        config.requirements_stage_batching_enabled if agent.batch_stages is None else agent.batch_stages
    )
    agent.promote_points = bool(agent.batch_stages and agent.promote_points)
    agent.compact_format = bool(agent.batch_stages and agent.compact_format)
    agent.review_conditions = bool(agent.grouped_matching and getattr(agent, 'review_conditions', False))
    agent.conflict_first = bool(agent.grouped_matching and getattr(agent, 'conflict_first', False))
    agent.batch_size = 6 if agent.grouped_matching else 10
    agent.max_batches = 1
    # Preview tests the primary ZnP -> TU route and TU coverage only.
    # Reverse targeted matching is a separate, costly full-run fallback.
    agent.targeted_enabled = False
    expected_obligations = sum(
        max(1, len(_list_items(clause.text))) for clause in selected_tu
    )
    coverage_budget = min(30, max(16, expected_obligations * 2))
    ledger = TrackedRequirementsLLM(
        agent.ai,
        max_calls=min(55, config.requirements_llm_max_calls),
        atomization_limit=min(7, config.requirements_llm_atomization_calls),
        matching_limit=20,
        coverage_limit=coverage_budget,
        targeted_limit=0,
        contradictions_limit=3,
    )
    agent.ai = ledger
    atomization = semantic_atomize(source_atoms, ledger, enabled=config.requirements_semantic_atomization_enabled)
    chosen_atoms = atomization.atoms

    tu_schemas: list[TURequirement] = []
    tu_by_id: dict[str, Clause] = {}
    for index, clause in enumerate(selected_tu, start=1):
        rid = str(uuid5(
            NAMESPACE_URL,
            f"preview:{tu_doc.id}:{index}:{clause.clause_number}:{clause.text}",
        ))
        tu_by_id[rid] = clause
        tu_schemas.append(TURequirement(
            id=rid,
            clause_number=clause.clause_number,
            category=classify_requirement_category(clause.text),
            text=clause.text,
            fragment_id=clause.fragment_id,
            page=clause.page,
            fragment_text=clause.fragment_text,
            section_path=clause.section_path,
            sources=[{
                "fragment_id": fid,
                "page": fragment.page,
                "text": fragment.text.strip(),
            } for fid in clause.fragment_ids
              if (fragment := db.get(Fragment, fid)) is not None],
        ))

    znp_schemas: list[ZNPClause] = []
    znp_by_id: dict[str, Clause] = {}
    for atom in chosen_atoms:
        clause = _clause_from_atom(atom)
        znp_by_id[atom.id] = clause
        znp_schemas.append(_znp_schema(atom.id, clause, atom))

    if progress_callback:
        progress_callback("preparing", 0, len(tu_schemas), None)
    agent.bind_source_document(znp_doc.id, {fragment.id: fragment for fragment in znp_fragments})
    result = agent.verify_all(
        tu_schemas, znp_schemas, progress_callback=progress_callback,
    )
    primary_checked = sum(
        bool(trace.get("model_checked"))
        for trace in (result.trace_info or {}).get("agent_runs", [])
    )
    if primary_checked != len(znp_schemas):
        # No snapshot is saved and no global analysis rows are modified.
        # A failed mandatory search must not masquerade as a completed test.
        detail = _report_failed_ai_comparison(
            result.trace_info or {}, ledger, mode="test",
        )
        raise HTTPException(
            503,
            f"Test AI matching incomplete: {primary_checked} of "
            f"{len(znp_schemas)} ZnP atoms checked ({detail}). "
            "The previous comparison result was preserved.",
        )
    _attach_provenance(result.checked_requirements, tu_schemas, znp_schemas)
    fragments = {
        fragment.id: fragment
        for fragment in db.scalars(select(Fragment).where(
            Fragment.id.in_({
                fid for clause in selected_tu for fid in clause.fragment_ids
            } | {
                source.fragment_id for atom in chosen_atoms for source in atom.sources
            })
        )).all()
    }
    _apply_quote_provenance(
        result.checked_requirements, tu_by_id, znp_by_id, fragments, znp_doc.id,
    )
    # Provenance validation may downgrade a status; recompute the snapshot stats.
    result.stats = requirement_stats(row.status for row in result.checked_requirements)
    if result.trace_info is None:
        result.trace_info = {}
    apply_source_coverage_guard(
        result, source_coverage_ledger(znp_fragments, original_atoms),
        fragments_by_id=fragments,
    )
    result.trace_info["test_mode"] = {
        "enabled": True,
        "tu_limit": None if preview_znp_source_id else 10,
        "znp_limit": 10,
        "tu_selected": len(tu_schemas),
        "tu_obligations_estimated": expected_obligations,
        "coverage_call_budget": coverage_budget,
        "targeted_enabled": False,
        "technical_selection": not bool(preview_znp_source_id),
        "znp_source_clauses_selected": len(source_atoms),
        "znp_atoms_selected": len(znp_schemas),
        "znp_atoms_after_split": len(atomization.atoms),
        "truncated_after_atomization": False,
        "isolated": True,
        "preview_znp_source_id": preview_znp_source_id,
        "diagnostic_only": True,
    }
    result.trace_info["atomization"] = atomization.trace()
    result.trace_info["llm_usage"] = ledger.trace()
    if atomization.degraded or ledger.trace()["limit_reached"]:
        result.trace_info["degraded"] = True
    return result


@diagnostics.trace_comparison
def analyze_project_requirements(
    payload: AnalyzeProjectRequirementsRequest,
    db: Session,
    agent: ZnPFirstAgent,
    progress_callback: Callable[[str, int, int, str | None], None] | None = None,
    on_published: Callable[[CheckRequirementsResponse, Session], None] | None = None,
) -> CheckRequirementsResponse:
    config = getattr(agent.ai, "config", settings)
    project_id = payload.project_id
    diagnostics.record("comparison.documents", tu_document_id=payload.tu_document_id,
                       znp_document_id=payload.znp_document_id)
    preparation_started = perf_counter()
    atomization_ms = 0.0
    if progress_callback:
        progress_callback("reading", 0, 0, None)

    docs = db.scalars(select(Document).where(Document.project_id == project_id)).all()
    docs_by_id = {document.id: document for document in docs}

    if payload.tu_document_id:
        tu_doc = docs_by_id.get(payload.tu_document_id)
        if not tu_doc:
            raise HTTPException(404, "TU document not found in this project")
    else:
        tu_doc = next((document for document in docs if document.kind == DocumentKind.tu), None)

    if payload.znp_document_id:
        znp_doc = docs_by_id.get(payload.znp_document_id)
        if not znp_doc:
            raise HTTPException(404, "ZNP document not found in this project")
    else:
        znp_doc = next((document for document in docs if document.kind == DocumentKind.znp), None)

    if not tu_doc or not znp_doc:
        raise HTTPException(422, "Project must contain both TU (tu) and ZNP (znp) documents")
    if tu_doc.kind != DocumentKind.tu:
        raise HTTPException(422, "Selected TU document must have kind=tu")
    if znp_doc.kind != DocumentKind.znp:
        raise HTTPException(422, "Selected ZNP document must have kind=znp")

    pdf_review = any(requires_pdf_layout_review(doc) for doc in (tu_doc, znp_doc))
    if payload.preview_znp_source_id and not payload.test_mode:
        raise HTTPException(422, "preview_znp_source_id requires test_mode=true")
    if pdf_review and payload.test_mode:
        raise HTTPException(422, f"{TABLE_REVIEW}: используйте полную проверку источников.")
    tu_raw, tu_atoms, tu_coverage = prepare_tu_sources(db, tu_doc)
    znp_fragments = db.scalars(
        select(Fragment).where(Fragment.document_id == znp_doc.id)
        .order_by(Fragment.page, Fragment.position)
    ).all()
    original_atoms = atomize_document(znp_doc, znp_fragments) if znp_fragments else []
    # The structural path is authoritative for indexed ZnP, including short
    # unnumbered documents and tables that the legacy extractor drops.
    znp_raw = ([_clause_from_atom(atom) for atom in original_atoms] if znp_fragments
               else _extract_clauses_from_doc(db, znp_doc))
    diagnostics.record(
        "comparison.clauses_extracted",
        tu_clauses=len(tu_raw), znp_clauses=len(znp_raw),
        tu_chars=sum(len(x.text) for x in tu_raw),
        znp_chars=sum(len(x.text) for x in znp_raw),
        tu_longest=max((len(x.text) for x in tu_raw), default=0),
        znp_longest=max((len(x.text) for x in znp_raw), default=0),
    )
    if (not tu_raw or not znp_raw) and (payload.test_mode or not config.requirements_source_recovery_enabled):
        raise HTTPException(422, "No useful TU requirements or ZNP clauses extracted; check OCR and document structure")
    if progress_callback:
        progress_callback("preparing", 0, len(tu_raw), None)

    fragment_ids = {
        fragment_id
        for clause in [*tu_raw, *znp_raw]
        for fragment_id in clause.fragment_ids
        if fragment_id
    }
    fragments_by_id = {
        fragment.id: fragment
        for fragment in (
            db.scalars(select(Fragment).where(Fragment.id.in_(fragment_ids))).all()
            if fragment_ids else []
        )
    }

    if payload.test_mode:
        return _analyze_test_subset(
            tu_doc, znp_doc, tu_raw, db, agent, progress_callback,
            preview_znp_source_id=payload.preview_znp_source_id,
        )

    # The project-workspace comparison uses conservative ZnP atoms, not the
    # legacy numbered-clause splitting. Each atom retains exact source spans.
    conservative_atoms = []
    atomization_trace = None
    source_coverage = None
    fragments_by_id.update({fragment.id: fragment for fragment in znp_fragments})
    if znp_fragments:
        source_coverage = source_coverage_ledger(znp_fragments, original_atoms)
        diagnostics.record(
            "comparison.source_coverage",
            **{key: value for key, value in source_coverage_summary(
                source_coverage,
            ).items() if key != "unclassified_fragment_ids"},
        )
        # Missing structural roles are a diagnostic, not an admission gate.
        # The result guard still protects incomplete evidence.
    tu_fragments = db.scalars(select(Fragment).where(
        Fragment.document_id == tu_doc.id
    ).order_by(Fragment.page, Fragment.position)).all()
    fragments_by_id.update({fragment.id: fragment for fragment in tu_fragments})
    candidates = [
        *source_candidates(tu_fragments, tu_coverage, side="tu",
                           layout_unverified=requires_pdf_layout_review(tu_doc)
                           and not has_local_pdf_layout_markers(tu_doc, tu_fragments)),
        *source_candidates(znp_fragments, source_coverage, side="znp",
                           layout_unverified=requires_pdf_layout_review(znp_doc)
                           and not has_local_pdf_layout_markers(znp_doc, znp_fragments)),
    ]
    # Review all uncertain sources in full mode, subject to the overall budget.
    recovery_limit = None if config.requirements_source_recovery_enabled else 0
    override = getattr(agent, "grouped_matching_override", None)
    agent.grouped_matching = (config.requirements_grouped_matching_enabled
                              if override is None else override)
    agent.batch_stages = agent.grouped_matching and (
        config.requirements_stage_batching_enabled if agent.batch_stages is None else agent.batch_stages
    )
    agent.promote_points = bool(agent.batch_stages and agent.promote_points)
    agent.compact_format = bool(agent.batch_stages and agent.compact_format)
    agent.review_conditions = bool(agent.grouped_matching and getattr(agent, 'review_conditions', False))
    agent.conflict_first = bool(agent.grouped_matching and getattr(agent, 'conflict_first', False))
    local_roles = local_recovery_roles(candidates)
    recovery_plan = planned_candidates(candidates, len(candidates) if recovery_limit is None else 0)
    recovery_batches = (grouped_recovery_batches(recovery_plan, by_section=agent.batch_stages, config=config)
                        if agent.grouped_matching else None)
    llm_ledger = TrackedRequirementsLLM(
        agent.ai,
        max_calls=config.requirements_llm_max_calls,
        atomization_limit=config.requirements_llm_atomization_calls,
        # Reverse search shares the overall request/token budgets. Do not
        # pause an entire full comparison at a separate targeted threshold.
        targeted_limit=None,
        source_recovery_limit=recovery_limit,
    )
    agent.ai = llm_ledger
    agent.parallelism = config.requirements_llm_parallelism
    if znp_fragments:
        diagnostics.record(
            "comparison.source_atoms", count=len(original_atoms),
            max_chars=max((len(a.text) for a in original_atoms), default=0),
        )
    # Estimate grouped primary calls from actual section boundaries and
    # the output budget. Context splits, retries and later searches can add
    # calls; the live ledger still enforces the real limit.
    grouped_baseline = None
    if agent.grouped_matching and original_atoms:
        from types import SimpleNamespace
        structural_rows = [SimpleNamespace(
            section_path=a.section_path, clause_number=a.clause_number,
            sources=[asdict(source) for source in a.sources],
        ) for a in original_atoms]
        max_rows = max(1, (config.grouped_output_target - 100) // 200)
        grouped_baseline = sum((len(section) + max_rows - 1) // max_rows
                               for section in section_groups(structural_rows, fragments_by_id))
    # Full runs may visit every ranked page; explicit preview caps remain unchanged.
    agent.max_batches = max(agent.max_batches, (len(tu_raw) + agent.batch_size - 1) // agent.batch_size)
    # Check the first-pass budget before either path can make paid requests.
    plan = plan_full_run(
        tu_clauses=tu_raw,
        znp_source_atoms=len(original_atoms) if znp_fragments else len(znp_raw),
        atomization_eligible=(atomization_workload(original_atoms)["eligible"]
                              if znp_fragments and config.requirements_semantic_atomization_enabled else 0),
        max_calls=llm_ledger.max_calls,
        atomization_limit=llm_ledger.phase_limits["atomization"],
        targeted_limit=llm_ledger.phase_limits["targeted"],
        matching_batches=agent.max_batches,
        targeted_enabled=agent.targeted_enabled,
        source_recovery_planned=(len(recovery_batches) if recovery_batches is not None
                                 else len(recovery_plan)),
        recovered_znp_max=sum(item.side == "znp" for item in recovery_plan)
        + sum(item.side == "znp" and item.local_role == "technical" for item in candidates),
        recovered_tu_max=sum(item.side == "tu" for item in recovery_plan)
        + sum(item.side == "tu" and item.local_role == "technical" for item in candidates),
        grouped_matching_baseline=grouped_baseline,
    )
    diagnostics.record("comparison.budget_preflight", **plan.as_dict())
    if plan.blockers:
        diagnostics.record(
            "comparison.budget_preflight_refused",
            blockers=plan.blockers, no_paid_calls=True,
        )
        raise HTTPException(status_code=422, detail=plan.refusal_message())

    try:
        roles = (review_grouped_candidates(recovery_batches, agent.ai, parallelism=agent.parallelism)
                 if recovery_batches is not None else
                 review_candidates(recovery_plan, agent.ai, parallelism=agent.parallelism))
    except DeepSeekError as exc:
        raise HTTPException(503, "Source role review interrupted; no new result saved") from exc
    roles = {**roles, **local_roles}
    reviewed = {"tu": set(), "znp": set()}
    secondary_atoms = []
    recovered_znp = []
    recovered_tu = []
    for candidate in candidates:
        role = roles.get(candidate.fragment_id, "uncertain")
        if role in ("technical", "metadata"):
            reviewed[candidate.side].add(candidate.fragment_id)
        if role == "technical":
            if candidate.side == "tu":
                recovered_tu.append(candidate.atom)
            else:
                recovered_znp.append(candidate.atom)
        elif candidate.side == "znp":
            # Even a model-classified metadata fragment stays in reverse
            # retrieval and independent contradiction search.
            secondary_atoms.append(candidate.atom)
    for atom in _disambiguate_tu_numbers(tu_doc.id, recovered_tu, existing=tu_raw):
        clause = _clause_from_atom(atom)
        tu_raw.append(clause)
        tu_atoms[(clause.clause_number, clause.text)] = atom
    recovered_tu_count = len(recovered_tu)
    recovery_trace = {
        "enabled": config.requirements_source_recovery_enabled,
        "planned": len(recovery_plan),
        "planned_requests": len(recovery_batches) if recovery_batches is not None else len(recovery_plan),
        "reviewed": len(roles),
        "deterministic_technical": sum(role == "technical" for role in local_roles.values()),
        "model_reviewed": len(roles) - len(local_roles),
        "technical": sum(role == "technical" for role in roles.values()),
        "metadata": sum(role == "metadata" for role in roles.values()),
        "uncertain": sum(role == "uncertain" for role in roles.values()),
        "recovered_tu": recovered_tu_count,
        "recovered_znp": len(recovered_znp),
        "secondary_znp": len(secondary_atoms),
        "roles": roles,
    }
    diagnostics.record("comparison.source_recovery", **{
        key: value for key, value in recovery_trace.items() if key != "roles"
    })

    if znp_fragments:
        atomization_started = perf_counter()
        semantic_result = semantic_atomize(original_atoms, agent.ai, enabled=config.requirements_semantic_atomization_enabled)
        atomization_ms = (perf_counter()-atomization_started)*1000
        conservative_atoms = [*semantic_result.atoms, *recovered_znp]
        atomization_trace = semantic_result.trace()
        diagnostics.record("comparison.atomization_complete", **atomization_trace)
        znp_raw = [_clause_from_atom(atom) for atom in conservative_atoms]
        if not znp_raw:
            raise HTTPException(
                422, "No traceable ZnP statements extracted; check document structure"
            )

    if not tu_raw or not znp_raw:
        raise HTTPException(422, "No useful TU requirements or ZNP clauses extracted after source review")

    existing_requirements = db.scalars(
        select(DBTURequirement).where(DBTURequirement.project_id == project_id,
                                      DBTURequirement.document_id == tu_doc.id)
    ).all()
    existing_verifications = db.scalars(
        select(RequirementVerification)
        .where(RequirementVerification.project_id == project_id)
    ).all()
    existing_findings = db.scalars(
        select(Finding).where(
            Finding.project_id == project_id,
            Finding.module == "requirements",
        )
    ).all()

    # Legacy or parallel runs may have left exact duplicates. Merge them before
    # matching so the next analysis does not keep both copies.
    deduplicated = _deduplicate_requirements(
        db, existing_requirements, existing_verifications, existing_findings,
    )
    if deduplicated:
        db.flush()
        existing_requirements = db.scalars(
            select(DBTURequirement).where(DBTURequirement.project_id == project_id,
                                      DBTURequirement.document_id == tu_doc.id)
        ).all()
        existing_verifications = db.scalars(
            select(RequirementVerification)
            .where(RequirementVerification.project_id == project_id)
        ).all()
        existing_findings = db.scalars(
            select(Finding).where(
                Finding.project_id == project_id,
                Finding.module == "requirements",
            )
        ).all()

    existing_by_key = {
        _requirement_key(
            requirement.document_id, requirement.clause_number, requirement.text,
        ): requirement
        for requirement in existing_requirements
    }
    existing_findings = [f for f in existing_findings if _finding_in_pair(f, tu_doc.id, znp_doc.id)]
    accepted_ids = _accepted_requirement_ids(existing_findings, existing_requirements)
    verifications_by_requirement: dict[str, list[RequirementVerification]] = {}
    for verification in existing_verifications:
        if verification.znp_document_id != znp_doc.id:
            continue
        verifications_by_requirement.setdefault(
            verification.requirement_id, [],
        ).append(verification)
    verification_by_requirement: dict[str, RequirementVerification] = {}
    for requirement_id, items in verifications_by_requirement.items():
        best = _best_verification(items, accepted_ids)
        if best is not None:
            verification_by_requirement[requirement_id] = best

    analysis = {
        "created": 0,
        "updated": 0,
        "preserved_human": 0,
        "preserved_findings": 0,
        "removed": deduplicated,
        "force": payload.force,
    }

    tu_schemas: list[TURequirement] = []
    tu_clauses: dict[str, Clause] = {}
    db_requirements: dict[str, DBTURequirement] = {}
    for clause in tu_raw:
        tu_atom = tu_atoms.get((clause.clause_number, clause.text))
        category = classify_requirement_category(clause.text)
        key = _requirement_key(tu_doc.id, clause.clause_number, clause.text)
        db_requirement = existing_by_key.get(key)
        if db_requirement is None:
            # Stable IDs are required to recreate identical LLM prompts
            # after a crash before this transaction commits.
            stable_id = str(uuid5(NAMESPACE_URL, repr(key)))
            db_requirement = DBTURequirement(
                id=stable_id,
                project_id=project_id,
                document_id=tu_doc.id,
                clause_number=clause.clause_number,
                category=DBRequirementCategory(category.value),
                text=clause.text,
                fragment_id=clause.fragment_id,
                page=clause.page,
            )
            db.add(db_requirement)
            db.flush()
            existing_by_key[key] = db_requirement
            analysis["created"] += 1
        else:
            db_requirement.category = DBRequirementCategory(category.value)
            db_requirement.text = clause.text
            db_requirement.fragment_id = clause.fragment_id
            db_requirement.page = clause.page
            analysis["updated"] += 1
        db_requirements[db_requirement.id] = db_requirement
        tu_clauses[db_requirement.id] = clause
        tu_schemas.append(
            TURequirement(
                id=db_requirement.id,
                clause_number=clause.clause_number,
                category=category,
                text=clause.text,
                fragment_id=clause.fragment_id,
                page=clause.page,
                fragment_text=clause.fragment_text,
                section_path=clause.section_path,
                sources=[asdict(s) for s in tu_atom.sources] if tu_atom else [
                    {"fragment_id": fid, "page": fragments_by_id[fid].page,
                     "text": fragments_by_id[fid].text.strip()}
                    for fid in clause.fragment_ids if fid in fragments_by_id
                ],
                context_sources=[asdict(s) for s in tu_atom.context_sources] if tu_atom else [],
                warnings=list(tu_atom.warnings) if tu_atom else ([TABLE_REVIEW] if requires_pdf_layout_review(tu_doc) else list(clause.warnings)),
            )
        )

    # Stale requirements survive if an engineer confirmed them or an accepted finding points to them.
    for requirement in existing_requirements:
        if requirement.id in db_requirements:
            continue
        if any(v.requirement_id == requirement.id and v.znp_document_id != znp_doc.id
               for v in existing_verifications):
            continue
        has_human_verdict = any(
            verification.requirement_id == requirement.id
            and verification.is_confirmed_by_human
            for verification in existing_verifications
        )
        has_accepted_finding = any(
            finding.review_status == FindingReviewStatus.accepted
            and _finding_matches(finding, requirement)
            for finding in existing_findings
        )
        if payload.force or not (has_human_verdict or has_accepted_finding):
            for verification in existing_verifications:
                if verification.requirement_id == requirement.id:
                    db.delete(verification)
            db.delete(requirement)
            analysis["removed"] += 1
    db.flush()

    znp_schemas: list[ZNPClause] = []
    znp_clauses: dict[str, Clause] = {}
    for idx, clause in enumerate(znp_raw, start=1):
        atom = conservative_atoms[idx - 1] if conservative_atoms else None
        clause_id = atom.id if atom else f"znp-{idx}"
        znp_clauses[clause_id] = clause
        znp_schemas.append(_znp_schema(clause_id, clause, atom))

    secondary_schemas = []
    for atom in secondary_atoms:
        clause = _clause_from_atom(atom)
        znp_clauses[atom.id] = clause
        secondary_schemas.append(_znp_schema(atom.id, clause, atom))

    agent.max_batches = max(agent.max_batches, (len(tu_schemas) + agent.batch_size - 1) // agent.batch_size)
    llm_ledger.configure_full_run_limits(
        atom_count=len(znp_schemas),
        obligation_count=sum(len(build_obligations(item)) for item in tu_schemas),
        requirement_count=len(tu_schemas),
        matching_batches=agent.max_batches,
    )

    diagnostics.record(
        "comparison.verification_start", tu_count=len(tu_schemas),
        znp_count=len(znp_schemas),
        budget=llm_ledger.trace(),
    )
    agent.bind_source_document(znp_doc.id, fragments_by_id, tu_document_id=tu_doc.id)
    verification_started = perf_counter()
    verify_kwargs = {}
    if progress_callback:
        verify_kwargs["progress_callback"] = progress_callback
    if secondary_schemas:
        verify_kwargs["secondary_znp_clauses"] = secondary_schemas
    response = agent.verify_all(tu_schemas, znp_schemas, **verify_kwargs)
    znp_schemas.extend(secondary_schemas)
    verification_finished = perf_counter()
    diagnostics.record(
        "comparison.verification_complete",
        status_counts=response.stats,
        degraded=bool((response.trace_info or {}).get("degraded")),
        provider_failure_type=(response.trace_info or {}).get("model_failure_kind"),
        llm_usage=llm_ledger.trace(),
    )
    if response.trace_info is None:
        response.trace_info = {}
    response.trace_info["source_recovery"] = recovery_trace
    if atomization_trace is not None:
        response.trace_info["atomization"] = atomization_trace
        if atomization_trace["degraded"]:
            response.trace_info["degraded"] = True
    response.trace_info["llm_usage"] = llm_ledger.trace()
    if response.trace_info["llm_usage"]["limit_reached"]:
        response.trace_info["degraded"] = True
    stages = response.trace_info.get("comparison_stages") or {}
    coverage_unreviewed = stages.get("coverage", {}).get("unreviewed", 0)
    matching_unreviewed = stages.get("matching", {}).get("unreviewed", 0)
    if response.trace_info.get("model_failure_kind") in {
        "DeepSeekConnectionError", "DeepSeekAPIError", "DeepSeekResponseError"
    }:
        # A real provider interruption is still a recoverable failure, not a
        # completed comparison. Checkpointed jobs also preserve pause signals.
        detail = _report_failed_ai_comparison(
            response.trace_info, llm_ledger, mode="full",
        )
        diagnostics.record(
            "comparison.persistence_blocked",
            failure_kind=response.trace_info.get("model_failure_kind"),
            coverage_unreviewed=coverage_unreviewed,
            matching_unreviewed=matching_unreviewed,
            llm_usage=llm_ledger.trace(),
        )
        raise HTTPException(
            503,
            f"DeepSeek comparison interrupted ({detail}). "
            "No new result was saved; the previous result remains current.",
        )
    targeted_unreviewed = stages.get("targeted", {}).get("incomplete_requirements", 0)
    audit_unreviewed = stages.get("contradictions", {}).get("unreviewed", 0)
    incomplete = bool(matching_unreviewed or coverage_unreviewed or targeted_unreviewed
                      or audit_unreviewed or stages.get("contradictions", {}).get("failed")
                      or stages.get("matching", {}).get("limited")
                      or stages.get("targeted", {}).get("limit_reached"))
    response.trace_info["assessment_state"] = "incomplete" if incomplete else "complete"
    if incomplete:
        # Preserve a diagnostic snapshot, never overwrite official findings
        # or human decisions with an unfinished automatic assessment.
        partial = {
            "matching_unreviewed": matching_unreviewed,
            "coverage_unreviewed": coverage_unreviewed,
            "targeted_unreviewed": targeted_unreviewed,
            "audit_unreviewed": audit_unreviewed,
        }
        response.trace_info["partial_result"] = partial
        response.trace_info["degraded"] = True
        for item in response.checked_requirements:
            details = item.validation_details or {}
            # Legacy reports have no comparison snapshot. Persist the global
            # summary separately from the requirement-local warning.
            details["comparison_partial_result"] = partial
            pending_ids = details.get("matching_pending_atom_ids")
            # Older producers without local matching diagnostics fail closed.
            local_matching = (matching_unreviewed if pending_ids is None
                              else len(pending_ids))
            unchecked_conditions = sum(
                row.get("checked") is False
                for row in details.get("obligation_coverage", [])
            )
            if local_matching or unchecked_conditions or item.status == RequirementStatus.missing:
                details["partial_result"] = {
                    "matching_unreviewed": local_matching,
                    "coverage_unreviewed": unchecked_conditions,
                }
            item.validation_details = details
            if (not item.is_confirmed_by_human and
                    (local_matching or unchecked_conditions or
                     item.status == RequirementStatus.missing)):
                if item.status != RequirementStatus.needs_review:
                    item.reasoning = (
                        "Автоматическая проверка не завершена. "
                        "Сохранённые доказательства требуют решения инженера."
                    )
                item.status = RequirementStatus.needs_review
                item.automatic_status = RequirementStatus.needs_review
                item.confidence_score = 0.0
        diagnostics.record(
            "comparison.partial_result_prepared",
            **partial,
            llm_usage=llm_ledger.trace(),
        )
    if progress_callback:
        progress_callback("persisting", len(tu_schemas), len(tu_schemas), None)
    _attach_provenance(response.checked_requirements, tu_schemas, znp_schemas)
    _apply_quote_provenance(
        response.checked_requirements, tu_clauses, znp_clauses, fragments_by_id, znp_doc.id,
        znp_owners={item.id: item for item in [*znp_schemas, *secondary_schemas]},
    )
    apply_source_coverage_guard(response, source_coverage, reviewed_fragment_ids=reviewed["znp"],
                                fragments_by_id=fragments_by_id)
    apply_source_coverage_guard(response, tu_coverage, side="tu", reviewed_fragment_ids=reviewed["tu"],
                                fragments_by_id=fragments_by_id)
    from app.requirements.stage_diagnostics import requirement_stage_summary
    stage_summary = requirement_stage_summary(response)
    if response.trace_info is None:
        response.trace_info = {}
    response.trace_info["requirement_stage_summary"] = stage_summary
    diagnostics.record("comparison.requirement_stage_summary", **stage_summary)
    if incomplete:
        response.stats = requirement_stats(item.status for item in response.checked_requirements)
        # Preparation may have created/deleted requirements in this transaction.
        # Roll all of that back before saving the read-only diagnostic result.
        db.rollback()
        if on_published is not None:
            on_published(response, db)
            db.commit()
        return response
    for item in response.checked_requirements:
        db_requirement = db_requirements.get(item.requirement.id)
        item.automatic_status = item.status
        if db_requirement is not None and item.tu_fragment_id:
            db_requirement.fragment_id = item.tu_fragment_id
            db_requirement.page = item.tu_page

    matched_finding_ids: set[str] = set()
    for item in response.checked_requirements:
        matched_clause_number = (
            item.matched_clause.clause_number if item.matched_clause else None
        )
        matched_clause_text = item.matched_clause.text if item.matched_clause else None

        verification = verification_by_requirement.get(item.requirement.id)
        preserved_human = bool(
            verification is not None
            and verification.is_confirmed_by_human
            and not payload.force
        )

        if verification is None:
            verification = RequirementVerification(
                id=item.id,
                project_id=project_id,
                requirement_id=item.requirement.id,
                znp_document_id=znp_doc.id,
                status=DBRequirementStatus(item.status.value),
                method=item.method,
                confidence_score=item.confidence_score,
                matched_znp_clause_number=matched_clause_number,
                matched_znp_text=matched_clause_text,
                matched_znp_fragment_id=item.znp_fragment_id,
                matched_znp_page=item.znp_page,
                tu_quote=item.tu_quote,
                znp_quote=item.znp_quote,
                reasoning=item.reasoning,
                validation_details=item.validation_details,
                is_confirmed_by_human=False,
            )
            db.add(verification)
            verification_by_requirement[item.requirement.id] = verification
        elif preserved_human:
            # Re-analysis must not silently replace the evidence used in a
            # confirmed engineer decision. Keep the original matched passage,
            # quote and source location together with the manual verdict.
            analysis["preserved_human"] += 1
            item.id = verification.id
            item.matched_clause = (
                ZNPClause(
                    id=f"znp-preserved-{verification.id}",
                    clause_number=verification.matched_znp_clause_number or "—",
                    text=verification.matched_znp_text,
                    fragment_id=verification.matched_znp_fragment_id,
                    page=verification.matched_znp_page,
                    fragment_text=(
                        fragments_by_id[verification.matched_znp_fragment_id].text
                        if verification.matched_znp_fragment_id in fragments_by_id
                        else None
                    ),
                )
                if verification.matched_znp_text else None
            )
            item.znp_fragment_id = verification.matched_znp_fragment_id
            item.znp_page = verification.matched_znp_page
            item.znp_fragment_text = (
                fragments_by_id[verification.matched_znp_fragment_id].text
                if verification.matched_znp_fragment_id in fragments_by_id
                else None
            )
            item.confidence_score = verification.confidence_score or 0.0
            item.tu_quote = verification.tu_quote
            item.znp_quote = verification.znp_quote
            item.reasoning = verification.reasoning
            item.automatic_status = RequirementStatus(verification.status.value)
            item.validation_details = verification.validation_details
            item.method = verification.method
            item.is_confirmed_by_human = True
            item.human_override_status = (
                RequirementStatus(verification.human_override_status.value)
                if verification.human_override_status
                else None
            )
            item.human_comment = verification.human_comment
            if item.human_override_status is not None:
                item.status = item.human_override_status
        else:
            verification.status = DBRequirementStatus(item.status.value)
            verification.method = item.method
            verification.confidence_score = item.confidence_score
            verification.matched_znp_clause_number = matched_clause_number
            verification.matched_znp_text = matched_clause_text
            verification.matched_znp_fragment_id = item.znp_fragment_id
            verification.matched_znp_page = item.znp_page
            verification.tu_quote = item.tu_quote
            verification.znp_quote = item.znp_quote
            verification.reasoning = item.reasoning
            verification.validation_details = item.validation_details
            if payload.force:
                verification.is_confirmed_by_human = False
                verification.human_override_status = None
                verification.human_comment = None
            item.id = verification.id

        db_requirement = db_requirements[item.requirement.id]
        current_finding = next(
            (
                finding
                for finding in existing_findings
                if finding.id not in matched_finding_ids
                and _finding_matches(finding, db_requirement)
            ),
            None,
        )
        if current_finding is not None:
            matched_finding_ids.add(current_finding.id)

        if (
            current_finding is not None
            and current_finding.review_status != FindingReviewStatus.pending
            and not payload.force
        ):
            analysis["preserved_findings"] += 1
            continue

        needs_finding = item.status in (
            RequirementStatus.missing,
            RequirementStatus.needs_review,
        )
        if not needs_finding:
            if current_finding is not None:
                db.delete(current_finding)
            continue

        evidence_list = [
            {
                "document_id": tu_doc.id,
                "znp_document_id": znp_doc.id,
                "requirement_id": item.requirement.id,
                "fragment_id": item.tu_fragment_id,
                "page": item.tu_page if item.tu_page is not None else 1,
                "quote": item.tu_quote or item.requirement.text[:200],
            }
        ]
        if item.matched_clause and item.znp_quote:
            evidence_list.append({
                "document_id": znp_doc.id,
                "requirement_id": item.requirement.id,
                "fragment_id": item.znp_fragment_id,
                "page": item.znp_page if item.znp_page is not None else 1,
                "quote": item.znp_quote,
            })
        for list_item in (item.validation_details or {}).get("items", []):
            for evidence in list_item.get("evidence", []):
                entry = {"document_id": evidence["document_id"], "requirement_id": item.requirement.id,
                    "fragment_id": evidence["fragment_id"], "page": evidence["page"], "quote": evidence["quote"]}
                if entry not in evidence_list:
                    evidence_list.append(entry)

        finding_type = (
            "missing_requirement"
            if item.status == RequirementStatus.missing
            else "needs_review"
        )
        severity = "error" if item.status == RequirementStatus.missing else "warning"
        suggested_action = (
            "Дополнить ЗнП пропущенным требованием ТУ"
            if item.status == RequirementStatus.missing
            else "Проверить соответствие параметров ТУ и ЗнП инженером"
        )
        if current_finding is None:
            db.add(
                Finding(
                    project_id=project_id,
                    module="requirements",
                    type=finding_type,
                    severity=severity,
                    explanation=f"[{item.requirement.clause_number}] {item.reasoning}",
                    suggested_action=suggested_action,
                    evidence=evidence_list,
                )
            )
        else:
            current_finding.type = finding_type
            current_finding.severity = severity
            current_finding.explanation = (
                f"[{item.requirement.clause_number}] {item.reasoning}"
            )
            current_finding.suggested_action = suggested_action
            current_finding.evidence = evidence_list
            if payload.force:
                current_finding.review_status = FindingReviewStatus.pending

    for finding in existing_findings:
        if finding.id in matched_finding_ids:
            continue
        if payload.force or finding.review_status == FindingReviewStatus.pending:
            db.delete(finding)

    if response.trace_info is None:
        response.trace_info = {}
    response.trace_info["analysis"] = analysis
    response.stats = requirement_stats(item.status for item in response.checked_requirements)
    completed = db.get(RequirementAnalysis, (tu_doc.id, znp_doc.id))
    if completed is None:
        completed = RequirementAnalysis(tu_document_id=tu_doc.id, znp_document_id=znp_doc.id)
        db.add(completed)
    completed.requirement_ids = [item.requirement.id for item in response.checked_requirements]
    completed.completed_at = datetime.now(timezone.utc)

    # The official snapshot must commit atomically with verifications and
    # findings; otherwise a crash between two commits loses the run history.
    response.trace_info['stage_timings_ms'] = dict(
        preparation=max(0.0, (verification_started-preparation_started)*1000-atomization_ms),
        semantic_atomization=atomization_ms,
        agent=(verification_finished-verification_started)*1000,
        result_validation_and_db_preparation=(perf_counter()-verification_finished)*1000,
    )
    if on_published is not None:
        on_published(response, db)
    db.commit()
    return response
