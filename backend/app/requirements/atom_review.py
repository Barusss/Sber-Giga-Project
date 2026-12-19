"""One-atom DeepSeek recheck from a saved report.

Creates separate review evidence. It does NOT rewrite the completed run,
human decisions, coverage verdicts or project findings.
"""
from __future__ import annotations

from collections import Counter

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.deepseek import DeepSeekClient
from app.ai.embeddings import EmbeddingService
from app.core.models import (
    ComparisonAtomReview, ComparisonPair, ComparisonRun, Fragment,
)
from app.requirements.checkpoints import CheckpointedDeepSeek
from app.requirements.operation_profile import profile_config
from app.requirements.stage_batching import PointContext
from app.requirements.llm_tracking import TrackedRequirementsLLM
from app.requirements.retrieval import RequirementRetriever
from app.requirements.schemas import TURequirement, ZNPClause
from app.requirements.znp_first import ZnPFirstAgent


def run_atom_recheck(db: Session, *, project_id: str, pair_id: str,
                     run_id: str, atom_id: str, job_id: str,
                     session_factory=None, llm_profile=None) -> dict:
    pair = db.get(ComparisonPair, pair_id)
    if pair is None or pair.project_id != project_id:
        raise HTTPException(404, "Comparison pair not found")
    run = db.get(ComparisonRun, run_id)
    if run is None or run.pair_id != pair_id:
        raise HTTPException(404, "Comparison run not found")
    trace = (run.result or {}).get("trace_info") or {}
    atom_rows = trace.get("znp_atom_results") or []
    row = next((x for x in atom_rows if x.get("atom_id") == atom_id), None)
    if row is None:
        raise HTTPException(404, "ZnP atom not found in this report")
    if not row.get("sources"):
        raise HTTPException(
            409, "Этот снимок не содержит проверяемых исходных фрагментов ЗнП. "
                 "Для повторной проверки используйте результат новой полной сверки.",
        )
    fragments_by_id = {}
    for source in row["sources"]:
        fragment = db.get(Fragment, source.get("fragment_id"))
        if fragment is None or fragment.document_id != pair.znp_document_id:
            raise HTTPException(409, "ZnP source fragment no longer matches this document")
        fragments_by_id[fragment.id] = fragment
        original = " ".join(fragment.text.split()).casefold()
        quote = " ".join(str(source.get("text") or "").split()).casefold()
        if not quote or quote not in original:
            raise HTTPException(409, "ZnP source text is not verifiable")

    atom = ZNPClause.model_validate({
        "id": row["atom_id"],
        "clause_number": row["clause_number"],
        "text": row["text"],
        "fragment_id": row.get("fragment_id"),
        "fragment_text": row.get("fragment_text"),
        "page": row.get("page"),
        "section_path": row.get("section_path"),
        "sources": row["sources"],
        "context_sources": row.get("context_sources", []),
        "warnings": row.get("warnings", []),
    })
    tu_items = [
        TURequirement.model_validate(item["requirement"])
        for item in (run.result or {}).get("checked_requirements", [])
    ]
    if not tu_items:
        raise HTTPException(409, "No TU requirements in saved report")

    # Preserve old in-progress jobs' exact atomic requests. New rechecks
    # use the same point-aware compact request as the full comparison.
    config = profile_config(llm_profile)
    points = None
    if llm_profile is not None:
        fragments = db.scalars(select(Fragment).where(
            Fragment.document_id.in_([pair.tu_document_id, pair.znp_document_id])
        )).all()
        fragments_by_id = {fragment.id: fragment for fragment in fragments}
        for item, document_id in [(atom, pair.znp_document_id),
                                  *((req, pair.tu_document_id) for req in tu_items)]:
            for source in [*item.sources, *item.context_sources]:
                fragment = fragments_by_id.get(source.get("fragment_id"))
                quote = " ".join(str(source.get("text") or "").split()).casefold()
                if (fragment is None or fragment.document_id != document_id
                        or not quote or quote not in " ".join(fragment.text.split()).casefold()):
                    raise HTTPException(409, "Saved source no longer matches the document")
        points = PointContext(tu_items, fragments_by_id)
    client = DeepSeekClient(config=config) if llm_profile is not None else DeepSeekClient()
    model = CheckpointedDeepSeek(job_id, client, session_factory=session_factory)
    ai = (TrackedRequirementsLLM(model, max_calls=config.requirements_llm_max_calls)
          if llm_profile is not None else model)
    agent = ZnPFirstAgent(
        ai_client=ai, embedder=EmbeddingService(),
        grouped_matching=llm_profile is not None,
        promote_points=llm_profile is not None,
        compact_format=llm_profile is not None,
        conflict_first=llm_profile is not None,
        use_matching_tools=bool(llm_profile and llm_profile.get("use_tools")),
        use_targeted_tools=bool(llm_profile and llm_profile.get("use_targeted_tools")),
        evidence_version=(llm_profile or {}).get("evidence_version", 1),
    )
    if llm_profile is not None:
        agent.bind_source_document(pair.znp_document_id, fragments_by_id,
                                   tu_document_id=pair.tu_document_id)
    requirements_by_id = {item.id: item for item in tu_items}
    try:
        model.check_control()
        retriever = RequirementRetriever(
            tu_items, agent.embedder,
            batch_size=agent.batch_size, neighbor_window=2,
        )
        page = retriever.search(atom)
        selected = page["candidates"]
        context, selected_by_id = retriever.matching_context(selected, points) if points is not None else retriever.matching_context(selected)
        if llm_profile is not None and any(not requirements_by_id[rid].sources for rid in selected_by_id):
            raise HTTPException(409, "Selected TU requirement lacks saved source provenance; create a new comparison")
        accepted = []
        rejected: Counter[str] = Counter()
        proposal_count = 0
        if selected:
            model.check_control()
            if llm_profile is not None:
                rows = [(atom, selected, context)]
                if agent._group_fit_reason(rows):
                    raise HTTPException(422, "Recheck context exceeds configured budget")
                response = agent._judge_group(rows).get(atom.id)
            else:
                response = agent._judge(atom, selected, context)
            if not isinstance(response, dict) or not isinstance(response.get("links"), list):
                raise ValueError("DeepSeek returned an invalid matching payload")
            proposal_count = len(response["links"])
            for link in response["links"]:
                if not isinstance(link, dict):
                    rejected["invalid_shape"] += 1
                    continue
                rid = str(link.get("requirement_id") or "")
                candidate = selected_by_id.get(rid)
                if candidate is None:
                    rejected["unknown_requirement"] += 1
                    continue
                verified = agent._validated_link(
                    atom, requirements_by_id[rid], link,
                    candidate["similarity_score"], rejected,
                    fragments_by_id=fragments_by_id,
                    znp_document_id=pair.znp_document_id,
                )
                if verified is not None:
                    accepted.append({
                        "tu_requirement_id": rid,
                        "tu_clause_number": requirements_by_id[rid].clause_number,
                        "tu_text": requirements_by_id[rid].text,
                        "relation": verified["relation"],
                        "proposed_relation": verified["proposed_relation"],
                        "tu_quote": verified["tu_quote"],
                        "znp_quote": verified["quote"],
                        "reasoning": verified["reasoning"],
                        "confidence": verified["confidence"]
                            if verified["model_confidence_available"] else None,
                        "warnings": verified["warnings"],
                        **({"evidence_ranges": verified["evidence_ranges"]}
                           if "evidence_ranges" in verified else {}),
                    })
        result = {
            "atom_id": atom_id,
            "comparison_mode": llm_profile.get("mode") if llm_profile else None,
            "clause_number": atom.clause_number,
            "model_checked": bool(selected),
            "candidate_count": len(selected),
            "proposed_links": proposal_count,
            "validated_links": accepted,
            "rejected_links": dict(rejected),
            "notice": "Это повторная проверка только связей одного атома. "
                      "Она не пересчитывает покрытие ТУ, аудит противоречий и "
                      "не меняет опубликованный итог сверки.",
        }
        model.check_control()
        review = ComparisonAtomReview(
            run_id=run.id, job_id=job_id, atom_id=atom_id, result=result,
        )
        db.add(review)
        db.commit()
        db.refresh(review)
        return {"review_id": review.id, "run_id": run_id, "atom_id": atom_id}
    finally:
        model.close()
