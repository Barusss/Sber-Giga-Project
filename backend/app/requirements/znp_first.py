"""Conservative ZnP -> TU comparison pipeline.

Every ZnP atom is visited. Retrieval ranks TU candidates, while only
source-validated evidence can support an automatic positive verdict.
The legacy agent is retained for old API requests and regression comparison.
"""
from __future__ import annotations

import json
import re
import time
from math import isfinite
from hashlib import sha256
from collections import Counter, defaultdict
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextvars import copy_context
from threading import Lock
from typing import Any, Callable
from uuid import uuid4

from app.ai import diagnostics
from app.ai.deepseek import DeepSeekClient, DeepSeekError, DeepSeekResponseError
from app.ai.embeddings import EmbeddingService
from app.core.config import settings
from app.requirements.matching_tools import complete_matching
from app.requirements.evidence_ranges import (
    resolve_pair, public_range, add_review_catalog, resolve_review_proposals,
    REVIEW_RANGE_PROMPT,
)
from app.requirements.retrieval import RequirementRetriever
from app.requirements.grouped_matching import (
    prepare_group_request, AtomReply, fit_reason, merge_related_groups, section_groups, split_reply, technical_content,
    validate_part_checks, build_payload, resolve_source_quotes,
)
from app.requirements.stage_batching import PointContext, StageJob, run_stage_jobs
from app.requirements.extraction import is_table_metadata, prescription_heading
from app.requirements.tools import (
    _EQUIPMENT_DESIGNATION_RE, equipment_type_field, equipment_type_comparison, excitation_mode_opposition,
)
from app.requirements.llm_tracking import LLMCallLimitExceeded
from app.requirements.coverage import (
    retain_confirmed_coverage, retain_unchanged_coverage,
    build_obligations, assess_coverage, assess_grouped_coverage, all_obligations_covered, blocking_coverage_warnings,
    COVERAGE_PROMPT, CONFLICT_PROMPT, coverage_payload, validate_coverage_response,
    conflict_candidates, assess_conflicts, conflict_payload, conflict_batches, route_reference_catalog_audit, COMPACT_CONFLICT_PROMPT, scope_overlap, semantic_scope_conflict,
    parameter_scope_disjoint, operating_mode_conflict, scope_context_available,
    explicit_object_ids_disjoint, coverage_scope_allows, matching_shadow, _quote_in_text, retry_invalid_coverage,
    protective_target_mismatch, technical_subject_disjoint, missing_conjunctive_facets,
)
from app.requirements.schemas import (
    requirement_stats,
    CheckRequirementsResponse, RequirementCheckItem, RequirementStatus,
    TURequirement, ZNPClause,
)
from app.requirements.tools import (
    tool_check_list_coverage, tool_search_znp_clauses, tool_validate_quotes,
    tool_verify_engineering_params,
)

# Deliberately narrow: a legal entity/branch name is identification, not
# evidence of an address, a parameter or an obligation. This is a safety
# guard for nominal headings, not a general semantic entailment checker.
_ENTITY_NAME_ONLY_RE = re.compile(
    r'(?:(?i:филиал)\s+)?(?i:ПАО|ОАО|ЗАО|АО|ООО)\s*'
    r'(?:«[^»\n]+»|"[^"\n]+")'
    r'(?:\s*[—–-]\s*[А-ЯЁA-Z][а-яёa-z-]+'
    r'(?:\s+[А-ЯЁA-Z][А-ЯЁA-Z0-9-]+)?)?'
)


def _identity_names_only(text: str) -> bool:
    remaining = " ".join(text.split()).strip(" .;,")
    if not remaining:
        return False
    # Explicit standalone branch labels are identification only, including
    # labels without a repeated legal-entity name.
    from app.requirements.atomization import is_identity_preamble
    from types import SimpleNamespace
    if is_identity_preamble((SimpleNamespace(text=text),)):
        return True
    while remaining:
        match = _ENTITY_NAME_ONLY_RE.match(remaining)
        if match is None:
            return False
        remaining = remaining[match.end():].lstrip(" .;,")
    return True

MATCH_PROMPT = """Ты проверяешь одно положение ЗнП на соответствие требованиям ТУ.
Перед тобой положение ЗнП и предварительно найденные кандидаты ТУ.
Поиск уже выполнен Python; не делай вывод об отсутствии требования из одного списка кандидатов.
Найди все относящиеся к этому положению требования ТУ среди ПЕРЕДАННЫХ кандидатов.
Для каждого относящегося верни точные цитаты ИЗ ОБОИХ исходных текстов.
Важно: текст атома ЗнП может быть составлен из отдельных цитат и контекста,
соединённых переносом строки. Нельзя цитировать такую склейку целиком.
Поле znp_quote должно быть ОДНИМ непрерывным дословным фрагментом,
который присутствует одновременно в znp_atom.text и в одном из
znp_atom.source_fragments[].text. Аналогично tu_quote должен находиться
в одном исходном фрагменте ТУ. Не придумывай объединённые цитаты.
Не придумывай цитаты и идентификаторы. Не смешивай разные объекты, условные
разрешения, исключения, альтернативы, единицы измерения и направления неравенств.
Если данных недостаточно, используй partial; неверные числа или условия — conflicts.
Если нужен следующий пакет кандидатов, установи search_more=true.
Формат ответа — строго JSON:
{
  "links": [{
    "requirement_id": "id из списка кандидатов",
    "relation": "supports|conflicts|partial",
    "tu_quote": "точная подстрока ТУ",
    "znp_quote": "точная подстрока ЗнП, не более 600 символов",
    "confidence": 0.0,
    "reasoning": "краткое объяснение"
  }],
  "search_more": false
}
Если ни один кандидат не подходит: links=[].
Не объявляй соответствие при отсутствии проверяемых цитат.
"""


TARGETED_PROMPT = """Ты проверяешь одно требование ТУ по нескольким кандидатам ЗнП.
Кандидаты найдены Python и не являются доказательствами без смысловой проверки.
Для каждой переданной пары (obligation_id, atom_id) верни не более одной доказуемой связи: atom_id, obligation_id,
relation (supports|partial|conflicts), короткие, но достаточные непрерывные
цитаты из исходных фрагментов ТУ и ЗнП (включая существенные параметры)
и reasoning не длиннее 120 символов. Не пересказывай документы.
Используй только obligation_ids, разрешённые для этого atom_id. Цитируй именно условие obligations[].text.
Не придумывай идентификаторы и цитаты, не смешивай объекты,
исключения, альтернативы и параметры.
Для каждой пары без доказуемой связи верни atom_id и obligation_id в no_links.
Строгий компактный JSON:
{"links":[{"atom_id":"...","obligation_id":"...","relation":"supports","tu_quote":"...",
"znp_quote":"...","confidence":0.0,"reasoning":"..."}], "no_links":[]}
"""


def _proposal_id(requirement_id, atom_id, proposal, distinct):
    base = f"{requirement_id}:{atom_id}"
    if not distinct:
        return base
    def normalized(value):
        return " ".join(value.split()).casefold() if isinstance(value, str) else value
    signature = json.dumps([proposal.get("relation"), normalized(proposal.get("tu_quote")),
                            normalized(proposal.get("znp_quote")),
                            *([entry.id for entry in proposal["_resolved_ranges"]]
                              if isinstance(proposal.get("_resolved_ranges"), tuple) else [])],
                           ensure_ascii=False, sort_keys=True)
    return base + ":" + sha256(signature.encode("utf-8")).hexdigest()[:24]


def reconcile_conflict_links(matches, confirmed):
    """Publish a confirmed opposition once; retain independent evidence."""
    from app.requirements.tools import _normalize_quote_text, _strip_clause_number

    def same_pair(left, right):
        if left.get("atom_id") != right.get("atom_id"):
            return False
        if (left.get("obligation_id") and right.get("obligation_id")
                and left["obligation_id"] != right["obligation_id"]):
            return False
        for fragment, quote in (("tu_fragment_id", "tu_quote"), ("fragment_id", "quote")):
            if not left.get(fragment) or left[fragment] != right.get(fragment):
                return False
            a, b = (_normalize_quote_text(_strip_clause_number(row.get(quote) or ""))
                    for row in (left, right))
            if not a or a != b:
                return False
        # Identical text can occur twice in one fragment. Where exact ranges
        # exist, require the same occurrence on both document sides.
        a, b = ({r["side"]: r for r in row.get("evidence_ranges", [])}
                for row in (left, right))
        if a or b:
            if set(a) != {"tu", "znp"} or set(b) != {"tu", "znp"}:
                return False
            for side in a:
                x, y = a[side], b[side]
                if (x["fragment_id"] != y["fragment_id"]
                        or max(x["start_offset"], y["start_offset"])
                        >= min(x["end_offset"], y["end_offset"])):
                    return False
        return True

    audited = []
    for entry in confirmed:
        if not any(same_pair(entry, other) for other in audited):
            audited.append(entry)
    return [entry for entry in matches
            if not ((entry["relation"] == "conflicts"
                     or (entry["relation"] == "partial" and entry.get("proposed_relation") == "conflicts"))
                    and any(same_pair(entry, other) for other in audited))] + audited


def select_display_evidence(matches, approved_ids):
    """Show an actual coverage-selected citation whenever one exists."""
    candidates = [m for m in matches if m.get("link_id") in approved_ids
                  and m["relation"] in {"supports", "partial"}]
    if not candidates:
        candidates = matches
    return next((m for m in candidates if m["relation"] == "supports"),
                next((m for m in candidates if m["relation"] == "partial"),
                     candidates[0] if candidates else None))


class ZnPFirstAgent:
    """End-to-end comparison using conservative ZnP statements as search queries."""

    def __init__(
        self,
        ai_client: DeepSeekClient | None = None,
        embedder: EmbeddingService | None = None,
        *,
        batch_size: int = 6,
        max_batches: int = 5,
        targeted_enabled: bool = True,
        parallelism: int = 1,
        grouped_matching: bool = False,
        batch_stages: bool | None = None,
        promote_points: bool = False,
        compact_format: bool = False,
        review_conditions: bool = False,
        conflict_first: bool = False,
        use_matching_tools: bool = False,
        evidence_version: int = 1,
        use_targeted_tools: bool = False,
    ) -> None:
        if batch_size < 1 or max_batches < 1:
            raise ValueError("Search limits must be positive")
        self.ai = ai_client or DeepSeekClient()
        self.embedder = embedder or EmbeddingService()
        self.batch_size = batch_size
        self.max_batches = max_batches
        self.targeted_enabled = targeted_enabled
        if not 1 <= parallelism <= 100:
            raise ValueError("parallelism must be between 1 and 100")
        self.parallelism = parallelism
        self.grouped_matching = grouped_matching
        self.batch_stages = batch_stages
        self.promote_points = promote_points
        self.compact_format = compact_format
        self.review_conditions = review_conditions
        self.conflict_first = conflict_first
        self.use_matching_tools = use_matching_tools
        self.use_targeted_tools = use_targeted_tools
        self.evidence_version = evidence_version
        self._tu_document_id = None
        self._fragments_by_id = None
        self._znp_document_id = None
        self._conflict_signals = set()
        self._conflict_signal_lock = Lock()

    def _remember_conflict_signal(self, requirement_id, atom_id, proposal):
        if proposal.get("relation") == "conflicts":
            # Keep only the allowed pair; never use the rejected quotation as
            # proof. The independent audit will receive the actual sources.
            with self._conflict_signal_lock:
                self._conflict_signals.add((requirement_id, atom_id))

    def bind_source_document(self, document_id: str, fragments_by_id: dict, *,
                             tu_document_id: str | None = None) -> None:
        """Supply the original fragments used to validate layout-spanning quotes."""
        self._znp_document_id = document_id
        self._tu_document_id = tu_document_id
        self._fragments_by_id = fragments_by_id

    def _range_documents(self):
        if self.evidence_version != 2 or not self._tu_document_id or not self._znp_document_id:
            return None
        return {"tu": self._tu_document_id, "znp": self._znp_document_id}

    def _judge(self, atom: ZNPClause, candidates: list[dict[str, Any]], context: list[dict[str, Any]], phase: str = "primary") -> dict[str, Any]:
        payload = {
            "phase": phase,
            "znp_atom": {
                "id": atom.id,
                "clause_number": atom.clause_number,
                "text": atom.text,
                "source_fragments": [
                    {"fragment_id": source.get("fragment_id"),
                     "text": str(source.get("text", ""))[:2400]}
                    for source in (atom.sources or [])[:3]
                    if isinstance(source, dict)
                ],
                "section_path": getattr(atom, "section_path", None),
                "context_sources": getattr(atom, "context_sources", []),
                "warnings": getattr(atom, "warnings", []),
            },
            "related_tu_context": context,
            "tu_candidates": [{
                "requirement_id": item["requirement_id"],
                "clause_number": item["clause_number"],
                "text": item["text"],
                "source_fragments": [
                    {"fragment_id": source.get("fragment_id"),
                     "text": str(source.get("text", "")) if self.batch_stages else str(source.get("text", ""))[:1600]}
                    for source in (item.get("sources") or [])[:3]
                    if isinstance(source, dict)
                ],
                "similarity_score": item["similarity_score"],
                "context_sources": item.get("context_sources", []),
            } for item in candidates],
        }
        return self.ai.complete_json(
            system_prompt=MATCH_PROMPT,
            user_prompt=json.dumps(payload, ensure_ascii=False),
        )

    def _group_fit_reason(self, rows):
        return fit_reason(rows, self._fragments_by_id,
                          promote_points=self.promote_points, compact_format=self.compact_format,
                          review_conditions=self.review_conditions, conflict_first=self.conflict_first,
                          config=getattr(self.ai, "config", settings),
                          range_documents=self._range_documents())

    def _judge_group(self, rows):
        try:
            prompt, encoded, ids = prepare_group_request(
                rows, self._fragments_by_id, promote_points=self.promote_points,
                compact_format=self.compact_format, review_conditions=self.review_conditions,
                conflict_first=self.conflict_first,
                range_documents=self._range_documents(),
            )
            if self.use_matching_tools and self.compact_format:
                reply = complete_matching(self.ai, prompt, encoded, selective=True)
            else:
                reply = self.ai.complete_json(system_prompt=prompt, user_prompt=encoded)
            if ids is not None:
                reply = ids.decode(reply)
            catalog = {}
            packet = build_payload(rows, self._fragments_by_id, promote_points=self.promote_points,
                                   range_documents=self._range_documents(), range_catalog=catalog)
            reply = resolve_source_quotes(reply, packet, range_catalog=catalog if self._range_documents() else None)
        except DeepSeekResponseError as exc:
            if "truncated" not in str(exc).casefold():
                raise
            if len(rows) == 1:
                return {}  # A single truncated atom stays incomplete.
            middle = len(rows) // 2
            return {**self._judge_group(rows[:middle]), **self._judge_group(rows[middle:])}
        # Preserve allowed opposition signals even if the grouped response
        # row is malformed or replaced by a later singleton retry.
        allowed_pairs = {atom.id: {item["requirement_id"] for item in [*candidates, *context]}
                         for atom, candidates, context in rows}
        raw_rows = reply.get("links") if isinstance(reply, dict) else None
        for row in raw_rows if isinstance(raw_rows, list) else []:
            if not isinstance(row, dict) or not isinstance(row.get("atom_id"), str):
                continue
            aid = row["atom_id"]
            proposals = row.get("links")
            for proposal in proposals if isinstance(proposals, list) else []:
                if not isinstance(proposal, dict):
                    continue
                rid = proposal.get("requirement_id")
                if isinstance(rid, str) and rid in allowed_pairs.get(aid, set()):
                    self._remember_conflict_signal(rid, aid, proposal)
        result = split_reply(reply, [atom.id for atom, _, _ in rows])
        for atom, candidates, context in rows:
            decision = result.get(atom.id)
            if (decision is not None and decision["role"] in {"metadata", "context"}
                    and technical_content(atom.text)):
                # Do not silently skip an obligation. Existing missing-row
                # handling retries this atom alone once; repeated failure
                # remains unreviewed and available to targeted/audit search.
                diagnostics.record("matching.role_rejected", atom_id=atom.id,
                                   proposed_role=decision["role"],
                                   reason="technical_content")
                del result[atom.id]
                continue
            if len(rows) <= 1 or not decision or not decision["links"]:
                continue
            # A row whose every proposed link references a foreign ID or a
            # non-existent quote is a failed attempt, not a negative finding.
            # Do not discard any usable proposal or retry unrelated atoms.
            allowed = {item["requirement_id"]: item for item in [*candidates, *context]}
            def has_usable_quote(proposal):
                if not isinstance(proposal, dict):
                    return False
                candidate = allowed.get(str(proposal.get("requirement_id") or ""))
                tu_quote, znp_quote = proposal.get("tu_quote"), proposal.get("znp_quote")
                if (candidate is None or proposal.get("relation") not in {"supports", "partial", "conflicts"}
                        or not isinstance(tu_quote, str) or not isinstance(znp_quote, str)):
                    return False
                # Preliminary containment only. The normal source-provenance
                # and engineering validators still run in the coordinator.
                return tool_validate_quotes(candidate["text"], tu_quote, atom.text, znp_quote)["is_valid"]
            if not any(has_usable_quote(proposal) for proposal in decision["links"]):
                diagnostics.record("matching.row_rejected", atom_id=atom.id,
                                   reason="all_proposals_invalid",
                                   proposed_links=len(decision["links"]))
                del result[atom.id]
        return result

    def _targeted_payload(
        self, requirement: TURequirement, candidates: list[dict[str, Any]],
        znp_by_id: dict[str, ZNPClause],
    ) -> dict[str, Any]:
        payload = {
            "phase": "targeted",
            "tu_requirement": {
                "id": requirement.id,
                "clause_number": requirement.clause_number,
                "text": requirement.text,
                "context_sources": requirement.context_sources,
                "source_fragments": [
                    {"fragment_id": source.get("fragment_id"),
                     "text": str(source.get("text", ""))[:1600]}
                    for source in (requirement.sources if self.batch_stages else (requirement.sources or [])[:3])
                    if isinstance(source, dict)
                ],
            },
            "znp_candidates": [{
                "atom_id": item["clause_id"],
                "clause_number": znp_by_id[item["clause_id"]].clause_number,
                "text": znp_by_id[item["clause_id"]].text,
                "context_sources": znp_by_id[item["clause_id"]].context_sources,
                "source_fragments": [
                    {"fragment_id": source.get("fragment_id"),
                     "text": str(source.get("text", "")) if self.batch_stages else str(source.get("text", ""))[:1200]}
                    for source in (znp_by_id[item["clause_id"]].sources if self.batch_stages else (znp_by_id[item["clause_id"]].sources or [])[:3])
                    if isinstance(source, dict)
                ],
            } for item in candidates],
        }
        gap_ids = {oid for item in candidates for oid in item.get("obligation_ids", [])}
        if gap_ids:
            payload["obligations"] = [{"id": o.id, "text": o.text, "scope": o.scope}
                                      for o in build_obligations(requirement)
                                      if o.id in gap_ids]
            for item, candidate in zip(payload["znp_candidates"], candidates):
                item["obligation_ids"] = candidate.get("obligation_ids", [])
        if self._range_documents():
            add_review_catalog(payload, requirement,
                               [znp_by_id[row["clause_id"]] for row in candidates],
                               self._fragments_by_id, self._range_documents(),
                               candidate_field="znp_candidates", requirement_field="tu_requirement",
                               obligation_ranges=True)
        return payload

    def _targeted_prompt(self):
        return TARGETED_PROMPT + (REVIEW_RANGE_PROMPT + "\nВ Targeted выбирай tu_range_id только из range_ids соответствующего obligation_id; родительский пункт — контекст." if self._range_documents() else "")

    def _resolve_targeted_ranges(self, requirement, candidates, znp_by_id, reply):
        if not self._range_documents():
            return reply
        payload = self._targeted_payload(requirement, candidates, znp_by_id)
        owners = [znp_by_id[row["clause_id"]] for row in candidates]
        catalog = add_review_catalog(payload, requirement, owners,
                                     self._fragments_by_id, self._range_documents(),
                                     candidate_field="znp_candidates", requirement_field="tu_requirement",
                               obligation_ranges=True)
        return resolve_review_proposals(reply, "links", requirement, owners, catalog)

    def _judge_targeted(self, requirement, candidates, znp_by_id):
        if self.use_targeted_tools and all(row.get("obligation_ids") for row in candidates):
            from app.requirements.matching_tools import complete_targeted
            claims = {o.id: o.text for o in build_obligations(requirement)}
            reply, selected = complete_targeted(
                self.ai, self._targeted_prompt(),
                lambda rows: self._targeted_payload(requirement, rows, znp_by_id),
                candidates, znp_by_id, claims)
            return self._selected_targeted_reply(requirement, selected, znp_by_id, reply)
        reply = self.ai.complete_json(
            system_prompt=self._targeted_prompt(),
            user_prompt=json.dumps(self._targeted_payload(requirement, candidates, znp_by_id), ensure_ascii=False),
        )
        return self._resolve_targeted_ranges(requirement, candidates, znp_by_id, reply)

    def _selected_targeted_reply(self, requirement, selected, znp_by_id, reply):
        if isinstance(reply, dict):
            allowed = {(oid, row["clause_id"]) for row in selected for oid in row["obligation_ids"]}
            for field in ("links", "no_links"):
                if isinstance(reply.get(field), list):
                    reply[field] = [row for row in reply[field] if isinstance(row, dict)
                                    and isinstance(row.get("obligation_id"), str)
                                    and isinstance(row.get("atom_id"), str)
                                    and (row["obligation_id"], row["atom_id"]) in allowed]
            reply.setdefault("no_links", [])
        return self._resolve_targeted_ranges(requirement, selected, znp_by_id, reply)

    def _shared_targeted(self, prepared, points, atoms):
        """Share only the final round. Keep the dispatcher and ranges local to each job."""
        plans = {}
        for req, _, target in prepared:
            if target and target[0]:
                for index, batch in enumerate(self._targeted_batches(target[0])):
                    plans[f"{req.id}:targeted:{index}"] = (req, batch)
        from app.requirements.stage_batching import related_index_groups
        keys = list(plans)
        candidate_sets = [[r["clause_id"] for r in plans[k][1]] for k in keys]
        results = {}
        # Bound each selection wave, choosing it by actual overlap.
        ordered = [i for group in related_index_groups(candidate_sets, limit=6) for i in group]
        for offset in range(0, len(ordered), 6):
            wave = {keys[i]: plans[keys[i]] for i in ordered[offset:offset + 6]}
            if len(wave) > 1:
                results.update(self._targeted_wave(wave, points, atoms))
        return results

    def _targeted_wave(self, plans, points, atoms):
        from app.requirements.matching_tools import prepare_targeted, grouped_targeted_selections
        from app.requirements.stage_batching import related_targeted_jobs, stage_batches, batch_prompt
        from app.requirements.compact_payload import ID_PROMPT, POOL_PROMPT

        jobs, scopes, results = defaultdict(list), {}, {}
        selectors = {
            key: (lambda rows, req=req: self._targeted_payload(req, rows, atoms),
                  batch, atoms, {o.id: o.text for o in build_obligations(req)})
            for key, (req, batch) in plans.items()
        }
        try:
            selections = grouped_targeted_selections(self.ai, selectors)
        except (LLMCallLimitExceeded, DeepSeekResponseError):
            # Leave this wave to the existing bounded adaptive path.
            return {}
        for key, (req, batch) in plans.items():
            try:
                system, packet, selected = prepare_targeted(
                    self.ai, self._targeted_prompt(),
                    lambda rows: self._targeted_payload(req, rows, atoms), batch, atoms,
                    {o.id: o.text for o in build_obligations(req)},
                    selection_reply=selections.get(key))
            except (LLMCallLimitExceeded, DeepSeekResponseError) as exc:
                if isinstance(exc, DeepSeekResponseError) and "truncated" in str(exc).casefold():
                    continue  # retain adaptive splitting for oversized selections
                results[key] = (batch, None)
                continue
            scopes[key] = selected
            jobs[system].append(StageJob(key, req, packet,
                100 + 180 * sum(len(r["obligation_ids"]) for r in selected)))
        for system, pending in jobs.items():
            prompt = batch_prompt(system) + ID_PROMPT + POOL_PROMPT
            for related in related_targeted_jobs(pending):
                for group, fits in stage_batches("targeted", related, points, prompt,
                        compact_format=True, config=getattr(self.ai, "config", None)):
                    if fits and len(group) > 1:
                        replies = run_stage_jobs("targeted", group, points, system, self.ai,
                                                 self.parallelism, compact_format=True)
                    else:
                        # The unwrapped packet already passed the single-job budget.
                        job, = group
                        try:
                            replies = {job.id: self.ai.complete_json(
                                system_prompt=system, user_prompt=json.dumps(job.payload, ensure_ascii=False))}
                        except (LLMCallLimitExceeded, DeepSeekResponseError) as exc:
                            if "truncated" in str(exc).casefold():
                                continue  # let the adaptive path split this job only
                            replies = {}
                    for job in group:
                        selected = scopes[job.id]
                        results[job.id] = (selected, self._selected_targeted_reply(
                            job.requirement, selected, atoms, replies.get(job.id)))
        return results

    @staticmethod
    def _targeted_pair_results(batch, answer):
        allowed = {(oid, row["clause_id"]) for row in batch
                   for oid in row.get("obligation_ids", [])}
        if "no_links" not in answer:
            # Legacy single-condition replies have an exhaustive links array.
            # A compound request cannot infer a decision for omitted pairs.
            if len({oid for oid, _ in allowed}) <= 1:
                return allowed
        counts = Counter()
        for row in [*answer["links"], *(answer.get("no_links") or [])] if isinstance(answer.get("no_links", []), list) else []:
            if not isinstance(row, dict):
                continue
            oid, aid = row.get("obligation_id"), row.get("atom_id")
            if isinstance(oid, str) and isinstance(aid, str) and (oid, aid) in allowed:
                counts[(oid, aid)] += 1
        return {pair for pair, count in counts.items() if count == 1}

    def _targeted_batches(self, candidates):
        from app.core.config import settings
        config = getattr(self.ai, "config", settings)
        atom_limit = max(8, self.batch_size * 2)
        pair_limit = max(1, (config.grouped_output_target - 200) // 180)
        batches = []
        current = []
        pairs = 0
        for row in candidates:
            ids = row.get("obligation_ids") or []
            chunks = [ids[i:i + pair_limit] for i in range(0, len(ids), pair_limit)] or [[]]
            for chunk in chunks:
                n = max(1, len(chunk))
                if current and (len(current) >= atom_limit or pairs + n > pair_limit
                                or any(r["clause_id"] == row["clause_id"] for r in current)):
                    batches.append(current)
                    current, pairs = [], 0
                current.append({**row, "obligation_ids": chunk} if ids else row)
                pairs += n
        if current:
            batches.append(current)
        return batches

    def _judge_targeted_adaptive(
        self, requirement: TURequirement, candidates: list[dict[str, Any]],
        znp_by_id: dict[str, ZNPClause],
    ) -> dict[str, Any]:
        """Retry only truncated targeted responses with smaller candidate batches.

        A single candidate that still truncates remains unverified; other batches
        can finish normally. Request caps are respected by the tracked LLM.
        """
        pending = self._targeted_batches(candidates)
        diagnostics.record(
            "targeted.adaptive.begin",
            requirement_sha=diagnostics.sha(requirement.id),
            candidate_count=len(candidates),
            candidate_total_chars=sum(
                len(znp_by_id[row["clause_id"]].text) for row in candidates
            ),
        )
        answers: list[tuple[list[dict[str, Any]], dict[str, Any]]] = []
        checked_ids: set[str] = set()
        failed_ids: set[str] = set()
        requests = 0
        truncated = 0
        invalid_response = False
        limit_reached = False

        while pending:
            batch = pending.pop(0)
            diagnostics.record(
                "targeted.batch.begin",
                batch_size=len(batch), queue_length=len(pending),
                candidate_shas=[diagnostics.sha(row["clause_id"]) for row in batch],
                text_chars=sum(
                    len(znp_by_id[row["clause_id"]].text) for row in batch
                ),
            )
            try:
                reply = self._judge_targeted(requirement, batch, znp_by_id)
            except LLMCallLimitExceeded:
                diagnostics.record(
                    "targeted.batch.limit", batch_size=len(batch), requests=requests,
                )
                limit_reached = True
                failed_ids.update(row["clause_id"] for row in batch)
                for remainder in pending:
                    failed_ids.update(row["clause_id"] for row in remainder)
                break
            except DeepSeekResponseError as exc:
                if "truncated" not in str(exc).casefold():
                    if not self.use_targeted_tools:
                        raise
                    requests += 1
                    invalid_response = True
                    failed_ids.update(row["clause_id"] for row in batch)
                    continue
                requests += 1
                truncated += 1
                diagnostics.record(
                    "targeted.batch.truncated",
                    batch_size=len(batch), errors_so_far=truncated,
                )
                if len(batch) == 1:
                    failed_ids.add(batch[0]["clause_id"])
                else:
                    midpoint = len(batch) // 2
                    diagnostics.record(
                        "targeted.batch.split", before=len(batch),
                        left=midpoint, right=len(batch) - midpoint,
                    )
                    pending = [batch[:midpoint], batch[midpoint:]] + pending
                continue

            requests += 1
            diagnostics.record(
                "targeted.batch.reply", batch_size=len(batch),
                valid_format=isinstance(reply, dict)
                and isinstance(reply.get("links"), list),
                links=len(reply["links"]) if isinstance(reply, dict)
                and isinstance(reply.get("links"), list) else None,
            )
            if not isinstance(reply, dict) or not isinstance(reply.get("links"), list):
                invalid_response = True
                failed_ids.update(row["clause_id"] for row in batch)
                continue
            answers.append((batch, reply))
            if self.use_targeted_tools:
                checked_ids.update(aid for _, aid in self._targeted_pair_results(batch, reply))
            else:
                checked_ids.update(row["clause_id"] for row in batch)

        diagnostics.record(
            "targeted.adaptive.end",
            checked=len(checked_ids), unchecked=len(failed_ids),
            total_requests=requests, truncated=truncated,
            limit_reached=limit_reached,
        )
        return {
            "answers": answers,
            "checked_ids": checked_ids,
            "failed_ids": failed_ids,
            "requests": requests,
            "truncated": truncated,
            "invalid_response": invalid_response,
            "limit_reached": limit_reached,
        }

    @staticmethod
    def _validated_link(
        atom: ZNPClause, requirement: TURequirement,
        proposal: dict[str, Any], similarity: float,
        rejection_counts: Counter[str] | None = None,
        *, fragments_by_id=None, znp_document_id: str | None = None,
        review_only: list[dict[str, Any]] | None = None,
        distinct_evidence: bool = False,
    ) -> dict[str, Any] | None:
        relation = proposal.get("relation")
        if not isinstance(relation, str) or relation not in {"supports", "conflicts", "partial"}:
            if rejection_counts is not None:
                rejection_counts["invalid_relation"] += 1
            return None
        tu_quote = proposal.get("tu_quote")
        znp_quote = proposal.get("znp_quote")
        if not isinstance(tu_quote, str) or not isinstance(znp_quote, str):
            if rejection_counts is not None:
                rejection_counts["missing_quotes"] += 1
            return None
        quotes = tool_validate_quotes(
            requirement.text, tu_quote, atom.text, znp_quote,
            znp_sources=atom.sources if not any(w in atom.warnings for w in (
                "table_structure_unverified", "mixed_table_prose_scope_requires_review",
            )) else None,
            fragments_by_id=fragments_by_id, znp_document_id=znp_document_id,
        )
        ranges = resolve_pair(proposal, requirement, atom, fragments_by_id, znp_document_id)
        if "_resolved_ranges" in proposal and ranges is None:
            if rejection_counts is not None:
                rejection_counts["invalid_evidence_range"] += 1
            return None
        if not (quotes["tu_quote_valid"] and quotes["znp_quote_valid"]
                and (quotes["znp_quote_atomic"] or ranges is not None)):
            if rejection_counts is not None:
                if not quotes["tu_quote_valid"]:
                    rejection_counts["tu_quote_not_in_clause"] += 1
                elif not quotes["znp_quote_valid"]:
                    rejection_counts["znp_quote_not_in_atom"] += 1
                else:
                    rejection_counts["znp_quote_not_atomic"] += 1
            return None
        # An exact citation must resolve to one actual source fragment, not just
        # to a reassembled clause spanning several pages.
        def source_for(value, clause):
            sources = getattr(clause, "sources", ()) or ()
            for source in sources:
                raw = source.get("text", "") if isinstance(source, dict) else source.text
                if " ".join(value.split()).casefold() in " ".join(raw.split()).casefold():
                    return source
            if sources:
                return None
            raw = getattr(clause, "fragment_text", None)
            if not raw:
                raw = clause.text
            return {"text": raw, "fragment_id": getattr(clause, "fragment_id", None),
                    "page": getattr(clause, "page", None)} if (
                " ".join(value.split()).casefold() in " ".join(raw.split()).casefold()
            ) else None
        tu_source = ranges[0] if ranges else source_for(tu_quote, requirement)
        znp_source = ranges[1] if ranges else source_for(znp_quote, atom)
        if tu_source is None or znp_source is None:
            if rejection_counts is not None:
                rejection_counts[
                    "tu_quote_not_in_source" if tu_source is None
                    else "znp_quote_not_in_source"
                ] += 1
            return None
        def source_field(source, name):
            if isinstance(source, dict):
                return source.get(name)
            return getattr(source, name, None)

        # Structural context can identify equipment, but cannot prove an
        # independent obligation. This also protects the legacy quote path
        # when the original fragment is available.
        for source in (tu_source, znp_source):
            fragment = (fragments_by_id or {}).get(source_field(source, "fragment_id"))
            block_type = (fragment.get("block_type") if isinstance(fragment, dict)
                          else getattr(fragment, "block_type", None))
            if block_type in {"heading", "toc", "page_furniture"} and not (
                    block_type == "heading" and not isinstance(fragment, dict)
                    and prescription_heading(fragment)):
                if rejection_counts is not None:
                    rejection_counts["structural_context_not_evidence"] += 1
                return None

        link_id = _proposal_id(requirement.id, atom.id, proposal, distinct_evidence or ranges is not None)

        def keep_for_review(reason):
            # The quotes passed provenance checks. A semantic heuristic may
            # block automatic approval, but must not hide a real source pair.
            if review_only is not None:
                review_only.append({
                    "link_id": link_id,
                    "atom_id": atom.id, "clause_number": atom.clause_number,
                    "atom_text": atom.text, "tu_quote": tu_quote, "quote": znp_quote,
                    "fragment_id": source_field(znp_source, "fragment_id"),
                    "page": source_field(znp_source, "page"),
                    "tu_fragment_id": source_field(tu_source, "fragment_id"),
                    "tu_page": source_field(tu_source, "page"),
                    "relation": "partial", "proposed_relation": proposal["relation"],
                    "reasoning": str(proposal.get("reasoning") or ""),
                    "review_reason": reason, "review_only": True,
                })

        if is_table_metadata(requirement.text) or is_table_metadata(znp_quote):
            if rejection_counts is not None:
                rejection_counts["structural_metadata_not_obligation"] += 1
            keep_for_review("structural_metadata_not_obligation")
            return None
        # A reference to a table is not evidence of any particular function.
        # Do not enumerate the four abbreviations from the demo.
        generic_reference = re.fullmatch(
            r"[^.!?;\n]{0,350}\b(?:должн\w*\s+быть\s+)?(?:реализован\w*|предусмотрен\w*|"
            r"установлен\w*)\s+(?:(?:все|следующ\w*|перечисленн\w*)\s+)?"
            r"(?:функци\w*|мероприяти\w*|решени\w*)\s*,?\s*"
            r"(?:привед[её]нн\w*|указанн\w*|представленн\w*)\s+в\s+таблице\s+\d+(?:\.\d+)*\.?",
            znp_quote.strip(), re.I,
        )
        required_type = equipment_type_field(requirement.text)
        quoted_type = equipment_type_field(znp_quote)
        type_status = equipment_type_comparison(tu_quote, znp_quote)
        if ((generic_reference and not re.search(
                r"\b(?:в\s+таблиц\w*|согласно\s+таблиц\w*)\b", requirement.text, re.I))
                or (required_type and quoted_type is None
                    and not _EQUIPMENT_DESIGNATION_RE.search(znp_quote))):
            if rejection_counts is not None:
                rejection_counts['insufficient_obligation_evidence'] += 1
            keep_for_review("insufficient_obligation_evidence")
            return None
        if _identity_names_only(znp_quote):
            # Identification can prove identification itself, not an address,
            # engineering parameter or contract condition in the same clause.
            identification = re.sub(r"^\s*\d+(?:\.\d+)*[.)]?\s*", "", requirement.text)
            identification = re.sub(
                r"^(?:наименование\s+(?:организации|заказчика|заявителя)|"
                r"организация|заказчик|заявитель)\s*:\s*", "", identification, flags=re.I,
            )
            if not _identity_names_only(identification):
                if rejection_counts is not None:
                    rejection_counts["insufficient_obligation_evidence"] += 1
                keep_for_review("insufficient_obligation_evidence")
                return None
        # A table warning on another source block cannot invalidate a
        # separately mapped prose quotation. Require exact fragment offsets
        # and clean governing context before removing the inherited warning.
        fragment = (fragments_by_id or {}).get(source_field(znp_source, "fragment_id"))
        def field(obj, name):
            return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)
        raw = field(fragment, "text")
        source_text = source_field(znp_source, "text")
        start = source_field(znp_source, "start_offset")
        end = source_field(znp_source, "end_offset")
        def verified_context(context):
            item = (fragments_by_id or {}).get(context.get("fragment_id"))
            text = field(item, "text")
            begin, finish = context.get("start_offset"), context.get("end_offset")
            return (item is not None and field(item, "block_type") in {"paragraph", "heading"}
                    and not str(field(item, "container_id") or "").startswith("table")
                    and (not znp_document_id or field(item, "document_id") == znp_document_id)
                    and field(item, "page") is not None and field(item, "page") == context.get("page")
                    and isinstance(text, str) and type(begin) is int and type(finish) is int
                    and 0 <= begin < finish <= len(text) and text[begin:finish] == context.get("text")
                    and "|" not in text)
        clean_prose = (
            field(fragment, "block_type") == "paragraph"
            and not str(field(fragment, "container_id") or "").startswith("table_structure_unverified")
            and (not znp_document_id or field(fragment, "document_id") == znp_document_id)
            and field(fragment, "page") is not None
            and field(fragment, "page") == source_field(znp_source, "page")
            and isinstance(raw, str) and type(start) is int and type(end) is int
            and 0 <= start < end <= len(raw) and raw[start:end] == source_text
            and _quote_in_text(source_text or "", znp_quote)
            and (ranges is not None or raw.count(znp_quote) == 1)
            and "|" not in (source_text or "")
            # A context that has not been independently grounded cannot be
            # treated as proof that the quotation is independent of a table.
            and all(verified_context(context) for context in atom.context_sources)
        )
        localized_znp_warnings = [w for w in atom.warnings if not (
            clean_prose and w in {"table_structure_unverified", "mixed_table_prose_scope_requires_review"}
        )]
        raw_confidence = proposal.get("confidence")
        model_confidence_available = False
        try:
            number = float(raw_confidence)
            model_confidence_available = (
                raw_confidence is not None and isfinite(number)
            )
            confidence = max(0.0, min(1.0, number)) if model_confidence_available else 0.0
        except (ValueError, TypeError):
            confidence = 0.0
        params = tool_verify_engineering_params(requirement.text, atom.text)
        # Whole-clause diagnostics cannot certify a particular proposed
        # contradiction. The mismatch must be present in its own quote pair.
        quote_params = tool_verify_engineering_params(tu_quote, znp_quote)
        warnings = list(dict.fromkeys([*localized_znp_warnings,
                                      *requirement.warnings]))
        if params["comparison_status"] == "unknown" and not params["supports_safe"]:
            warnings.append("engineering_params_unknown")
        tu_scope = "\n".join([requirement.text, *(str(s.get("text", "")) for s in requirement.context_sources)])
        znp_scope = "\n".join([atom.text, *(str(s.get("text", "")) for s in atom.context_sources)])
        scope_consistent = scope_overlap(requirement.text, atom.text) and not semantic_scope_conflict(
            tu_scope, znp_scope,
        )
        # Lexical overlap ranks candidates. It is not proof that a semantic
        # paraphrase refers to a different object. Preserve the hard scope
        # conflicts and let independent Coverage decide the rest.
        # The quotation's explicit object IDs are stronger than a
        # whole-clause lexical comparison. Other scope signals are reviewed
        # by Coverage instead of discarding the source pair.
        coverage_scope_consistent = not explicit_object_ids_disjoint(tu_quote, znp_quote)
        semantic_signals = []
        if semantic_scope_conflict(tu_scope, znp_scope) or semantic_scope_conflict(tu_quote, znp_quote):
            semantic_signals.append("semantic_scope_uncertain")
        if technical_subject_disjoint(tu_quote, znp_quote):
            semantic_signals.append("different_technical_subject")
        if protective_target_mismatch(tu_quote, znp_quote):
            semantic_signals.append("technical_action_target_mismatch")
        missing_quote_facets = missing_conjunctive_facets(tu_quote, znp_quote)
        if missing_quote_facets:
            semantic_signals.append("compound_quote_incomplete")
        if not coverage_scope_consistent:
            warnings.append("different_object_scope")
        if relation == "supports":
            # A support link certifies its own pair of quotes, not every
            # other condition in the parent TU/atom. Coverage and the audit
            # still examine the whole obligation and governing context.
            scope_available = scope_context_available(requirement, atom)
            support_blockers = blocking_coverage_warnings({
                "warnings": warnings, "scope_context_available": scope_available,
            })
            # A relaxed whole-clause gate needs positive local proof, not
            # merely absence of parsed numbers (e.g. a generic promise to
            # obtain approvals does not identify the required approving party).
            from app.requirements.tools import _normalize_quote_text, _strip_clause_number
            exact_pair = (_normalize_quote_text(_strip_clause_number(tu_quote))
                          == _normalize_quote_text(_strip_clause_number(znp_quote)))
            local_proof = quote_params["comparison_status"] == "match" or exact_pair
            if (not quote_params["supports_safe"] or semantic_signals
                    or confidence < 0.7 or support_blockers
                    or (required_type and type_status != "match")
                    or ((warnings or not params["supports_safe"]) and not local_proof)
                    or not coverage_scope_consistent):
                relation = "partial"
        if relation == "conflicts":
            if quote_params["comparison_status"] != "mismatch":
                warnings.append("conflict_not_supported_by_quote_pair")
                # Keep the original proposal and its exact evidence for
                # manual review. A qualitative opposition cannot borrow a
                # numerical discrepancy elsewhere in the clauses.
                relation = "partial"
            elif (parameter_scope_disjoint(tu_scope, znp_scope)
                    or operating_mode_conflict(tu_scope, znp_scope)
                    or parameter_scope_disjoint(tu_quote, znp_quote)
                    or operating_mode_conflict(tu_quote, znp_quote)
                    or params["comparison_status"] != "mismatch"
                    or (required_type and (type_status == "unknown" or warnings
                                           or requirement.warnings))):
                relation = "partial"
        return {
            "link_id": link_id,
            "atom_id": atom.id,
            "clause_id": atom.id,
            "atom_text": atom.text,
            "context_sources": atom.context_sources,
            "clause_number": atom.clause_number,
            "fragment_id": source_field(znp_source, "fragment_id"),
            "page": source_field(znp_source, "page"),
            "tu_fragment_id": source_field(tu_source, "fragment_id"),
            "tu_page": source_field(tu_source, "page"),
            "tu_quote": tu_quote,
            "quote": znp_quote,
            "relation": relation,
            "proposed_relation": proposal["relation"],
            "confidence": round(confidence, 3),
            "model_confidence_available": model_confidence_available,
            "search_score": round(float(similarity), 3),
            "reasoning": str(proposal.get("reasoning") or ""),
            "param_check": params,
            "quote_comparison_status": quote_params["comparison_status"],
            "quote_mismatch_types": quote_params["mismatch_types"],
            **({"missing_quote_facets": missing_quote_facets} if missing_quote_facets else {}),
            "scope_consistent": scope_consistent,
            **({"semantic_signals": semantic_signals} if semantic_signals else {}),
            "coverage_scope_consistent": coverage_scope_consistent,
            "scope_context_available": scope_context_available(requirement, atom),
            "warnings": warnings,
            "tu_warnings": list(requirement.warnings),
            "znp_warnings": list(localized_znp_warnings),
            **({"evidence_ranges": [public_range(entry) for entry in ranges]}
               if ranges else {}),
        }

    def verify_all(
        self,
        tu_requirements: list[TURequirement],
        znp_clauses: list[ZNPClause],
        progress_callback: Callable[[str, int, int, str | None], None] | None = None,
        *,
        secondary_znp_clauses: list[ZNPClause] | None = None,
    ) -> CheckRequirementsResponse:
        # Unclassified raw sources stay searchable without one mandatory
        # primary matching call per bibliographic or administrative fragment.
        self._conflict_signals.clear()
        secondary = secondary_znp_clauses or []
        search_clauses = [*znp_clauses, *secondary]
        start = time.perf_counter()
        validation_ms = 0.0
        distinct_evidence = self.review_conditions or self.conflict_first or self.evidence_version == 2
        manual_evidence: dict[str, list[dict[str, Any]]] = defaultdict(list)
        manual_rankings: dict[str, dict[str, float]] = defaultdict(dict)

        def remember_candidate(requirement_id, atom_id, score):
            if self.grouped_matching:
                ranked = manual_rankings[requirement_id]
                ranked[atom_id] = max(ranked.get(atom_id, 0.0), float(score))
        def validate_link(*args, **kwargs):
            nonlocal validation_ms
            started = time.perf_counter()
            try:
                if self.grouped_matching:
                    kwargs["review_only"] = manual_evidence[args[1].id]
                if distinct_evidence:
                    kwargs["distinct_evidence"] = True
                return self._validated_link(*args, **kwargs)
            finally:
                validation_ms += (time.perf_counter()-started)*1000
        diagnostics.record(
            "matching.start", tu_count=len(tu_requirements),
            znp_atoms=len(znp_clauses), batch_size=self.batch_size,
            max_batches=self.max_batches, targeted_enabled=self.targeted_enabled,
        )
        traces: list[dict[str, Any]] = []
        links: dict[str, list[dict[str, Any]]] = defaultdict(list)
        seen: set[tuple[str, str]] = set()
        seen_evidence: set[str] = set()
        review_pending_requirements: set[str] = set()
        evaluated: Counter[str] = Counter()
        primary_evaluated: Counter[str] = Counter()
        rejected: Counter[str] = Counter()
        proposed_total = 0
        accepted_total = 0
        primary_links_total = 0
        targeted_links_total = 0
        stopped_due_to_invalid_evidence = False
        all_requirements = {item.id: item for item in tu_requirements}
        znp_by_id = {item.id: item for item in search_clauses}
        model_available = True
        model_error: str | None = None
        model_failure_kind: str | None = None
        limited_atoms: list[str] = []
        matching_limited = False
        if progress_callback:
            progress_callback("embedding", 0, len(znp_clauses), None)
        retriever = RequirementRetriever(
            tu_requirements, self.embedder, batch_size=self.batch_size,
            neighbor_window=2,
        )
        if progress_callback:
            progress_callback("verifying", 0, len(znp_clauses), None)

        points = PointContext(tu_requirements, self._fragments_by_id) if self.batch_stages else None
        group_stats = {"requests_planned": 0, "atoms_batched": 0,
                       "candidate_entries": 0, "unique_candidates": 0,
                       "atomic_retries": 0, "sections": 0,
                       "context_splits": 0, "output_splits": 0,
                       "oversized_atoms": 0}

        def grouped_inputs():
            # Ranking and context expansion remain per atom, in source order.
            # Only the model requests are grouped and run in parallel.
            def prepared_groups():
                for section in section_groups(znp_clauses, self._fragments_by_id):
                    group_stats["sections"] += 1
                    pending = []
                    rows = []
                    for atom in section:
                        page, ranking = retriever.prepare(atom)
                        candidates = page["candidates"]
                        context, _ = retriever.matching_context(candidates, points)
                        row = (atom, candidates, context)
                        reason = self._group_fit_reason([*rows, row])
                        if rows and reason:
                            group_stats["context_splits" if reason == "context_budget"
                                        else "output_splits"] += 1
                            yield pending, rows
                            pending, rows = [], []
                            reason = self._group_fit_reason([row])
                        if reason:
                            group_stats["oversized_atoms"] += 1
                            yield [(atom, page, ranking)], []
                        else:
                            pending.append((atom, page, ranking))
                            rows.append(row)
                    if pending:
                        yield pending, rows

            def submit(pool, entries, rows):
                future = None
                if rows and model_available:
                    group_stats["requests_planned"] += 1
                    group_stats["atoms_batched"] += len(rows)
                    ids = [item["requirement_id"] for _, candidates, context in rows
                           for item in [*candidates, *context]]
                    group_stats["candidate_entries"] += len(ids)
                    group_stats["unique_candidates"] += len(set(ids))
                    future = pool.submit(copy_context().run, self._judge_group, rows)
                return entries, future

            def completed_wave(wave):
                # Full and final partial waves must use the same result adapter.
                # Wait before the coordinator publishes progress or touches the DB.
                wait([future for _, future in wave if future is not None])
                for batch, future in wave:
                    for atom, page, ranking in batch:
                        reply = AtomReply(future, atom.id, len(batch)) if future is not None else None
                        yield atom, page, ranking, reply

            with ThreadPoolExecutor(max_workers=self.parallelism) as pool:
                wave = []
                groups = prepared_groups()
                if self.compact_format:
                    groups = merge_related_groups(groups, self._group_fit_reason)
                for entries, rows in groups:
                    wave.append(submit(pool, entries, rows))
                    if len(wave) == self.parallelism:
                        yield from completed_wave(wave)
                        wave = []
                if wave:
                    yield from completed_wave(wave)

        def matching_inputs():
            if self.grouped_matching:
                yield from grouped_inputs()
                return
            # Ranking, embedding and DB-facing progress stay in the coordinator.
            # Only independent first-batch model calls run concurrently.
            if self.parallelism == 1:
                for atom in znp_clauses:
                    yield atom, None, None, None
                return
            with ThreadPoolExecutor(max_workers=self.parallelism) as pool:
                for offset in range(0, len(znp_clauses), self.parallelism):
                    if not model_available:
                        for atom in znp_clauses[offset:]:
                            yield atom, None, None, None
                        return
                    wave = []
                    for atom in znp_clauses[offset:offset + self.parallelism]:
                        page, ranking = retriever.prepare(atom)
                        candidates = page["candidates"]
                        future = None
                        if candidates and len(atom.text) <= 10000 and all(
                            len(item["text"]) <= 10000 for item in candidates
                        ):
                            context, _ = retriever.matching_context(candidates, points)
                            future = pool.submit(
                                copy_context().run, self._judge, atom, candidates, context,
                            )
                        wave.append((atom, page, ranking, future))
                    # Finish all HTTP/checkpoint writes before publishing progress
                    # or performing any database work in the coordinator.
                    wait([entry[3] for entry in wave if entry[3] is not None])
                    yield from wave

        for number, (atom, prepared_page, ranking, prefetched) in enumerate(matching_inputs(), start=1):
            atom_trace: dict[str, Any] = {
                "atom_id": atom.id,
                "clause_number": atom.clause_number,
                "page": atom.page,
                "model_checked": False,
                "outcome": "not_checked",
                "candidates": [],
                "proposed_links": 0,
                "validated_links": 0,
                "steps": [],
            }
            rejected_before = rejected.copy()
            # The mandatory first search never depends on an LLM action.
            diagnostics.record(
                "matching.atom.begin", ordinal=number, total=len(znp_clauses),
                atom_sha=diagnostics.sha(atom.id), atom_chars=len(atom.text),
                source_fragments=len(atom.sources), warnings=len(atom.warnings),
            )
            page = prepared_page if prepared_page is not None else retriever.search(atom)
            diagnostics.record(
                "matching.retrieval",
                ordinal=number, found=len(page["candidates"]),
                has_more=page["has_more"],
                channels=page["ranking_channels"],
                candidates=[{
                    "requirement_sha": diagnostics.sha(row["requirement_id"]),
                    "chars": len(row["text"]),
                    "score": round(float(row["similarity_score"]), 4),
                } for row in page["candidates"]],
            )
            atom_trace["steps"].append({
                "tool": "search_tu", "candidates_count": len(page["candidates"]),
                "channels": page["ranking_channels"],
            })
            atom_trace["candidates"] = [{
                "requirement_id": candidate["requirement_id"],
                "clause_number": candidate["clause_number"],
                "similarity_score": candidate["similarity_score"],
            } for candidate in page["candidates"]]
            for candidate in page["candidates"]:
                remember_candidate(candidate["requirement_id"], atom.id, candidate["similarity_score"])
            batches = 0
            requested_more = False
            source_links = []
            review_candidate_ids = set()
            while page["candidates"] and batches < self.max_batches:
                if (prefetched is None and hasattr(self.ai, "phase_exhausted")
                        and self.ai.phase_exhausted("matching")):
                    matching_limited = True
                    atom_trace["steps"].append({
                        "tool": "matching_budget", "reason": "Matching-phase request limit reached",
                    })
                    break
                batches += 1
                candidates = page["candidates"]
                if not model_available and prefetched is None:
                    break
                if not self.grouped_matching and (len(atom.text) > 10000 or any(len(c["text"]) > 10000 for c in candidates)):
                    atom_trace["steps"].append({
                        "tool": "context_limit",
                        "reason": "An oversized source was not truncated for a compliance verdict",
                    })
                    break
                # Expand around the highest-ranked TU clauses while preserving
                # distinct IDs; neighboring requirements are evidence candidates too.
                context, candidate_by_id = retriever.matching_context(candidates, points)
                for rid, candidate in candidate_by_id.items():
                    remember_candidate(rid, atom.id, candidate.get("similarity_score", 0.0))
                if self.grouped_matching and prefetched is None and self._group_fit_reason(
                    [(atom, candidates, context)],
                ):
                    atom_trace["steps"].append({
                        "tool": "context_limit",
                        "reason": "Grouped source exceeds the configured context budget; no truncation",
                    })
                    break
                diagnostics.record(
                    "matching.batch.begin", atom_index=number, batch=batches,
                    candidate_count=len(candidates), context_count=len(context),
                    text_chars=sum(len(row["text"]) for row in candidates),
                )
                try:
                    if prefetched is not None:
                        future, prefetched = prefetched, None
                        reply = future.result()
                        if reply is None and future.group_size > 1:
                            # Retry only the omitted atom, using the compact format.
                            group_stats["atomic_retries"] += 1
                            reply = self._judge_group([(atom, candidates, context)]).get(atom.id)
                    elif self.grouped_matching:
                        reply = self._judge_group([(atom, candidates, context)]).get(atom.id)
                    else:
                        reply = self._judge(atom, candidates, context)
                except DeepSeekError as exc:
                    if isinstance(exc, LLMCallLimitExceeded) and exc.scope == "phase":
                        matching_limited = True
                        atom_trace["steps"].append({
                            "tool": "matching_budget", "reason": str(exc),
                        })
                        break
                    model_error = str(exc)
                    model_failure_kind = type(exc).__name__
                    diagnostics.record(
                        "matching.llm_failure", atom_index=number,
                        error_type=model_failure_kind,
                        truncated="truncated" in model_error.casefold(),
                    )
                    model_available = False
                    atom_trace["steps"].append({"tool": "llm_fallback", "reason": model_error})
                    break
                diagnostics.record(
                    "matching.batch.reply", atom_index=number, batch=batches,
                    valid_format=isinstance(reply, dict)
                    and isinstance(reply.get("links"), list),
                    proposed_links=len(reply["links"]) if isinstance(reply, dict)
                    and isinstance(reply.get("links"), list) else None,
                    search_more=bool(reply.get("search_more")) if isinstance(reply, dict) else None,
                )
                if not isinstance(reply, dict) or not isinstance(reply.get("links"), list):
                    atom_trace["steps"].append({
                        "tool": "invalid_response", "reason": "Missing links array",
                    })
                    break
                atom_trace["model_checked"] = True
                if (self.grouped_matching and isinstance(reply.get("role"), str)
                        and reply["role"] in {"technical", "context", "metadata", "uncertain"}
                        and isinstance(reply.get("role_reason"), str)):
                    atom_trace["model_role"] = reply["role"]
                    atom_trace["model_role_reason"] = reply["role_reason"][:500]
                # A valid model response is still AI analysis when it concludes
                # that no match exists; it must not be counted as local fallback.
                if self.review_conditions:
                    review_candidate_ids.update(candidate_by_id)
                for rid in candidate_by_id:
                    evaluated[rid] += 1
                    primary_evaluated[rid] += 1
                added = 0
                proposed_total += len(reply["links"])
                atom_trace["proposed_links"] += len(reply["links"])
                for proposal in reply["links"]:
                    if not isinstance(proposal, dict):
                        rejected["invalid_link_shape"] += 1
                        continue
                    rid = str(proposal.get("requirement_id") or "")
                    candidate = candidate_by_id.get(rid)
                    if candidate is None:
                        rejected["unknown_candidate"] += 1
                        continue
                    self._remember_conflict_signal(rid, atom.id, proposal)
                    proposal_id = _proposal_id(rid, atom.id, proposal, distinct_evidence)
                    duplicate = (proposal_id in seen_evidence if distinct_evidence
                                 else (atom.id, rid) in seen)
                    if duplicate:
                        rejected["duplicate_link"] += 1
                        continue
                    manual_before = len(manual_evidence[rid])
                    valid = validate_link(
                        atom, all_requirements[rid], proposal,
                        candidate["similarity_score"], rejected,
                        fragments_by_id=self._fragments_by_id,
                        znp_document_id=self._znp_document_id,
                    )
                    if self.review_conditions:
                        source_links.extend(manual_evidence[rid][manual_before:])
                    if valid is not None:
                        valid["source_phase"] = "matching"
                        links[rid].append(valid)
                        seen.add((atom.id, rid))
                        seen_evidence.add(valid["link_id"])
                        if self.review_conditions:
                            source_links.append(valid)
                        added += 1
                        accepted_total += 1
                        atom_trace["validated_links"] += 1
                        primary_links_total += 1
                if self.review_conditions:
                    checks = validate_part_checks(atom.text, reply, source_links)
                    prior = {row["part"]: row["status"] for row in atom_trace.get("condition_review", [])}
                    for row in checks:
                        if row["status"] == "not_found" and prior.get(row["part"]) == "linked":
                            row["status"] = "linked"
                    if checks:
                        atom_trace["condition_review"] = checks
                atom_trace["steps"].append({
                    "tool": "compare_candidates", "candidates": len(candidates),
                    "accepted_links": added,
                })
                diagnostics.record(
                    "matching.batch.validated", atom_index=number,
                    batch=batches, accepted=added, total_rejected=sum(rejected.values()),
                    rejection_reasons=dict(rejected),
                )
                structural_rejections = sum(count for key, count in rejected.items()
                                            if key not in {"structural_metadata_not_obligation",
                                                           "insufficient_obligation_evidence"})
                # A bad evidence proposal is not a provider failure. In a
                # parallel wave later rows may contain valid evidence.
                # Retain the diagnostic; do not disable Coverage or Targeted.
                if structural_rejections >= 12 and accepted_total == 0:
                    diagnostics.record("matching.invalid_evidence_threshold",
                                       atom_index=number, rejected=structural_rejections)
                # Do not burn through later candidate pages unless the model
                # explicitly requests them. An empty links[] is a valid answer.
                requested_more = bool(reply.get("search_more", False))
                if not page["has_more"] or not requested_more:
                    requested_more = False
                    break
                page = retriever.search(atom, offset=batches * self.batch_size, ranking=ranking)
            if self.review_conditions and any(row["status"] in {"unreviewed", "uncertain"}
                                              for row in atom_trace.get("condition_review", [])):
                review_pending_requirements.update(review_candidate_ids)
                atom_trace["condition_review_incomplete"] = True
            if requested_more and page["candidates"] and batches >= self.max_batches:
                limited_atoms.append(atom.id)
                matching_limited = True
                atom_trace["steps"].append({"tool": "matching_budget",
                    "reason": "Explicit matching page limit reached while more candidates were requested"})
            atom_trace["rejected_links"] = {
                reason: count - rejected_before[reason]
                for reason, count in rejected.items()
                if count > rejected_before[reason]
            }
            step_tools = {step["tool"] for step in atom_trace["steps"]}
            if atom_trace["validated_links"]:
                atom_trace["outcome"] = "accepted_links"
            elif "llm_fallback" in step_tools:
                atom_trace["outcome"] = "model_error"
            elif "matching_budget" in step_tools:
                atom_trace["outcome"] = "request_limit"
            elif "context_limit" in step_tools:
                atom_trace["outcome"] = "context_limit"
            elif "invalid_response" in step_tools:
                atom_trace["outcome"] = "invalid_response"
            elif atom_trace["proposed_links"]:
                atom_trace["outcome"] = "rejected_links"
            elif atom_trace.get("model_role") in {"metadata", "context"} and atom_trace["model_checked"]:
                # Still searchable by targeted retrieval and independent audit.
                atom_trace["outcome"] = "nontechnical_reviewed"
            elif atom_trace["model_checked"]:
                atom_trace["outcome"] = "no_links"
            elif not page["candidates"]:
                atom_trace["outcome"] = "no_candidates"
            elif not model_available:
                atom_trace["outcome"] = "model_skipped"
            traces.append(atom_trace)
            if progress_callback:
                progress_callback("verifying", number, len(znp_clauses), atom.clause_number)

        for atom in secondary:
            traces.append({
                "atom_id": atom.id, "clause_number": atom.clause_number,
                "page": atom.page, "model_checked": False,
                "outcome": "secondary_source_candidate", "candidates": [],
                "proposed_links": 0, "validated_links": 0,
                "rejected_links": {}, "steps": [],
            })
        traces_by_atom = {trace["atom_id"]: trace for trace in traces}
        # Complete coverage is assessed per TU obligation, not from one merged
        # similarity score. We first look for gaps, then perform a targeted
        # second retrieval pass on ZnP; all resulting citations are revalidated.
        obligations = {item.id: build_obligations(
            item, fragments=self._fragments_by_id if self._range_documents() else None,
        ) for item in tu_requirements}
        diagnostics.record(
            "coverage.obligations_built",
            tu_requirements=len(tu_requirements),
            total=sum(len(items) for items in obligations.values()),
        )
        coverage_results: dict[str, list[dict[str, Any]]] = {}
        targeted_results: dict[str, list[dict[str, Any]]] = {}
        targeted_diagnostics: dict[str, dict[str, Any]] = {}
        targeted_calls = 0
        targeted_checked_atoms = set()
        targeted_limit_hit = False
        targeted_truncated_responses = 0
        incomplete_targeted_requirements: set[str] = set()
        # Build the reverse-side semantic candidates once; if local embeddings
        # are unavailable, targeted retrieval falls back to lexical ranking.
        znp_vectors = (
            self.embedder.embed_documents([atom.text for atom in search_clauses])
            if self.targeted_enabled and search_clauses and self.embedder.enabled else []
        )
        if len(znp_vectors) != len(search_clauses) or not self.embedder.enabled:
            znp_vectors = None


        def evidence_for(requirement):
            return [entry for entry in links[requirement.id]
                    if entry["relation"] in {"supports", "partial"}
                    and coverage_scope_allows(entry)]

        retained_coverage = {}

        def pending_obligations(requirement):
            retained = retained_coverage.get(requirement.id, {})
            return [o for o in obligations[requirement.id] if o.id not in retained]

        def coverage_for(requirement, evidence):
            pending = pending_obligations(requirement)
            if self.grouped_matching:
                checked = assess_grouped_coverage(requirement, pending, evidence, self.ai) if pending else []
            else:
                checked = [assess_coverage(requirement, obligation, evidence, self.ai)
                           for obligation in pending]
            by_id = {**retained_coverage.get(requirement.id, {}),
                     **{row["obligation_id"]: row for row in checked}}
            return [by_id[o.id] for o in obligations[requirement.id]]

        def gaps_for(requirement, initial):
            by_id = {row["obligation_id"]: row for row in initial}
            return [obligation for obligation in obligations[requirement.id]
                    if by_id.get(obligation.id, {}).get("status") != "fulfilled"]

        from functools import lru_cache

        @lru_cache(maxsize=64)
        def ranked_query(query, semantic):
            vector = self.embedder.embed_query(query) if semantic and znp_vectors is not None else None
            return tool_search_znp_clauses(query, search_clauses, top_k=len(search_clauses),
                                         query_embedding=vector,
                                         clause_embeddings=znp_vectors if semantic else None)

        def select_targeted(requirement, gaps):
            from app.requirements.retrieval import scoped_query, merge_rankings, targeted_shortlist
            rankings = {}
            compound = len(obligations[requirement.id]) > 1
            for obligation in gaps:
                query = obligation.text
                ranked = ranked_query(query, True)
                scoped = scoped_query(query, obligation.scope)
                if scoped != query:
                    ranked = merge_rankings(ranked, ranked_query(scoped, False))
                rankings[obligation.id] = [row for row in ranked
                            if compound or (row["clause_id"], requirement.id) not in seen]
            # Rank locally, then ask the model once about the best candidates for
            # every gap. The existing transport batches this unique candidate set.
            total = len({row["clause_id"] for rows in rankings.values() for row in rows})
            return targeted_shortlist(rankings), total

        def batched_coverage(rows):
            jobs = []
            result = {}
            for requirement, evidence in rows:
                if not evidence:
                    result[requirement.id] = coverage_for(requirement, evidence)
                    continue
                for obligation in pending_obligations(requirement):
                    jobs.append(StageJob(obligation.id, requirement,
                                         coverage_payload(requirement, obligation, evidence), 420))
            replies = run_stage_jobs("coverage", jobs, points, COVERAGE_PROMPT,
                                     self.ai, self.parallelism, compact_format=self.compact_format)
            for requirement, evidence in rows:
                if requirement.id in result:
                    continue
                checks = []
                for obligation in obligations[requirement.id]:
                    retained = retained_coverage.get(requirement.id, {}).get(obligation.id)
                    if retained is not None:
                        checks.append(retained)
                        continue
                    reply = replies.get(obligation.id)
                    if (not isinstance(reply, dict)
                            or not isinstance(reply.get("covered"), bool)
                            or not isinstance(reply.get("object_consistent"), bool)
                            or not isinstance(reply.get("reasoning"), str)):
                        checks.append({"obligation_id": obligation.id, "text": obligation.text,
                                       "status": "needs_review", "evidence_ids": [],
                                       "reasoning": "Модель не завершила проверку этого условия.",
                                       "checked": False})
                    else:
                        checks.append(retry_invalid_coverage(requirement, obligation, evidence, reply, self.ai))
                result[requirement.id] = checks
            return result

        def batched_coverage_inputs():
            if not model_available:
                for requirement in tu_requirements:
                    yield requirement, None, None, None
                return
            initial_by_id = batched_coverage([(r, evidence_for(r)) for r in tu_requirements])
            jobs = []
            prepared = []
            for requirement in tu_requirements:
                initial = initial_by_id[requirement.id]
                target = None
                if (self.targeted_enabled and gaps_for(requirement, initial)
                        and not getattr(self.ai, "exhausted", False)
                        and not (hasattr(self.ai, "phase_exhausted") and self.ai.phase_exhausted("targeted"))):
                    target = select_targeted(requirement, gaps_for(requirement, initial))
                    if target[0] and not self.use_targeted_tools:
                        for index, group in enumerate(self._targeted_batches(target[0])):
                            jobs.append(StageJob(f"{requirement.id}:targeted:{index}", requirement,
                                                 self._targeted_payload(requirement, group, znp_by_id),
                                                 100 + 180 * sum(len(r["obligation_ids"]) for r in group)))
                prepared.append((requirement, initial, target))
            replies = run_stage_jobs("targeted", jobs, points, self._targeted_prompt(),
                                     self.ai, self.parallelism, compact_format=self.compact_format)
            shared = (self._shared_targeted(prepared, points, znp_by_id)
                      if self.use_targeted_tools and self.compact_format else {})
            for requirement, initial, target in prepared:
                future = None
                if target and target[0] and self.use_targeted_tools and not shared:
                    future = Future()
                    future.set_result(self._judge_targeted_adaptive(requirement, target[0], znp_by_id))
                elif target and target[0]:
                    answers, checked, failed = [], set(), set()
                    groups = self._targeted_batches(target[0])
                    truncated = requests = 0
                    for index, selected in enumerate(groups):
                        key = f"{requirement.id}:targeted:{index}"
                        if self.use_targeted_tools and key not in shared:
                            result = self._judge_targeted_adaptive(requirement, selected, znp_by_id)
                            answers.extend(result["answers"])
                            checked.update(result["checked_ids"])
                            failed.update(result["failed_ids"])
                            requests += result["requests"]
                            truncated += result["truncated"]
                            continue
                        requests += 1
                        if self.use_targeted_tools:
                            selected, reply = shared[key]
                        else:
                            reply = self._resolve_targeted_ranges(
                                requirement, selected, znp_by_id, replies.get(key))
                        ids = {row["clause_id"] for row in selected}
                        if isinstance(reply, dict) and isinstance(reply.get("links"), list):
                            answers.append((selected, reply))
                            if self.use_targeted_tools:
                                checked.update(aid for _, aid in self._targeted_pair_results(selected, reply))
                            else:
                                checked.update(ids)
                        else:
                            failed.update(ids)
                    future = Future()
                    future.set_result({
                        "answers": answers, "checked_ids": checked, "failed_ids": failed,
                        "requests": requests, "truncated": truncated,
                        "invalid_response": bool(failed), "limit_reached": bool(failed) and
                        bool(getattr(self.ai, "exhausted", False) or
                             (hasattr(self.ai, "phase_exhausted") and self.ai.phase_exhausted("targeted"))),
                    })
                yield requirement, initial, target, future

        def coverage_inputs():
            if self.batch_stages:
                yield from batched_coverage_inputs()
                return
            if self.parallelism == 1:
                for requirement in tu_requirements:
                    yield requirement, None, None, None
                return
            # Only model calls run on workers. Candidate ranking, the shared
            # evidence graph, validation and progress callbacks stay here.
            with ThreadPoolExecutor(max_workers=self.parallelism) as pool:
                for offset in range(0, len(tu_requirements), self.parallelism):
                    wave = tu_requirements[offset:offset + self.parallelism]
                    if not model_available:
                        for requirement in wave:
                            yield requirement, None, None, None
                        continue
                    first = [pool.submit(copy_context().run, coverage_for,
                                         requirement, evidence_for(requirement))
                             for requirement in wave]
                    wait(first)
                    prepared = []
                    for requirement, future in zip(wave, first):
                        initial = future.result()
                        gap_queries = gaps_for(requirement, initial)
                        target = None
                        pending = None
                        if (self.targeted_enabled and gap_queries
                                and not getattr(self.ai, "exhausted", False)
                                and not (hasattr(self.ai, "phase_exhausted")
                                         and self.ai.phase_exhausted("targeted"))):
                            target = select_targeted(requirement, gap_queries)
                            selected, _ = target
                            if selected:
                                pending = pool.submit(copy_context().run,
                                                      self._judge_targeted_adaptive,
                                                      requirement, selected, znp_by_id)
                        prepared.append((requirement, initial, target, pending))
                    wait([entry[3] for entry in prepared if entry[3] is not None])
                    yield from prepared

        deferred_coverage = []
        if progress_callback:
            progress_callback("coverage", 0, len(tu_requirements), None)
        for requirement_index, (requirement, prepared_initial, prepared_target, target_future) in enumerate(coverage_inputs(), start=1):
            entries = links[requirement.id]
            diagnostics.record(
                "coverage.requirement.begin",
                tu_sha=diagnostics.sha(requirement.id),
                obligations=len(obligations[requirement.id]),
                source_links=len(entries),
            )
            evidence = [x for x in entries if x["relation"] in {"supports", "partial"}
                        and coverage_scope_allows(x)]
            initial_evidence = json.dumps(evidence, ensure_ascii=False, sort_keys=True)
            initial_supports = list(evidence)
            initial = (prepared_initial if prepared_initial is not None
                       else coverage_for(requirement, evidence) if model_available else [])
            if getattr(self.ai, "exhausted", False):
                model_available = False
                model_error = "Достигнут лимит запросов DeepSeek для сверки"
            gap_queries = gaps_for(requirement, initial)
            targeted: list[dict[str, Any]] = []
            targeted_candidates_count = 0
            targeted_candidates_total = 0
            targeted_model_checked = False
            targeted_skipped_reason = None
            targeted_truncated_for_requirement = 0
            targeted_checked_count = 0
            targeted_failed_count = 0
            pair_states = {}
            if self.targeted_enabled and (model_available or prepared_target is not None) and gap_queries:
                if (prepared_target is None and hasattr(self.ai, "phase_exhausted")
                        and self.ai.phase_exhausted("targeted")):
                    targeted_limit_hit = True
                    targeted_skipped_reason = "limit"
                    incomplete_targeted_requirements.add(requirement.id)
                else:
                    if prepared_target is not None:
                        selected, targeted_candidates_total = prepared_target
                    else:
                        selected, targeted_candidates_total = select_targeted(requirement, gap_queries)
                    targeted_candidates_count = len(selected)
                    pair_states = {(oid, row["clause_id"]): "pending" for row in selected
                                   for oid in row.get("obligation_ids", [])}
                    for candidate in selected:
                        remember_candidate(requirement.id, candidate["clause_id"],
                                           candidate["similarity_score"])
                    diagnostics.record(
                        "targeted.candidates_selected",
                        tu_sha=diagnostics.sha(requirement.id),
                        gap_queries=len(gap_queries),
                        unique_candidates=targeted_candidates_total,
                        selected=len(selected),
                        selected_chars=sum(
                            len(znp_by_id[row["clause_id"]].text) for row in selected
                        ),
                        selected_scores=[round(float(row["similarity_score"]), 4) for row in selected],
                    )
                    if selected:
                        try:
                            batch_result = (target_future.result() if target_future is not None
                                            else self._judge_targeted_adaptive(requirement, selected, znp_by_id))
                        except DeepSeekError as exc:
                            model_error = str(exc)
                            model_failure_kind = type(exc).__name__
                            model_available = False
                            incomplete_targeted_requirements.add(requirement.id)
                            for suggestion in selected:
                                trace = traces_by_atom[suggestion["clause_id"]]
                                trace["steps"].append({"tool": "targeted_error", "reason": model_error})
                                if not trace["validated_links"]:
                                    trace["outcome"] = "targeted_error"
                        else:
                            targeted_calls += batch_result["requests"]
                            targeted_truncated_responses += batch_result["truncated"]
                            targeted_truncated_for_requirement = batch_result["truncated"]
                            targeted_checked_count = len(batch_result["checked_ids"])
                            targeted_failed_count = len(batch_result["failed_ids"])
                            targeted_limit_hit = (
                                targeted_limit_hit or batch_result["limit_reached"]
                            )
                            failed_ids = batch_result["failed_ids"]
                            targeted_model_checked = (
                                bool(batch_result["checked_ids"]) and not failed_ids
                            )
                            targeted_checked_atoms.update(batch_result["checked_ids"])
                            if batch_result["checked_ids"]:
                                evaluated[requirement.id] += 1
                            if failed_ids:
                                incomplete_targeted_requirements.add(requirement.id)
                                if batch_result["limit_reached"]:
                                    targeted_skipped_reason = "limit"
                                elif batch_result["truncated"]:
                                    targeted_skipped_reason = "truncated"
                                else:
                                    targeted_skipped_reason = "invalid_response"
                                for aid in failed_ids:
                                    trace = traces_by_atom[aid]
                                    if batch_result["limit_reached"]:
                                        tool = "targeted_budget"
                                        reason = "DeepSeek targeted request limit reached"
                                        outcome = "request_limit"
                                    elif batch_result["truncated"]:
                                        tool = "targeted_invalid_response"
                                        reason = "DeepSeek targeted response truncated"
                                        outcome = "invalid_response"
                                    else:
                                        tool = "targeted_invalid_response"
                                        reason = "Missing links array"
                                        outcome = "invalid_response"
                                    trace["steps"].append({"tool": tool, "reason": reason})
                                    if not trace["validated_links"]:
                                        trace["outcome"] = outcome
                            for batch, answer in batch_result["answers"]:
                                decided_pairs = self._targeted_pair_results(batch, answer)
                                for pair in decided_pairs:
                                    pair_states[pair] = "judged"
                                # Proposed links are only provisional until the
                                # common provenance gate has accepted them.
                                for proposed in answer["links"]:
                                    if not isinstance(proposed, dict):
                                        continue
                                    aid = proposed.get("atom_id")
                                    oid = proposed.get("obligation_id")
                                    if not isinstance(aid, str):
                                        continue
                                    for pair in decided_pairs:
                                        if pair[1] == aid and (oid is None or oid == pair[0]):
                                            pair_states[pair] = "invalid_response"
                                selected_by_id = {
                                    row["clause_id"]: row for row in batch
                                }
                                proposed_total += len(answer["links"])
                                for proposal in answer["links"]:
                                    if not isinstance(proposal, dict):
                                        rejected["invalid_link_shape"] += 1
                                        continue
                                    aid = str(proposal.get("atom_id") or "")
                                    suggestion = selected_by_id.get(aid)
                                    if suggestion is None:
                                        rejected["unknown_candidate"] += 1
                                        continue
                                    self._remember_conflict_signal(requirement.id, aid, proposal)
                                    allowed_ids = set(suggestion.get("obligation_ids", []))
                                    quote = proposal.get("tu_quote")
                                    owners = [o.id for o in obligations[requirement.id]
                                              if o.id in allowed_ids and isinstance(quote, str)
                                              and quote.strip() and _quote_in_text(o.source_quote, quote)]
                                    supplied = proposal.get("obligation_id")
                                    # Legacy single-condition replies may omit the ID.
                                    # Never silently reinterpret a foreign ID.
                                    if (len(owners) != 1 and supplied is None
                                            or "obligation_id" in proposal and supplied not in owners
                                            or not owners):
                                        rejected["invalid_targeted_obligation"] += 1
                                        incomplete_targeted_requirements.add(requirement.id)
                                        continue
                                    obligation_id = supplied if supplied is not None else owners[0]
                                    link_distinct = distinct_evidence or len(obligations[requirement.id]) > 1
                                    proposal_id = _proposal_id(requirement.id, aid, proposal, link_distinct)
                                    duplicate = (proposal_id in seen_evidence if link_distinct
                                                 else (aid, requirement.id) in seen)
                                    if link_distinct and not distinct_evidence:
                                        duplicate = duplicate or any(
                                            e["atom_id"] == aid
                                            and e["tu_quote"] == quote
                                            and e["quote"] == proposal.get("znp_quote")
                                            and e["proposed_relation"] == proposal.get("relation")
                                            for e in entries)
                                    if duplicate:
                                        if (obligation_id, aid) in decided_pairs:
                                            pair_states[(obligation_id, aid)] = "judged"
                                        continue
                                    atom = znp_by_id[aid]
                                    trace = traces_by_atom[aid]
                                    trace["proposed_links"] += 1
                                    rejection_before = rejected.copy()
                                    entry = validate_link(
                                        atom, requirement, proposal,
                                        suggestion["similarity_score"], rejected,
                                        fragments_by_id=self._fragments_by_id,
                                        znp_document_id=self._znp_document_id,
                                        distinct_evidence=link_distinct,
                                    )
                                    for reason, count in rejected.items():
                                        if count > rejection_before[reason]:
                                            atom_rejections = trace["rejected_links"]
                                            atom_rejections[reason] = (
                                                atom_rejections.get(reason, 0) + count - rejection_before[reason]
                                            )
                                    if entry is None:
                                        continue
                                    if (obligation_id, aid) in decided_pairs:
                                        pair_states[(obligation_id, aid)] = "judged"
                                    entry["source_phase"] = "targeted"
                                    entry["obligation_id"] = obligation_id
                                    entries.append(entry)
                                    seen.add((aid, requirement.id))
                                    seen_evidence.add(entry["link_id"])
                                    accepted_total += 1
                                    traces_by_atom[atom.id]["validated_links"] += 1
                                    targeted_links_total += 1
                                    targeted.append({
                                        "atom_id": aid, "obligation_id": obligation_id, "result": entry["relation"],
                                    })
            elif self.targeted_enabled and not model_available:
                targeted_skipped_reason = "model_unavailable"
                if gap_queries:
                    incomplete_targeted_requirements.add(requirement.id)
            if any(state != "judged" for state in pair_states.values()):
                targeted_model_checked = False
            targeted_diagnostics[requirement.id] = {
                "candidates": targeted_candidates_count,
                "candidates_total": targeted_candidates_total,
                "search_scope": "ranked_shortlist",
                "selected_pairs": len(pair_states),
                "checked": targeted_model_checked,
                "skip_reason": targeted_skipped_reason,
                "checked_candidates": targeted_checked_count,
                "unchecked_candidates": targeted_failed_count,
                "truncated_responses": targeted_truncated_for_requirement,
                "pairs": [{"obligation_id": oid, "atom_id": aid,
                           "status": state if state != "pending" else
                           ("budget_deferred" if targeted_skipped_reason == "limit" else "failed")}
                          for (oid, aid), state in pair_states.items()],
                "deferred_obligation_ids": [gap.id for gap in gap_queries
                    if not any(oid == gap.id and state == "judged" for (oid, _), state in pair_states.items())],
            }
            targeted_results[requirement.id] = targeted
            diagnostics.record(
                "targeted.requirement.end",
                tu_sha=diagnostics.sha(requirement.id),
                checked=targeted_model_checked,
                selected=targeted_candidates_count,
                skip_reason=targeted_skipped_reason,
                truncated=targeted_truncated_for_requirement,
                accepted=len(targeted),
            )
            evidence = [x for x in entries if x["relation"] in {"supports", "partial"}
                        and coverage_scope_allows(x)]
            # Never pay for the same coverage analysis twice when targeted
            # retrieval added no new evidence.
            if initial and initial_evidence == json.dumps(evidence, ensure_ascii=False, sort_keys=True):
                coverage_results[requirement.id] = initial
            elif model_available:
                retained_coverage[requirement.id] = retain_confirmed_coverage(
                    requirement, obligations[requirement.id], evidence, initial)
                unchanged = retain_unchanged_coverage(requirement, obligations[requirement.id],
                                                     initial_supports, evidence, initial)
                retained_coverage[requirement.id].update(unchanged)
                diagnostics.record("coverage.reused_unchanged", count=len(unchanged))
                if self.parallelism > 1 or self.batch_stages:
                    deferred_coverage.append((requirement, evidence))
                else:
                    coverage_results[requirement.id] = coverage_for(requirement, evidence)
            else:
                coverage_results[requirement.id] = [{
                "obligation_id": obligation.id, "text": obligation.text,
                "status": "needs_review", "evidence_ids": [],
                "reasoning": "Модель недоступна, покрытие не подтверждено",
                "checked": False,
                } for obligation in obligations[requirement.id]]
            if getattr(self.ai, "exhausted", False):
                model_available = False
                model_error = "Достигнут лимит запросов DeepSeek для сверки"
            if progress_callback:
                progress_callback(
                    "coverage", len(coverage_results), len(tu_requirements),
                    requirement.clause_number,
                )

        # Targeted evidence has been merged in source order. Recheck only
        # changed evidence, with the same shared cap and bounded concurrency.
        if deferred_coverage and self.batch_stages and model_available:
            coverage_results.update(batched_coverage(deferred_coverage))
            deferred_coverage = []
        if deferred_coverage:
            with ThreadPoolExecutor(max_workers=self.parallelism) as pool:
                for offset in range(0, len(deferred_coverage), self.parallelism):
                    wave = deferred_coverage[offset:offset + self.parallelism]
                    jobs = [
                        pool.submit(copy_context().run, coverage_for, requirement, evidence)
                        if model_available else None
                        for requirement, evidence in wave
                    ]
                    wait([future for future in jobs if future is not None])
                    for (requirement, _), future in zip(wave, jobs):
                        coverage_results[requirement.id] = (future.result() if future is not None else [{
                            "obligation_id": obligation.id, "text": obligation.text,
                            "status": "needs_review", "evidence_ids": [],
                            "reasoning": "Модель недоступна, покрытие не подтверждено", "checked": False,
                        } for obligation in obligations[requirement.id]])
                        if progress_callback:
                            progress_callback("coverage", len(coverage_results), len(tu_requirements),
                                              requirement.clause_number)
                    if getattr(self.ai, "exhausted", False):
                        model_available = False
                        model_error = "Достигнут лимит запросов DeepSeek для сверки"

        for trace in traces:
            if trace["proposed_links"] and not trace["validated_links"] and trace["outcome"] == "no_links":
                trace["outcome"] = "rejected_links"

        diagnostics.record(
            "coverage.completed",
            requirements=len(coverage_results),
            statuses=dict(Counter(
                row["status"] for rows in coverage_results.values() for row in rows
            )),
        )

        # Contradictions are sourced from the ENTIRE ZnP, independently of
        # the supporting-link retrieval. A partially covered TU requirement
        # also needs an audit: confirmed obligations must not hide opposition.
        # Broad lexical overlap is not itself a contradiction. An incomplete
        # audit must never silently become a clean audit.
        audits: dict[str, dict[str, Any]] = {}
        audited_atom_ids: set[str] = set()
        audit_failed = False
        if progress_callback:
            progress_callback("audit", 0, len(tu_requirements), None)
        def audit_candidates(requirement):
            covered = any(row["status"] == "fulfilled"
                          for row in coverage_results[requirement.id])
            candidates = (conflict_candidates(requirement, search_clauses)
                          if covered and links.get(requirement.id) else [])
            if not covered:
                # An explicit opposite qualitative specification needs review
                # even if Coverage selected no safe supporting evidence.
                opposite = [atom for atom in search_clauses
                            if excitation_mode_opposition(requirement.text, atom.text)]
                from app.requirements.coverage import scoped_numeric_signal
                numeric = [atom for atom in search_clauses
                           if scoped_numeric_signal(requirement.text, atom.text)]
                pool = {atom.id: atom for atom in [*opposite, *numeric]}
                candidates = [row for row in conflict_candidates(requirement, list(pool.values()))
                              if row.get("qualitative_opposition")
                              or scoped_numeric_signal(requirement.text, row["text"])]
            signaled = {aid for rid, aid in self._conflict_signals if rid == requirement.id}
            existing = {row["atom_id"]: row for row in candidates}
            # Audit even a rejected proposal if its pair was authorized.
            # Source material comes from the original atom, not model text.
            for atom in search_clauses:
                if atom.id in signaled and atom.id not in existing:
                    candidates.append({
                        "atom_id": atom.id, "text": atom.text,
                        "clause_number": atom.clause_number,
                        "sources": atom.sources, "context_sources": atom.context_sources,
                        "fragment_id": atom.fragment_id, "page": atom.page,
                        "mismatches": [], "shared_subject_tokens": 0, "object_ids": [],
                    })
            if self.compact_format:
                original = len(candidates)
                candidates = route_reference_catalog_audit(requirement, candidates, signaled)
                if len(candidates) != original:
                    diagnostics.record("contradictions.reference_catalog", before=original, after=len(candidates))
            return sorted(candidates, key=lambda row: row["atom_id"] not in signaled)

        def batched_audit_inputs():
            prepared = [(r, audit_candidates(r)) for r in tu_requirements]
            jobs = []
            batches_by_id = {}
            from app.core.config import settings
            config = getattr(self.ai, "config", settings)
            for requirement, candidates in prepared:
                if not model_available or (hasattr(self.ai, "phase_exhausted")
                                           and self.ai.phase_exhausted("contradictions")):
                    continue
                batches = (list(conflict_batches(candidates, len(obligations[requirement.id]),
                                                 config.grouped_output_target)) if self.compact_format
                           else [candidates[i:i+8] for i in range(0, len(candidates), 8)])
                batches_by_id[requirement.id] = batches
                for index, batch in enumerate(batches):
                    offset = index * 8
                    payload, _ = conflict_payload(requirement, batch, fragments=self._fragments_by_id,
                                                  range_documents=self._range_documents())
                    # The answer contains a disposition for each applicable
                    # obligation, not just one per candidate.
                    pair_count = sum(max(1, len(row["obligation_ids"]))
                                     for row in payload["candidates"])
                    if self.compact_format:
                        for row in payload["candidates"]:
                            row.pop("shared_subject_tokens", None)  # retrieval-only score
                    jobs.append(StageJob(f"{requirement.id}:{offset}", requirement,
                                         payload, 100 + 180 * (pair_count if self.compact_format else len(batch))))
            prompt = CONFLICT_PROMPT + (REVIEW_RANGE_PROMPT if self._range_documents() else "")
            if self.compact_format:
                prompt += COMPACT_CONFLICT_PROMPT
            replies = run_stage_jobs("contradictions", jobs, points, prompt,
                                     self.ai, self.parallelism, compact_format=self.compact_format)
            scheduled = {j.id for j in jobs}
            for requirement, candidates in prepared:
                future = None
                if f"{requirement.id}:0" in scheduled:
                    # Reuse the established per-candidate provenance validator
                    # with the already received replies, not a second API call.
                    class SavedReplies:
                        def __init__(self, rows):
                            self.rows = iter(rows)
                        def complete_json(self, **kwargs):
                            return next(self.rows)
                    batches = batches_by_id[requirement.id]
                    saved = SavedReplies([replies.get(f"{requirement.id}:{i*8}")
                                          for i in range(len(batches))])
                    future = Future()
                    future.set_result(assess_conflicts(requirement, candidates, saved, batches=batches,
                                                     fragments=self._fragments_by_id,
                                                     range_documents=self._range_documents(),
                                                     source_documents={"tu": self._tu_document_id, "znp": self._znp_document_id}))
                yield requirement, candidates, future

        def audit_inputs():
            if self.batch_stages:
                yield from batched_audit_inputs()
                return
            if self.parallelism == 1:
                for requirement in tu_requirements:
                    yield requirement, audit_candidates(requirement), None
                return
            with ThreadPoolExecutor(max_workers=self.parallelism) as pool:
                for offset in range(0, len(tu_requirements), self.parallelism):
                    wave = []
                    for requirement in tu_requirements[offset:offset + self.parallelism]:
                        candidates = audit_candidates(requirement)
                        future = None
                        if candidates and model_available and not (
                            hasattr(self.ai, "phase_exhausted")
                            and self.ai.phase_exhausted("contradictions")
                        ):
                            future = pool.submit(copy_context().run, assess_conflicts,
                                                 requirement, candidates, self.ai,
                                                 fragments=self._fragments_by_id,
                                                 range_documents=self._range_documents(),
                                                 source_documents={"tu": self._tu_document_id, "znp": self._znp_document_id})
                        wave.append((requirement, candidates, future))
                    wait([entry[2] for entry in wave if entry[2] is not None])
                    yield from wave

        for audit_index, (requirement, candidates, audit_future) in enumerate(audit_inputs(), start=1):
            covered = any(row["status"] == "fulfilled"
                          for row in coverage_results[requirement.id])
            selected = candidates
            checked_ids: set[str] = set()
            confirmed: list[dict[str, Any]] = []
            uncertain: list[str] = []
            failed_ids: set[str] = set()
            calls = 0
            if audit_future is not None or (selected and model_available and not (
                hasattr(self.ai, "phase_exhausted")
                and self.ai.phase_exhausted("contradictions")
            )):
                confirmed, uncertain, calls, audit_failures = (
                    audit_future.result() if audit_future is not None
                    else assess_conflicts(requirement, selected, self.ai,
                                          fragments=self._fragments_by_id,
                                          range_documents=self._range_documents(),
                                          source_documents={"tu": self._tu_document_id, "znp": self._znp_document_id})
                )
                failed_ids = {failure["atom_id"] for failure in audit_failures}
                audit_failed = audit_failed or bool(audit_failures)
                # assess_conflicts visits every supplied batch, recording
                # every candidate of a failed batch in audit_failures.
                checked_ids = {item["atom_id"] for item in selected} - failed_ids
                audited_atom_ids.update(checked_ids)
                for failure in audit_failures:
                    trace = traces_by_atom[failure["atom_id"]]
                    trace["steps"].append({"tool": "audit_error", "reason": failure["reason"]})
                    if not trace["validated_links"]:
                        trace["outcome"] = "audit_error"
                for atom_id in uncertain:
                    if atom_id in failed_ids:
                        continue
                    trace = traces_by_atom[atom_id]
                    trace["steps"].append({"tool": "audit_uncertain"})
                    if trace["outcome"] in {"no_links", "nontechnical_reviewed"}:
                        trace["outcome"] = "audit_uncertain"
            cleared_signals = {item["atom_id"] for item in candidates
                               if item["atom_id"] in checked_ids and item["atom_id"] not in uncertain
                               and (item.get("audit_disjoint") or item.get("audit_explicitly_cleared"))
                               and not any(c["atom_id"] == item["atom_id"] for c in confirmed)}
            remaining_ids = {item["atom_id"] for item in candidates} - checked_ids
            pending_count = len(remaining_ids)
            diagnostics.record(
                "contradictions.audit", tu_sha=diagnostics.sha(requirement.id),
                candidates=len(candidates), checked=len(checked_ids),
                pending=pending_count, confirmed=len(confirmed),
                uncertain=len(uncertain),
            )
            audits[requirement.id] = {
                "cleared_signal_atom_ids": sorted(cleared_signals),
                "pair_decisions": [d for item in candidates for d in item.get("audit_pair_decisions", [])],
                "candidate_count": len(candidates),
                "candidates_checked": len(checked_ids),
                "checked_atom_ids": sorted(checked_ids),
                "remaining_atom_ids": sorted(remaining_ids),
                "confirmed": confirmed,
                "uncertain_atom_ids": uncertain,
                "unreviewed_count": pending_count,
                "llm_calls": calls,
                "complete": not pending_count and not uncertain and not failed_ids,
                "skipped_uncovered": not covered and not candidates,
                "signaled_atom_ids": sorted(aid for rid, aid in self._conflict_signals
                                           if rid == requirement.id),
            }
            if progress_callback:
                progress_callback(
                    "audit", audit_index, len(tu_requirements),
                    requirement.clause_number,
                )

        published_links = {r.id: reconcile_conflict_links(links[r.id], audits[r.id]["confirmed"])
                           for r in tu_requirements}
        atom_links: dict[str, list[dict[str, Any]]] = defaultdict(list)
        audit_link_counts: Counter[str] = Counter()
        for requirement in tu_requirements:
            for link in published_links[requirement.id]:
                atom_links[link["atom_id"]].append({
                    "tu_requirement_id": requirement.id,
                    "tu_clause_number": requirement.clause_number,
                    "tu_text": requirement.text[:1000],
                    "relation": link["relation"],
                    "proposed_relation": link.get("proposed_relation", link["relation"]),
                    "source_phase": link.get("source_phase", "audit"),
                    "confidence": (
                        link.get("confidence")
                        if link.get("model_confidence_available") else None
                    ),
                    "search_score": link.get("search_score"),
                    "tu_quote": link["tu_quote"],
                    "znp_quote": link["quote"],
                    "fragment_id": link.get("fragment_id"),
                    "tu_fragment_id": link.get("tu_fragment_id"),
                    "reasoning": link.get("reasoning", ""),
                })
            audit_link_counts.update(link["atom_id"] for link in audits[requirement.id]["confirmed"])

        # Separate manual leads from accepted evidence. Duplicated proposals
        # are collapsed, and a later valid match supersedes the earlier lead.
        manual_by_atom = defaultdict(list)
        for requirement in tu_requirements:
            unique = {entry["link_id"]: entry for entry in manual_evidence[requirement.id]
                      if (entry["link_id"] not in seen_evidence if distinct_evidence
                          else (entry["atom_id"], requirement.id) not in seen)}
            manual_evidence[requirement.id] = list(unique.values())
            for entry in unique.values():
                manual_by_atom[entry["atom_id"]].append({
                    **entry, "tu_requirement_id": requirement.id,
                    "tu_clause_number": requirement.clause_number,
                    "tu_text": requirement.text,
                })

        obligation_rows = [
            row
            for requirement in tu_requirements
            for row in coverage_results[requirement.id]
        ]
        coverage_summary = {
            "total": len(obligation_rows),
            "checked": sum(row.get("checked", False) for row in obligation_rows),
            "unreviewed": sum(not row.get("checked", False) for row in obligation_rows),
            "fulfilled": sum(row.get("status") == "fulfilled" for row in obligation_rows),
            "uncovered": sum(row.get("status") == "uncovered" for row in obligation_rows),
        }
        primary_checked = sum(bool(trace["model_checked"]) for trace in traces)
        matching_summary = {
            "total": len(znp_clauses),
            "checked": primary_checked,
            "unreviewed": len(znp_clauses) - primary_checked,
            "validated_links": primary_links_total,
            "limited": matching_limited,
        }
        if self.batch_stages and hasattr(self.ai, "attempted"):
            targeted_calls = self.ai.attempted["targeted"]
        targeted_summary = {
            "enabled": self.targeted_enabled,
            "attempted": targeted_calls if self.targeted_enabled else 0,
            "validated_links": targeted_links_total,
            "limit_reached": targeted_limit_hit,
            "truncated_responses": targeted_truncated_responses,
            "incomplete_requirements": len(incomplete_targeted_requirements),
            "search_scope": "ranked_shortlist",
            "selected_pairs": sum(row["selected_pairs"] for row in targeted_diagnostics.values()),
        }

        # Missing primary decisions are document-level incompleteness.
        # Examine every unchecked atom (not merely Top-K retrieval candidates)
        # against each TU; the independent contradiction audit remains required.
        secondary_ids = {atom.id for atom in secondary}
        pending_atoms = [znp_by_id[trace["atom_id"]] for trace in traces
                         if trace["atom_id"] in znp_by_id
                         and trace["atom_id"] not in secondary_ids
                         and (not trace["model_checked"] or any(
                             step["tool"] in {"matching_budget", "context_limit",
                                              "invalid_response", "llm_fallback"}
                             for step in trace["steps"]))]
        checked: list[RequirementCheckItem] = []
        for requirement in tu_requirements:
            matches = links.get(requirement.id, [])
            supported = [link for link in matches if link["relation"] == "supports"]
            partial = [link for link in matches if link["relation"] == "partial"]
            published = published_links[requirement.id]
            conflicts = [link for link in published if link["relation"] == "conflicts"]
            audit = audits[requirement.id]
            obligation_checks = coverage_results[requirement.id]
            approved_evidence_ids = {
                evidence_id
                for row in obligation_checks if row["status"] == "fulfilled"
                for evidence_id in row["evidence_ids"]
            }
            matched = select_display_evidence(published, approved_evidence_ids)
            evidence_text = "\n".join(
                znp_by_id[entry["atom_id"]].text
                for entry in matches if entry["link_id"] in approved_evidence_ids
            )
            params = tool_verify_engineering_params(requirement.text, evidence_text)
            coverage = tool_check_list_coverage(requirement.text, evidence_text)
            linked_ids = {entry["atom_id"] for entry in matches
                          if entry["link_id"] in approved_evidence_ids}
            # Retrieval similarity does not create an evidence dependency.
            # Unexamined contradictions are handled by the independent audit.
            local_pending = [atom.id for atom in pending_atoms
                             if atom.id in linked_ids
                             or (requirement.id, atom.id) in self._conflict_signals
                             or (scope_overlap(requirement.text, atom.text)
                                 and tool_verify_engineering_params(
                                     requirement.text, atom.text)["comparison_status"] == "mismatch")]
            cleared_signals = set(audit["cleared_signal_atom_ids"])
            unresolved_manual = [entry for entry in manual_evidence[requirement.id]
                                 if entry["atom_id"] not in cleared_signals
                                 and entry.get("proposed_relation") == "conflicts"]
            complete = (
                all_obligations_covered(obligation_checks)
                and bool(supported or partial)
                and not local_pending
                # Optional search and ZnP part-review diagnostics cannot
                # invalidate independently covered TU conditions.
                # Each obligation was checked against its OWN cited evidence.
                # Rechecking the concatenated text of different objects as one
                # parameter set incorrectly rejects valid compound requirements.
                and not conflicts
                and not unresolved_manual
                and audit["complete"]
                and all(row.get("checked", False) for row in obligation_checks)
                # Only selected evidence can establish coverage. Warnings on
                # unrelated partial matches do not invalidate independently
                # checked evidence; conflicts and source completeness still
                # have their own mandatory gates.
                and not any(blocking_coverage_warnings(entry)
                            for entry in matches
                            if entry.get("proposed_relation") == "conflicts"
                            and entry["atom_id"] not in cleared_signals)
                # A demoted contradiction is not proof of absence of a
                # contradiction. Leave semantically plausible opposition
                # for explicit review rather than silently accepting it.
                and not any(entry.get("proposed_relation") == "conflicts"
                            and entry["atom_id"] not in cleared_signals
                            and (self.grouped_matching or entry.get("scope_consistent", True))
                            for entry in matches)
            )
            status = RequirementStatus.fulfilled if complete else RequirementStatus.needs_review
            if conflicts:
                reason = f"Обнаружены возможные противоречия ({len(conflicts)}); необходима проверка инженера."
            elif audit["uncertain_atom_ids"] or audit["unreviewed_count"]:
                remaining_audit = len(audit["uncertain_atom_ids"]) + audit["unreviewed_count"]
                reason = f"Контроль противоречий не завершён ({remaining_audit} кандидатов)."
            elif unresolved_manual:
                reason = "Есть дословные цитаты, смысл которых автоматическая проверка не подтвердила; требуется решение инженера."
            elif local_pending:
                reason = "Не завершена проверка связанных положений ЗнП."
            elif complete:
                reason = f"Все {len(obligation_checks)} обязательных условия ТУ подтверждены и проверены."
            elif requirement.id in review_pending_requirements:
                reason = "Некоторые условия ТУ не покрыты; проверка положений ЗнП не завершена."
            elif requirement.id in incomplete_targeted_requirements:
                reason = "Дополнительная проверка ТУ → ЗнП завершена не полностью; требуется проверка инженера."
            else:
                remaining = sum(row["status"] != "fulfilled" for row in obligation_checks)
                reason = f"Не подтверждено условий ТУ: {remaining} из {len(obligation_checks)}."
            # Ranking is only a navigation aid for the engineer. Never treat
            # these candidates as evidence, a compliance decision, or absence.
            unresolved_leads = []
            if not complete and self.grouped_matching:
                disputed = {entry["atom_id"] for entry in manual_evidence[requirement.id]}
                for aid, score in sorted(manual_rankings[requirement.id].items(),
                                         key=lambda pair: pair[1], reverse=True):
                    if (aid, requirement.id) in seen or aid in disputed:
                        continue
                    candidate = znp_by_id[aid]
                    unresolved_leads.append({
                        "atom_id": aid, "clause_number": candidate.clause_number,
                        "text": candidate.text, "fragment_id": candidate.fragment_id,
                        "sources": candidate.sources, "search_score": score,
                    })
            shadow = []
            if self.evidence_version == 2 and len(obligations[requirement.id]) == 1:
                probe = matching_shadow(requirement, obligations[requirement.id][0], evidence_for(requirement))
                if probe is not None:
                    actual = obligation_checks[0] if obligation_checks else {}
                    shadow.append({**probe, "coverage_status": actual.get("status"),
                                   "coverage_checked": bool(actual.get("checked"))})
            superseded = [entry for entry in matches if entry not in published]
            details = {
                "version": 3,
                **({"matching_shadow": shadow} if self.evidence_version == 2 else {}),
                "pipeline": "znp_first_conservative",
                "matches": published,
                **({"superseded_matches": superseded} if superseded else {}),
                "display_link_id": matched.get("link_id") if matched else None,
                "review_only_matches": manual_evidence[requirement.id],
                "manual_candidates": unresolved_leads[:6],
                "manual_candidates_total": len(unresolved_leads),
                "obligations": [row.as_dict() for row in obligations[requirement.id]],
                "obligation_coverage": obligation_checks,
                "local_obligations_covered": all_obligations_covered(obligation_checks),
                "coverage_check": coverage,
                "param_check": params,
                "targeted_search": targeted_results[requirement.id],
                "targeted_diagnostics": targeted_diagnostics[requirement.id],
                "contradiction_audit": audit,
                "znp_atoms_processed": len(znp_clauses),
                "candidate_limit_reached": bool(set(local_pending) & set(limited_atoms)),
                "targeted_incomplete": requirement.id in incomplete_targeted_requirements,
                "matching_pending_atom_ids": local_pending,
                "model_error": model_error if local_pending or not complete else None,
                "ai_model_evaluations": evaluated[requirement.id],
                "primary_candidate_evaluations": primary_evaluated[requirement.id],
                "validated_links": len(matches),
                "unmatched": not bool(published),
                **({"condition_review_incomplete": requirement.id in review_pending_requirements}
                   if self.review_conditions else {}),
            }
            result_clause = znp_by_id.get(matched.get("clause_id", matched["atom_id"])) if matched else None
            checked.append(RequirementCheckItem(
                id=str(uuid4()),
                requirement=requirement,
                status=status,
                automatic_status=status,
                confidence_score=(min(link["confidence"] for link in supported)
                                  if complete and supported else 0.0),
                matched_clause=result_clause,
                tu_quote=matched["tu_quote"] if matched else requirement.text[:120],
                znp_quote=matched["quote"] if matched else None,
                reasoning=reason,
                validation_details=details,
                is_confirmed_by_human=False,
                method="llm" if evaluated[requirement.id] else "deterministic",
                channels=["lexical", "semantic"] if retriever.vectors is not None else ["lexical"],
            ))

        linked_atom_ids = set(atom_links)
        stats = requirement_stats(item.status for item in checked)
        diagnostics.record(
            "matching.finished",
            status_counts=stats, matched_links=accepted_total,
            rejected_links=dict(rejected), limited_matching=matching_limited,
            limited_targeted=targeted_limit_hit,
            truncated_targeted=targeted_truncated_responses,
            model_failure_kind=model_failure_kind,
            elapsed_ms=round((time.perf_counter() - start) * 1000),
        )
        return CheckRequirementsResponse(
            checked_requirements=checked,
            stats=stats,
            trace_info={
                "pipeline": "znp_first_conservative",
                **({"evidence_version": 2, "hybrid_shadow": {
                    "eligible": sum(len((item.validation_details or {}).get("matching_shadow", [])) for item in checked),
                    "agreed": sum(row["coverage_status"] == "fulfilled" and row["coverage_checked"]
                                  for item in checked for row in (item.validation_details or {}).get("matching_shadow", [])),
                    "official_verdict_changed": False,
                }} if self.evidence_version == 2 else {}),
                "execution_time_ms": round((time.perf_counter() - start) * 1000, 2),
                "local_timings_ms": {**{k: round(v, 3) for k, v in retriever.timings_ms.items()},
                                     'link_validation': round(validation_ms, 3)},
                "znp_atoms_processed": len(znp_clauses),
                "znp_atoms_total": len(znp_clauses),
                "secondary_source_candidates": len(secondary),
                "links_total": sum(len(entries) for entries in links.values()),
                "tu_obligations_total": sum(len(items) for items in obligations.values()),
                "targeted_model_calls": targeted_calls,
                "independent_conflict_candidates": sum(a["candidate_count"] for a in audits.values()),
                "independent_conflict_links": sum(len(a["confirmed"]) for a in audits.values()),
                "coverage_blocking_reasons": dict(Counter(
                    reason for rows in coverage_results.values() for row in rows
                    for reason in row.get("blocking_reasons", [
                        "no_evidence" if row["status"] == "uncovered" else "coverage_unresolved"
                    ] if row["status"] != "fulfilled" else [])
                )),
                "uncovered_obligations": sum(sum(r["status"] != "fulfilled" for r in rows)
                                            for rows in coverage_results.values()),
                "retrieval_limited_atoms": len(set(limited_atoms)),
                "agent_runs": traces,
                "znp_atom_results": [{
                    "atom_id": atom.id,
                    "clause_number": atom.clause_number,
                    "text": atom.text,
                    "page": atom.page,
                    "fragment_id": atom.fragment_id,
                    "fragment_text": atom.fragment_text,
                    "section_path": atom.section_path,
                    "sources": atom.sources,
                    "context_sources": atom.context_sources,
                    "warnings": atom.warnings,
                    # Only the primary ZnP -> TU search counts here.
                    "model_checked": trace["model_checked"],
                    "targeted_checked": atom.id in targeted_checked_atoms,
                    "audit_checked": atom.id in audited_atom_ids,
                    "outcome": "accepted_links" if atom.id in linked_atom_ids else trace["outcome"],
                    "model_role": trace.get("model_role"),
                    "model_role_reason": trace.get("model_role_reason"),
                    **({"condition_review": trace.get("condition_review", []),
                        "condition_review_incomplete": trace.get("condition_review_incomplete", False)}
                       if self.review_conditions else {}),
                    "candidates": trace["candidates"],
                    "search_channels": trace["steps"][0].get("channels", []) if trace["steps"] else [],
                    "proposed_links": trace["proposed_links"],
                    "validated_links": trace["validated_links"],
                    "rejected_links": trace["rejected_links"],
                    "independent_conflict_links": audit_link_counts[atom.id],
                    "error": next((step.get("reason") for step in reversed(trace["steps"])
                                   if step["tool"] in {"llm_fallback", "invalid_response",
                                                       "matching_budget", "context_limit", "targeted_error",
                                                       "targeted_budget", "targeted_invalid_response",
                                                       "audit_error"}), None),
                    "candidates_count": (
                        trace["steps"][0].get("candidates_count", 0)
                        if trace["steps"] else 0
                    ),
                    "links": atom_links.get(atom.id, []),
                    "review_only_matches": manual_by_atom.get(atom.id, []),
                } for atom, trace in zip(search_clauses, traces)],
                "matching_limit_reached": matching_limited,
                "primary_matching_mode": "grouped" if self.grouped_matching else "atomic",
                "stage_batching": bool(self.batch_stages),
                "compact_format": self.compact_format,
                "promote_points": self.promote_points,
                "review_conditions": self.review_conditions,
                "conflict_first": self.conflict_first,
                "condition_review_incomplete_atoms": sum(bool(t.get("condition_review_incomplete")) for t in traces),
                "grouped_matching": group_stats if self.grouped_matching else None,
                "primary_parallelism": self.parallelism,
                "coverage_parallelism": self.parallelism,
                "audit_parallelism": self.parallelism,
                "comparison_stages": {
                    "matching": matching_summary,
                    "coverage": coverage_summary,
                    "targeted": targeted_summary,
                    "contradictions": {
                        "candidates": sum(a["candidate_count"] for a in audits.values()),
                        "checked": sum(a["candidates_checked"] for a in audits.values()),
                        "unreviewed": sum(max(0, a["candidate_count"] - a["candidates_checked"])
                                          for a in audits.values()),
                        "failed": audit_failed,
                    },
                },
                "ai_evaluated_requirements": sum(bool(v) for v in evaluated.values()),
                "proposed_links": proposed_total,
                "validated_links": accepted_total,
                "rejected_links": dict(rejected),
                "stopped_due_to_invalid_evidence": stopped_due_to_invalid_evidence,
                "targeted_limit_reached": targeted_limit_hit,
                "targeted_truncated_responses": targeted_truncated_responses,
                "targeted_incomplete_requirements": len(incomplete_targeted_requirements),
                "model_failure_kind": model_failure_kind,
                "model_failure_reason": model_error,
                "embedding": self.embedder.status(),
                "degraded": (
                    not model_available or targeted_limit_hit or matching_limited
                    or primary_checked != len(znp_clauses)
                    or bool(incomplete_targeted_requirements) or audit_failed
                    or bool(coverage_summary["unreviewed"])
                    or bool(review_pending_requirements)
                ),
            },
        )
