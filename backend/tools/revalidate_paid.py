"""Read-only local revalidation of a completed paid comparison.

Uses saved validated proposals and exact saved coverage replies from one
operation. Never sends a request, publishes a verdict or modifies a project.
This is a gate diagnostic, not a replay of a changed end-to-end search.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import select, text

from app.ai.deepseek import DeepSeekClient
from app.core.config import settings
from app.core.db import SessionLocal
from app.core import models as m
from app.requirements.analysis import prepare_tu_sources
from app.requirements.atomization import atomize_document
from app.requirements.checkpoints import request_fingerprint, validate_phase_reply
from app.requirements.coverage import (
    COVERAGE_PROMPT, TUObligation, build_obligations, coverage_payload,
    validate_coverage_response,
)
from app.requirements.schemas import TURequirement, ZNPClause
from app.requirements.znp_first import ZnPFirstAgent
from tools.token_audit import forbid_network


SOURCE_KEYS = ("fragment_id", "page", "start_offset", "end_offset", "text")
CONDITION_KEYS = ("comparison", "value", "unit", "context")


def ordered_record(value, keys):
    # JSONB sorts object keys. Reconstruct the original dataclass insertion
    # order before hashing the old prompt. Never use a fuzzy checkpoint match.
    return {key: value[key] for key in (*keys, *sorted(set(value) - set(keys)))
            if key in value}


def ordered_sources(sources):
    return [ordered_record(source, SOURCE_KEYS) for source in sources]


def original_obligation(row):
    return TUObligation(**{
        **row, "conditions": tuple(ordered_record(value, CONDITION_KEYS)
                                  for value in row["conditions"]),
    })


def exact_coverage_reply(requirement, obligation, evidence, checkpoints):
    key = request_fingerprint(
        COVERAGE_PROMPT,
        json.dumps(coverage_payload(requirement, obligation, evidence), ensure_ascii=False),
    )
    reply = checkpoints.get(key)
    if reply is not None:
        validate_phase_reply("coverage", reply)
    return reply


def source_key(text_value, sources):
    return (text_value, tuple(tuple(source.get(key) for key in SOURCE_KEYS)
                              for source in sources))


def refresh_warnings(old, fresh):
    if fresh is None:
        # Recovered or changed atom: never clear a warning by guessing.
        return old, "not_reconstructed"
    if source_key(old.text, old.sources) != source_key(
            fresh.text, [asdict(source) for source in fresh.sources]):
        return old, "source_changed"
    if old.context_sources != [asdict(source) for source in fresh.context_sources]:
        return old, "context_changed"
    return old.model_copy(update={"warnings": list(fresh.warnings)}), "same_context"


def literal_source(source, fragments, document_id):
    f = fragments.get(source.get("fragment_id"))
    lo, hi = source.get("start_offset"), source.get("end_offset")
    return (f is not None and f.document_id == document_id
            and type(lo) is int and type(hi) is int and 0 <= lo < hi <= len(f.text)
            and f.text[lo:hi] == source.get("text"))


def evidence_for(matches):
    return [entry for entry in matches
            if entry.get("relation") in {"supports", "partial"}
            and entry.get("scope_consistent", True)]


def report_run(db, job_id):
    job = db.get(m.OperationJob, job_id)
    if job is None or job.kind != "comparison" or job.status != "completed" \
            or job.params.get("test_mode"):
        raise ValueError("Select one completed full comparison operation")
    runs = (job.result or {}).get("runs") or []
    if len(runs) != 1 or job.params.get("pair_ids") != [runs[0]["pair_id"]]:
        raise ValueError("Diagnostic requires a completed single-pair operation")
    pair = db.get(m.ComparisonPair, runs[0]["pair_id"])
    run = db.get(m.ComparisonRun, runs[0]["run_id"])
    if pair is None or run is None or run.pair_id != pair.id or pair.project_id != job.project_id:
        raise ValueError("Saved comparison identity mismatch")
    snapshot = run.result
    trace = snapshot["trace_info"]
    if trace.get("atomization", {}).get("mode") != "structural_only":
        raise ValueError("This diagnostic requires structural-only atomization")
    tu_doc = db.get(m.Document, pair.tu_document_id)
    znp_doc = db.get(m.Document, pair.znp_document_id)
    if not tu_doc or not znp_doc:
        raise ValueError("Original documents no longer exist")
    fragments = {row.id: row for row in db.scalars(select(m.Fragment).where(
        m.Fragment.document_id.in_([tu_doc.id, znp_doc.id])
    )).all()}
    _, fresh_tu, _ = prepare_tu_sources(db, tu_doc)
    fresh_atoms = atomize_document(znp_doc, [
        row for row in fragments.values() if row.document_id == znp_doc.id
    ])
    fresh_znp = {source_key(atom.text, [asdict(s) for s in atom.sources]): atom
                 for atom in fresh_atoms}
    checkpoint_rows = db.scalars(select(m.ComparisonLLMCheckpoint).where(
        m.ComparisonLLMCheckpoint.job_id == job_id,
        m.ComparisonLLMCheckpoint.status == "succeeded",
    )).all()
    checkpoints = {row.fingerprint: row.response for row in checkpoint_rows
                   if row.phase == "coverage" and isinstance(row.response, dict)}
    old_atoms, new_atoms, atom_states = {}, {}, {}
    for value in trace["znp_atom_results"]:
        atom = ZNPClause(**{**value, "id": value["atom_id"],
                           "sources": ordered_sources(value["sources"]),
                           "context_sources": ordered_sources(value["context_sources"])})
        old_atoms[atom.id] = atom
        new_atoms[atom.id], atom_states[atom.id] = refresh_warnings(
            atom, fresh_znp.get(source_key(atom.text, atom.sources)))
    report = {
        "kind": "local_saved_response_gate_diagnostic",
        "paid_calls": 0, "job_id": job.id, "run_id": run.id, "pair_id": pair.id,
        "saved_checkpoints": len(checkpoint_rows),
        "saved_coverage_checkpoints": len(checkpoints),
        "original_stats": snapshot["stats"],
        "source_coverage": {side: {
            key: trace.get(side, {}).get(key) for key in
            ("unclassified_count", "remaining_unreviewed_count", "verdict_policy")}
            for side in ("tu_source_coverage", "source_coverage")},
        "atom_reconstruction": dict(Counter(atom_states.values())),
        "limitations": [
            "Only saved validated proposals are rechecked; rejected proposals and retrieval are not replayed.",
            "Coverage model flags come only from an exact old checkpoint fingerprint.",
            "Changed source/context is not certified by an old model response.",
            "Local coverage is not a final verdict: new contradiction checks and source completeness remain mandatory.",
            "No new result is saved to the database.",
        ],
        "requirements": [],
    }
    totals = Counter()
    for item in snapshot["checked_requirements"]:
        original = item["requirement"]
        old = TURequirement(**{**original,
                               "sources": ordered_sources(original["sources"]),
                               "context_sources": ordered_sources(original["context_sources"])})
        new, state = refresh_warnings(old, fresh_tu.get((old.clause_number, old.text)))
        details = item["validation_details"]
        matches = [dict(entry, context_sources=ordered_sources(entry.get("context_sources", [])))
                   for entry in details.get("matches", []) if "link_id" in entry]
        old_evidence = evidence_for(matches)
        current_matches = []
        output = {"clause_number": old.clause_number, "requirement_id": old.id,
                  "source_state": state, "old_warnings": old.warnings,
                  "new_warnings": new.warnings, "links": [], "coverage": []}
        for entry in matches:
            aid = entry["atom_id"]
            atom = new_atoms.get(aid)
            result = None
            if atom is not None and old.sources and atom.sources and all(
                    literal_source(source, fragments, doc_id)
                    for sources, doc_id in (
                        (old.sources + old.context_sources, tu_doc.id),
                        (atom.sources + atom.context_sources, znp_doc.id))
                    for source in sources):
                result = ZnPFirstAgent._validated_link(
                    atom, new, {
                        "relation": entry.get("proposed_relation"),
                        "confidence": entry.get("confidence") if entry.get("model_confidence_available") else None,
                        "tu_quote": entry["tu_quote"], "znp_quote": entry["quote"],
                        "reasoning": entry.get("reasoning"),
                    }, entry.get("search_score", 0), fragments_by_id=fragments,
                    znp_document_id=znp_doc.id)
            totals["links_rechecked"] += 1
            old_safe = bool(entry.get("param_check", {}).get("supports_safe"))
            row = {"link_id": entry["link_id"], "atom_id": aid,
                   "atom_state": atom_states.get(aid, "missing"),
                   "proposed_relation": entry.get("proposed_relation"),
                   "old_relation": entry["relation"], "old_numeric_safe": old_safe,
                   "new_relation": result["relation"] if result else "rejected",
                   "new_numeric_safe": result["param_check"]["supports_safe"] if result else False,
                   "new_warnings": result["warnings"] if result else [],
                   "mismatch_types": result["param_check"]["mismatch_types"] if result else []}
            if result:
                current_matches.append(result)
                if result["param_check"]["supports_safe"] and not old_safe:
                    totals["numeric_improved"] += 1
                if old_safe and not result["param_check"]["supports_safe"]:
                    totals["numeric_now_blocked"] += 1
                if result["relation"] == "supports":
                    totals["local_supports"] += 1
            else:
                totals["links_rejected_now"] += 1
            output["links"].append(row)
        current_evidence = evidence_for(current_matches)
        new_obligations = {obligation.id: obligation for obligation in build_obligations(new)}
        for saved in details.get("obligations", []):
            obligation = original_obligation(saved)
            new_obligation = new_obligations.get(obligation.id)
            totals["obligations"] += 1
            answer = exact_coverage_reply(old, obligation, old_evidence, checkpoints)
            row = {"obligation_id": obligation.id, "exact_checkpoint": answer is not None,
                   "status": "not_revalidated"}
            if answer is None:
                totals["coverage_checkpoint_missing"] += 1
            else:
                totals["coverage_checkpoint_exact"] += 1
                row.update(model_covered=answer["covered"],
                           model_object_consistent=answer["object_consistent"],
                           evidence_ids=answer["evidence_ids"])
                if answer["covered"] and answer["object_consistent"]:
                    totals["model_positive_obligations"] += 1
                # A changed context cannot be retrospectively certified.
                # A missing reconstruction also remains conservative.
                context_changed = state != "same_context" or any(
                    atom_states.get(entry["atom_id"]) != "same_context"
                    for entry in old_evidence
                    if entry["link_id"] in answer["evidence_ids"]
                )
                if context_changed or new_obligation is None:
                    row["status"] = "source_context_changed_or_unverified"
                    totals["coverage_context_unverified"] += 1
                else:
                    checked = validate_coverage_response(
                        new, new_obligation, current_evidence, answer)
                    row["status"] = checked["status"]
                    for key in ("selected_blocking_warnings", "obligation_scope_uncertain"):
                        row[key] = checked.get(key)
                    row["numeric_safe"] = checked.get("obligation_param_check", {}).get("supports_safe")
                    if checked["status"] == "fulfilled":
                        totals["local_obligations_covered"] += 1
            output["coverage"].append(row)
        if output["coverage"] and all(row["status"] == "fulfilled" for row in output["coverage"]):
            totals["locally_covered_requirements"] += 1
        report["requirements"].append(output)
    report["totals"] = dict(totals)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    settings.embedding_enabled = False
    # No provider object is instantiated. Explicit guards catch future changes.
    with patch("httpx.Client.send", forbid_network), \
         patch("httpx.AsyncClient.send", forbid_network), \
         patch.object(DeepSeekClient, "complete", forbid_network), \
         patch.object(DeepSeekClient, "complete_json", forbid_network), \
         SessionLocal() as db:
        if db.get_bind().dialect.name == "postgresql":
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        result = report_run(db, args.job)
        db.rollback()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["totals"], ensure_ascii=False))
    print("Report written:", args.out)


if __name__ == "__main__":
    main()
