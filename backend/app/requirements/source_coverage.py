"""Source completeness ledger for conservative ZnP extraction.

Never infer that a parser fragment is safe to ignore just because it was
not extracted into an atom. Only unambiguously administrative/empty fragments
receive an excluded role; remaining gaps need manual classification.

The ledger contains provenance hashes and IDs, never private source text.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import replace
from hashlib import sha256
import re
from typing import Sequence

from app.core.models import Fragment
from app.documents.parser import OCR_OPERATOR_REVIEW, ocr_operator_requires_review
from app.requirements.atomization import DocumentAtom, is_identity_preamble
from app.requirements.extraction import is_noise, is_toc_line, is_table_header, is_table_description, is_table_caption, is_table_metadata, blank_signature_table_ids, verified_toc_metadata_ids, verified_cover_caption_ids
from app.requirements.schemas import AtomSource


def _declares_incomplete(text: str) -> bool:
    return bool(re.search(r'не\s+полный\s+документ|показаны\s+только\s+выбранные\s+исходные\s+строки', text, re.I))


def _skip_reason(fragment: Fragment, *, side: str = "znp") -> str | None:
    text = (fragment.text or "").strip()
    if not text:
        return None if fragment.extraction_method == "ocr" else "empty"
    if fragment.block_type == "page_furniture":
        return "page_furniture"
    if fragment.block_type == "toc" or is_toc_line(text):
        return "toc"
    if text.casefold().strip(" .:") in ("оглавление", "содержание"):
        return "toc_heading"
    if text.casefold().strip(' .:') in ('задание на проектирование', 'технические условия'):
        return 'document_title'
    if side == "tu":
        # Explicit administrative reference, not a technical section with
        # additional obligations. Never exclude the entire catalog by title.
        if re.fullmatch(r"основание:\s*заявка\s*№\s*[\w/-]+\s+на\s+присоединение[.]?", text, re.I):
            return "administrative_application_reference"
        if re.fullmatch(r"(?:приложение\s+[А-ЯA-Z]\.\s*)?(?:перечень|список)\s+сокращений(?:\s*\n\s*сокращение\s+расшифровка)?", text, re.I):
            return "abbreviation_catalog_heading"
        if fragment.block_type == "table_row" and re.fullmatch(r"сокращение\s*\|\s*расшифровка", text, re.I):
            return "abbreviation_catalog_header"
    # A short table cell such as "10", "6" or "А" can be an electrical
    # parameter. Never classify it as disposable noise just because it is
    # short or numeric. The same applies to standalone numeric values.
    if fragment.block_type == "table_row" or text.isdecimal():
        return None
    if is_noise(text):
        return "noise"
    return None


_NORMATIVE_CATALOG_RE = re.compile(
    r"\b(?:перечень|список)\s+нормативн\w*\s+"
    r"(?:документ\w*|акт\w*)\b",
    re.IGNORECASE,
)
_NUMBERED_REFERENCE_RE = re.compile(
    r"^\s*\d{1,4}[.)]\s+(?:ГОСТ|СП\s|СНиП|СН\s|СТО\s|ПУЭ|"
    r"РД\s|Правила\s|Приказ\s)",
    re.IGNORECASE,
)


def _review_hint(fragment: Fragment) -> str | None:
    """A triage hint is NOT a source role and never clears a safety gate."""
    text = (fragment.text or "").strip()
    section = fragment.section_path or ""
    if is_table_header(text) or is_table_description(text) or is_table_caption(text):
        return 'structural_table_context_unverified'
    if (_NORMATIVE_CATALOG_RE.search(section)
            and _NUMBERED_REFERENCE_RE.match(text)):
        return "normative_reference_candidate"
    return None


def source_coverage_ledger(
    fragments: Sequence[Fragment],
    atoms: Sequence[DocumentAtom],
    *, side: str = "znp",
) -> dict:
    """Classify each fragment as source, context, excluded, or unclassified.

    This audits the full *parser* output, not the semantic search candidates.
    No generated verdict or LLM response influences classification.
    """
    signature_ids = blank_signature_table_ids(fragments)
    toc_ids = verified_toc_metadata_ids(fragments)
    cover_caption_ids = verified_cover_caption_ids(fragments)
    source_ids = {s.fragment_id for atom in atoms for s in atom.sources}
    context_ids = {s.fragment_id for atom in atoms for s in atom.context_sources}
    incompleteness_ids = {f.id for f in fragments if _declares_incomplete(f.text or '')}
    ranges = {}
    for atom in atoms:
        for source in (*atom.sources, *atom.context_sources):
            ranges.setdefault(source.fragment_id, []).append(source)
    by_role = Counter()
    unclassified_by_block_type = Counter()
    excluded_by_reason = Counter()
    review_hints = Counter()
    records = []
    seen = set()
    for fragment in fragments:
        if fragment.id in seen:
            raise ValueError(f"Duplicate source fragment ID: {fragment.id}")
        seen.add(fragment.id)
        reason = None
        covered = [False] * len(fragment.text or "")
        for source in ranges.get(fragment.id, []):
            if (source.start_offset < 0 or source.end_offset > len(covered)
                    or source.start_offset >= source.end_offset
                    or fragment.text[source.start_offset:source.end_offset] != source.text):
                raise ValueError("Invalid source span")
            covered[source.start_offset:source.end_offset] = [True] * (source.end_offset - source.start_offset)
        partial = bool(ranges.get(fragment.id)) and any(
            not checked and not char.isspace()
            for checked, char in zip(covered, fragment.text)
        )
        if ocr_operator_requires_review(fragment):
            role = "unclassified"
            reason = OCR_OPERATOR_REVIEW
            unclassified_by_block_type[fragment.block_type or "unknown"] += 1
        elif partial:
            role = "unclassified"
            reason = "partial_source_coverage"
            unclassified_by_block_type[fragment.block_type or "unknown"] += 1
        elif fragment.id in source_ids:
            role = "atom_source"
        elif fragment.id in context_ids:
            role = "context_only"
            if fragment.id in incompleteness_ids:
                reason = 'document_incompleteness_notice'
        elif fragment.id in incompleteness_ids:
            # A notice can coexist with technical material. Only a standalone
            # notice may be classified without a verified source/context span.
            if re.fullmatch(r'\s*(?:внимание\s*[:!—-]?\s*)?не\s+полный\s+документ[.!\s]*',
                            fragment.text or '', re.I):
                role = 'context_only'
                reason = 'document_incompleteness_notice'
            else:
                role = 'unclassified'
                reason = 'document_incompleteness_notice_unverified'
                unclassified_by_block_type[fragment.block_type or "unknown"] += 1
        else:
            reason = ('blank_signature_sheet' if fragment.id in signature_ids else
                      'toc' if fragment.id in toc_ids else
                      'verified_cover_caption' if fragment.id in cover_caption_ids else
                      'table_header' if fragment.block_type == 'table_row' and is_table_header(fragment.text)
                      else _skip_reason(fragment, side=side))
            role = "excluded" if reason else "unclassified"
            if role == "unclassified" and not (fragment.text or "").strip() and fragment.extraction_method == "ocr":
                reason = "ocr_page_without_recognized_text"
            if role == "unclassified":
                unclassified_by_block_type[fragment.block_type or "unknown"] += 1
            else:
                excluded_by_reason[reason] += 1
        hint = (OCR_OPERATOR_REVIEW if reason == OCR_OPERATOR_REVIEW
                else _review_hint(fragment) if role == "unclassified" else None)
        if hint is not None:
            review_hints[hint] += 1
        by_role[role] += 1
        records.append({
            "fragment_id": fragment.id,
            "page": fragment.page,
            "position": fragment.position,
            "block_type": fragment.block_type,
            "container_id": getattr(fragment, "container_id", None),
            "section_hash": sha256(
                (fragment.section_path or "").encode("utf-8")
            ).hexdigest(),
            "text_sha256": sha256(
                (fragment.text or "").encode("utf-8")
            ).hexdigest(),
            "role": role,
            "reason": reason,
            "review_hint": hint,
        })
    missing = (source_ids | context_ids) - seen
    if missing:
        raise ValueError(
            f"Atom provenance refers to {len(missing)} absent parser fragments"
        )
    if sum(by_role.values()) != len(fragments):
        raise AssertionError("Source coverage must account for all parser fragments")
    return {
        "schema": f"{side}-source-coverage-v1",
        "total_fragments": len(fragments),
        "atoms": len(atoms),
        "by_role": dict(by_role),
        "unclassified_by_block_type": dict(unclassified_by_block_type),
        "excluded_by_reason": dict(excluded_by_reason),
        "review_hint_counts": dict(review_hints),
        "unclassified_fragment_ids": [
            item["fragment_id"] for item in records
            if item["role"] == "unclassified"
        ],
        "unclassified_count": by_role["unclassified"],
        "complete": by_role["unclassified"] == 0 and not incompleteness_ids,
        "fragment_coverage_complete": by_role["unclassified"] == 0,
        "document_completeness": 'declared_incomplete' if incompleteness_ids else 'not_declared',
        "incompleteness_fragment_ids": sorted(incompleteness_ids),
        "records": records,
    }


def tu_clause_sources(document, fragments, clauses, structural_atoms):
    """Audit the clauses actually sent to matching, not an independent extraction.

    A legacy clause can be shorter than its source fragment. Only its exact
    intersection counts as covered; headings/table labels can supply context.
    """
    by_id = {fragment.id: fragment for fragment in fragments}
    structural_by_id = {}
    for atom in structural_atoms:
        for source in atom.sources:
            structural_by_id.setdefault(source.fragment_id, []).append(atom)
    exact = {(atom.clause_number, atom.text): atom for atom in structural_atoms}
    result = {}
    ledger_atoms = []
    for index, clause in enumerate(clauses):
        key = (clause.clause_number, clause.text)
        if key in exact:
            atom = exact[key]
        else:
            pieces = []
            offset = 0
            for fid in clause.fragment_ids:
                fragment = by_id.get(fid)
                if fragment is None:
                    continue
                text = fragment.text.strip()
                start = fragment.text.find(text)
                pieces.append((fragment, text, start, offset))
                offset += len(text) + 1
            joined = "\n".join(piece[1] for piece in pieces)
            start = joined.find(clause.text)
            spans = []
            if start >= 0:
                end = start + len(clause.text)
                for fragment, text, original, offset in pieces:
                    left, right = max(start, offset), min(end, offset + len(text))
                    if left < right:
                        lo, hi = original + left - offset, original + right - offset
                        spans.append(AtomSource(fragment.id, fragment.page, lo, hi, fragment.text[lo:hi]))
            context = {}
            warnings = list(clause.warnings)
            for span in spans:
                for parent in structural_by_id.get(span.fragment_id, []):
                    warnings.extend(parent.warnings)
                    for source in parent.context_sources:
                        context[(source.fragment_id, source.start_offset, source.end_offset)] = source
                    # A conservative group can contain earlier parent conditions
                    # omitted by the legacy numbered TU split. Preserve them.
                    for source in parent.sources:
                        if source.fragment_id in clause.fragment_ids:
                            break
                        context[(source.fragment_id, source.start_offset, source.end_offset)] = source
                        if not is_identity_preamble((source,)):
                            warnings.append("context_scope_requires_review")
            if not spans:
                warnings.append("tu_source_mapping_unverified")
            atom = DocumentAtom(
                f"tu-source-{index}", document.id, clause.clause_number, clause.text,
                clause.section_path, tuple(spans), tuple(context.values()),
                tuple(dict.fromkeys(warnings)),
            )
        if any(ocr_operator_requires_review(by_id[source.fragment_id])
               for source in (*atom.sources, *atom.context_sources)):
            atom = replace(atom, warnings=tuple(dict.fromkeys((*atom.warnings, OCR_OPERATOR_REVIEW))))
        result[key] = atom
        # A substantive omitted TU paragraph is not a classified requirement
        # merely because it was supplied as context to another requirement.
        ledger_atoms.append(replace(atom, context_sources=tuple(
            source for source in atom.context_sources
            if by_id[source.fragment_id].block_type == "heading"
            or is_table_metadata(source.text)
        )))
    return result, source_coverage_ledger(fragments, ledger_atoms, side="tu")


def source_coverage_summary(ledger: dict) -> dict:
    """Compact report-safe summary, not a list of private fragment contents."""
    return {
        **{key: ledger[key] for key in (
            "schema", "total_fragments", "atoms", "by_role",
            "unclassified_by_block_type", "excluded_by_reason",
            "review_hint_counts", "unclassified_fragment_ids",
            "unclassified_count", "complete",
        )},
        **{key: ledger[key] for key in ('fragment_coverage_complete', 'document_completeness',
                                        'incompleteness_fragment_ids') if key in ledger},
    }


def _source_dependencies(item, side, atoms_by_id):
    """Use the evidence selected by checked obligations, not the UI example.

    Keep governing context and all TU sources (which define the obligation).
    Older/incomplete results without a checked selection use the conservative
    legacy dependency set instead of inferring that their sources are safe.
    """
    def source_ids(sources):
        return {source["fragment_id"] for source in sources if source.get("fragment_id")}

    def ids(obj):
        if obj is None:
            return set()
        return source_ids((*obj.sources, *obj.context_sources)) | (
            {obj.fragment_id} if obj.fragment_id else set())

    details = item.validation_details or {}
    coverage = details.get("obligation_coverage", [])
    selected_ids = {key for row in coverage for key in row.get("evidence_ids", [])}
    matches = details.get("matches", [])
    selected = [link for link in matches if link.get("link_id") in selected_ids]
    complete_selection = bool(coverage and all(
        row.get("status") == "fulfilled" and row.get("checked") and row.get("evidence_ids")
        for row in coverage) and selected_ids == {link.get("link_id") for link in selected}
        and all(link.get("relation") in ("supports", "partial") for link in selected))

    if side == "tu":
        result = ids(item.requirement)
        if item.tu_fragment_id:
            result.add(item.tu_fragment_id)
    elif complete_selection:
        result = set()
    else:
        result = ids(item.matched_clause)
        if item.znp_fragment_id:
            result.add(item.znp_fragment_id)

    for link in selected if complete_selection else matches:
        fid = link.get("tu_fragment_id" if side == "tu" else "fragment_id")
        if fid:
            result.add(fid)
        ranges = [entry for entry in link.get("evidence_ranges", [])
                  if entry.get("side") == side and entry.get("role") == "evidence"
                  and entry.get("fragment_id")]
        result.update(source_ids(ranges))
        if side == "znp":
            atom = atoms_by_id.get(link.get("atom_id")) or {}
            result.update(source_ids((*atom.get("context_sources", []),
                                      *link.get("context_sources", []))))
            # Exact ranges were resolved and verified by the link gate. Other
            # source spans of that atom are not necessarily selected evidence.
            # Without ranges keep the whole selected atom conservatively.
            if not complete_selection or not fid or not any(
                    entry["fragment_id"] == fid for entry in ranges):
                result.update(source_ids(atom.get("sources", [])))
    if side == "znp" and not complete_selection:
        for part in details.get("items", []):
            result.update(source_ids(part.get("evidence", [])))
    return result


def _nearby_source(fragment, dependencies, fragments_by_id, *, same_container=False):
    for dependency in dependencies:
        source = fragments_by_id.get(dependency)
        if source is None or source.page != fragment.page or abs(source.position - fragment.position) > 2:
            continue
        if source.section_path and fragment.section_path and source.section_path != fragment.section_path:
            continue
        if source.container_id and fragment.container_id and source.container_id != fragment.container_id:
            continue
        if same_container and not (source.container_id and source.container_id == fragment.container_id):
            continue
        return True
    return False


def apply_source_coverage_guard(response, ledger: dict | None, *, side: str = "znp",
                                reviewed_fragment_ids=(), fragments_by_id=None) -> None:
    """Document completeness is diagnostic. Only local source defects block
    an otherwise validated verdict. No verdict is promoted by this guard."""
    from app.requirements.schemas import RequirementStatus, requirement_stats
    from app.requirements.source_recovery import HARD_REASONS
    from app.requirements.coverage import _object_ids, scope_overlap

    if response.trace_info is None:
        response.trace_info = {}
    unknown = ledger is None
    key = "source_coverage" if side == "znp" else "tu_source_coverage"
    label = "ЗнП" if side == "znp" else "ТУ"
    summary = response.trace_info[key] = (
        {"schema": f"{side}-source-coverage-v1", "status": "unknown", "complete": False,
         "unclassified_count": None, "reason": "Source coverage was not calculated"}
        if unknown else source_coverage_summary(ledger)
    )
    if not unknown and ledger["complete"] is True:
        return
    response.trace_info["degraded"] = True
    unresolved = set() if unknown else set(ledger["unclassified_fragment_ids"])
    records = {} if unknown else {row["fragment_id"]: row for row in ledger.get("records", ())}
    hard = {fid for fid, row in records.items()
            if row["role"] == "unclassified" and row.get("reason") in HARD_REASONS}
    reviewed = unresolved.intersection(reviewed_fragment_ids) - hard
    remaining = unresolved - reviewed
    if not unknown:
        summary.update(model_reviewed_count=len(reviewed),
                       remaining_unreviewed_count=len(remaining),
                       remaining_unreviewed_fragment_ids=sorted(remaining))
    summary["verdict_policy"] = "local_evidence_only"
    atoms_by_id = {row["atom_id"]: row for row in
                   response.trace_info.get("znp_atom_results", [])}
    all_reviewed = bool(unresolved and not remaining and
                        ledger.get("document_completeness") != "declared_incomplete")
    fragments_by_id = fragments_by_id or {}
    downgraded = 0
    for item in response.checked_requirements:
        if item.status != RequirementStatus.fulfilled or item.is_confirmed_by_human:
            continue
        dependencies = _source_dependencies(item, side, atoms_by_id)
        affected = remaining & dependencies
        candidates = set()
        requirement_text = item.requirement.text
        object_ids = _object_ids(requirement_text)
        # Lexical similarity is a review lead, not proof of dependency. A
        # detached value or an explicit shared equipment ID can still signal a
        # local source defect or competing evidence; keep those cases blocking.
        for fid in remaining - affected:
            fragment = fragments_by_id.get(fid)
            if fragment is None:
                continue
            fragment_text = fragment.text or ""
            if re.fullmatch(r"[+−-]?\d+(?:[.,]\d+)?", fragment_text.strip()):
                if _nearby_source(fragment, dependencies, fragments_by_id):
                    affected.add(fid)
            elif object_ids & _object_ids(fragment_text):
                affected.add(fid)
            elif scope_overlap(requirement_text, fragment_text):
                if _nearby_source(fragment, dependencies, fragments_by_id, same_container=True):
                    affected.add(fid)
                else:
                    candidates.add(fid)
        if candidates:
            details = dict(item.validation_details or {})
            details[f"{key}_candidate_fragment_ids"] = sorted(candidates)
            item.validation_details = details
        provenance_missing = not dependencies or not dependencies <= records.keys()
        if not unknown and not affected and (not provenance_missing or (all_reviewed and not dependencies)):
            continue
        item.status = RequirementStatus.needs_review
        item.automatic_status = RequirementStatus.needs_review
        item.confidence_score = 0.0
        suffix = (f"Не подтверждены связанные исходные фрагменты {label}."
                  if affected else f"Не удалось подтвердить происхождение доказательств {label}.")
        item.reasoning = ((item.reasoning or "").rstrip() + " " + suffix).strip()
        details = dict(item.validation_details or {})
        details["source_coverage_incomplete" if side == "znp" else "tu_source_coverage_incomplete"] = True
        details[f"{key}_affected_fragment_ids"] = sorted(affected)
        details[f"{key}_block_reason"] = "dependent_source_gap" if affected else "unverified_provenance"
        item.validation_details = details
        downgraded += 1
    summary["downgraded_fulfilled"] = downgraded
    response.stats = requirement_stats(item.status for item in response.checked_requirements)
