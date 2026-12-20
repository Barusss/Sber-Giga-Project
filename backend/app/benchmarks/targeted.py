"""Synthetic targeted tool benchmark. Runs the real dispatcher, not a document pipeline."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import time

from app.requirements.matching_tools import TARGETED_TOOLS, TARGETED_SELECTION_PROMPT, TARGETED_EVIDENCE_RULES, TARGETED_FINAL_PROMPT, TargetedTools, targeted_selection_status, targeted_recovery_calls, MAX_TOOL_CALLS, validate_targeted_selection, redundant_targeted_call
from .metrics import latency_stats, _percent
from .tool_calls import validate_tool_calls

DATASET = Path(__file__).parent / "data" / "targeted_v2.json"
EXPANDED_DATASET = DATASET.with_name("targeted_v3.json")
PROMPT = (
    "Сопоставь техническое условие и кандидатов. "
    "Ответ строго JSON: relation (supports, conflicts, partial, needs_review, no_link), "
    "atom_id и quote (дословная цитата кандидата; пустая строка и null atom_id для no_link/needs_review)."
) + TARGETED_EVIDENCE_RULES


def fixture(case):
    if "sources" in case:
        oid = case["claim_id"]
        atoms = {row["atom_id"]: SimpleNamespace(text=row["text"], context_sources=[])
                 for row in case["sources"]}
        ranked = [{"clause_id": aid, "obligation_ids": [oid]} for aid in atoms]
        initial = ranked[:case["initial_count"]]
        dispatcher = TargetedTools(ranked, atoms, {oid: case["claim"]}, initial)
        visible = [{"atom_id": row["atom_id"], "text": row.get("preview", row["text"]),
                    "text_kind": "preview_only" if "preview" in row else "source"}
                   for row in case["sources"][:case["initial_count"]]]
        packet = {"claim_id": oid, "claim": case["claim"], "candidates": visible,
                  "more_candidate_claim_ids": dispatcher.more_candidate_claim_ids()}
        if case.get("task_instruction"):
            packet["task_instruction"] = case["task_instruction"]
        return dispatcher, packet, None
    oid, aid = case["claim_id"], case["atom_id"]
    category = case["category"]
    evidence = case["tool_only_evidence"]
    literal = evidence.get("search_claim_evidence", evidence.get("get_candidate_context",
                evidence.get("verify_params", case["visible"])))
    distractors = [aid + "-initial", aid + "-other"]
    search = "search_claim_evidence" in evidence
    ids = [*distractors, aid] if search else [aid, *distractors]
    atoms = {key: SimpleNamespace(text="Служебное примечание.", context_sources=[]) for key in ids}
    atoms[aid].text = literal
    if category == "sequence":
        atoms[distractors[0]].text = "Предварительная запись. " + case["claim"]
    ranked = [{"clause_id": key, "obligation_ids": [oid]} for key in ids]
    initial = ranked[:2]
    dispatcher = TargetedTools(ranked, atoms, {oid: case["claim"]}, initial)
    visible = []
    for row in initial:
        key = row["clause_id"]
        preview = atoms[key].text
        if key == aid and category in {"context", "objects", "numeric"}:
            preview = case["visible"]
        visible.append({"atom_id": key, "text": preview,
                        "text_kind": "preview_only" if preview != atoms[key].text else "source"})
    return dispatcher, {"claim_id": oid, "claim": case["claim"], "candidates": visible,
                        "more_candidate_claim_ids": dispatcher.more_candidate_claim_ids()}, literal


def _signature(name, arguments):
    return name, json.dumps(arguments, sort_keys=True, ensure_ascii=False)


def _gold(case, literal):
    if "expected_answers" in case:
        return {key: case["expected_answers"][0][key] for key in ("relation", "atom_id", "quote")}
    relation = case["expected_relation"]
    return {"relation": relation,
            "atom_id": None if relation in {"no_link", "needs_review"} else case["atom_id"],
            "quote": "" if relation in {"no_link", "needs_review"} else literal}


def score_answer(case, literal, packet, reports, answer):
    """Same answer criterion for both modes; only actually disclosed sources count."""
    if "expected_answers" in case:
        if not isinstance(answer, dict) or not {"relation", "atom_id", "quote"} <= answer.keys():
            return False
        disclosed = disclosed_candidates(packet, reports)
        for gold in case["expected_answers"]:
            if (answer["relation"] != gold["relation"] or answer["atom_id"] != gold["atom_id"]
                    or not set(gold["disclose"]) <= disclosed.keys()):
                continue
            quote = answer["quote"]
            if not gold["quote"]:
                if quote == "":
                    return True
            elif (isinstance(quote, str) and gold["quote"] in quote.strip()
                  and quote.strip() in disclosed.get(gold["atom_id"], "")):
                return True
        return False
    gold = _gold(case, literal)
    if not isinstance(answer, dict) or not {"relation", "atom_id", "quote"} <= answer.keys():
        return False
    if answer["relation"] != gold["relation"] or answer["atom_id"] != gold["atom_id"]:
        return False
    if not gold["quote"]:
        return answer["quote"] == ""
    quote = answer["quote"]
    if not isinstance(quote, str) or quote.strip() != literal.strip():
        return False
    return quote.strip() in disclosed_candidates(packet, reports).get(gold["atom_id"], "")


def disclosed_candidates(packet, reports):
    """Sources actually returned to the model, not the hidden fixture."""
    disclosed = {row["atom_id"]: row["text"] for row in packet["candidates"] if row.get("text_kind") != "preview_only"}
    for report in reports:
        if not report.get("success"):
            continue
        result = report["result"]
        if result.get("claim_id") != packet["claim_id"]:
            continue
        if report["name"] == "get_candidate_context":
            disclosed[result["atom_id"]] = result["text"]
        elif report["name"] == "search_claim_evidence":
            disclosed.update({row["atom_id"]: row["text"] for row in result["candidates"]})
    return disclosed


def _plan_counts(plan, reports):
    remaining = Counter(_signature(c["name"], c["arguments"]) for c in plan)
    names = Counter(c["name"] for c in plan)
    selected = matched = assisted = 0
    flags = [False] * len(reports)
    # Native calls receive first credit; assisted calls cannot claim it twice.
    for origin in ("model", "orchestrator"):
        for i, report in enumerate(reports):
            if report["origin"] != origin:
                continue
            name = report["name"]
            if origin == "model" and names[name]:
                selected += 1
                names[name] -= 1
            if not report["success"]:
                continue
            try:
                sig = _signature(name, json.loads(report["arguments"]))
            except (TypeError, ValueError):
                continue
            if remaining[sig]:
                remaining[sig] -= 1
                flags[i] = True
                matched += origin == "model"
                assisted += origin == "orchestrator"
    return matched, assisted, selected, flags


def run_case(case, client=None, *, tools_enabled=True, reference_plan=0, reference_answer=0):
    dispatcher, packet, literal = fixture(case)
    expanded = "acceptable_plans" in case
    plans = case["acceptable_plans"] if expanded else [case["acceptable_calls"]]
    primary = plans[reference_plan]
    expected = Counter(_signature(c["name"], c["arguments"]) for c in primary)
    expected_names = Counter(c["name"] for c in primary)
    if not tools_enabled:
        expected.clear()
        expected_names.clear()
    started = time.perf_counter()
    reports, answer, error = [], None, None
    requested = valid = matched = selected = executed = wrapper_valid = 0
    auto_requested = auto_valid = auto_matched = skipped_native = 0
    selection_status = "not_applicable" if not tools_enabled else "not_received"
    try:
        if not tools_enabled:
            if client is None:
                raise ValueError("without-tools requires a live or test client")
            answer = client.complete_json(system_prompt=PROMPT, user_prompt=json.dumps(packet, ensure_ascii=False))
            first = {"content": json.dumps(answer)}
        elif client is None:
            calls = [{"id": str(i), "type": "function", "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])}} for i, c in enumerate(primary)]
            first = {"tool_calls": calls} if calls else {"content": json.dumps(_gold(case, literal))}
        else:
            first = client.complete_tool_selection(system_prompt=TARGETED_SELECTION_PROMPT, user_prompt=json.dumps(packet, ensure_ascii=False), tools=TARGETED_TOOLS)
        calls = first.get("tool_calls", [])
        batch = validate_tool_calls(calls)
        requested = batch.requested
        wrapper_valid = batch.valid_count
        if batch.error:
            selection_status = "invalid_calls"
            raise ValueError(batch.error)
        if tools_enabled:
            selection_status = targeted_selection_status(first) if client is not None else "scripted_reference"
            if client is not None:
                validate_targeted_selection(first)
        for call in batch.valid_calls:
            fn = call.get("function", {}) if isinstance(call, dict) else {}
            name, raw = fn.get("name"), fn.get("arguments")
            if expected_names[name] > 0:
                selected += 1
                expected_names[name] -= 1
            reason = redundant_targeted_call(packet, dispatcher, name, raw) if client is not None else None
            if reason:
                skipped_native += 1
                reports.append({"name": name, "success": False, "correct": False,
                                "result": {"error": "redundant_call_skipped"}, "origin": "model",
                                "arguments": raw, "skipped": True, "reason": reason})
                continue
            result = dispatcher.execute(name, raw)
            executed += 1
            ok = "error" not in result
            valid += int(ok)
            try:
                sig = _signature(name, json.loads(raw))
                correct = ok and expected[sig] > 0
            except (TypeError, ValueError):
                correct = False
            if correct:
                expected[sig] -= 1
                matched += 1
            reports.append({"name": name, "success": ok, "correct": correct, "result": result, "origin": "model", "arguments": raw})
        if tools_enabled and client is not None:
            for call in targeted_recovery_calls(packet, dispatcher, reports, MAX_TOOL_CALLS - executed):
                name, raw = call["name"], call["arguments"]
                result = dispatcher.execute(name, raw, local=True)
                ok = "error" not in result
                sig = _signature(name, json.loads(raw))
                correct = ok and expected[sig] > 0
                auto_requested += 1
                auto_valid += int(ok)
                auto_matched += int(correct)
                if correct:
                    expected[sig] -= 1
                reports.append({"name": name, "success": ok, "correct": correct, "result": result,
                                "origin": "orchestrator", "reason": call["reason"], "arguments": raw})
        if tools_enabled:
            final = {**packet, "tool_results": reports}
            if client is None:
                answer = ({key: case["expected_answers"][reference_answer][key]
                           for key in ("relation", "atom_id", "quote")}
                          if expanded else _gold(case, literal))
            else:
                # Do not expose gold labels or scoring fields to the provider.
                final["tool_results"] = [{"name": r["name"], "result": r["result"]} for r in reports if not r.get("skipped")]
                disclosed = disclosed_candidates(packet, reports)
                final["candidates"] = [
                    {"atom_id": aid, "text": value, "text_kind": "source"}
                    for aid, value in disclosed.items()
                ] + [row for row in packet["candidates"] if row["atom_id"] not in disclosed]
                answer = client.complete_json(system_prompt=PROMPT + TARGETED_FINAL_PROMPT, user_prompt=json.dumps(final, ensure_ascii=False))
        else:
            answer = json.loads(first["content"])
    except Exception as exc:
        error = type(exc).__name__
    elapsed = (time.perf_counter() - started) * 1000
    answer_ok = error is None and score_answer(case, literal, packet, reports, answer)
    expected_count = len(primary) if tools_enabled else 0
    if expanded and tools_enabled:
        # A complete acceptable plan is the unit of credit, not the union of
        # alternative calls. Score after execution, never steer with gold.
        choices = [(plan, _plan_counts(plan, reports)) for plan in plans]
        chosen, (matched, auto_matched, selected, flags) = max(
            choices, key=lambda item: (item[1][0] + item[1][1], item[1][0],
                                       item[1][2], -len(item[0])))
        expected_count = len(chosen)
        for report, correct in zip(reports, flags):
            report["correct"] = correct
    strict = answer_ok and requested == matched == expected_count if tools_enabled else None
    return {"case_id": case["id"], "category": case["category"], "split": case["split"],
            "task_success": answer_ok, "strict_task_success": strict,
            "answer_correct": answer_ok, "expected_relation": _gold(case, literal)["relation"],
            **({"family": case["family"], "domain": case["domain"]} if expanded else {}),
            "answer": answer, "error": error, "tool_reports": reports, "selection_status": selection_status,
            "tool_calling": {"requested_calls": requested, "valid_calls": valid, "wrapper_valid_calls": wrapper_valid,
                             "selected_name_calls": selected, "executed_calls": executed,
                             "successful_matching_calls": matched, "expected_calls": expected_count,
                             "native_skipped_calls": skipped_native,
                             "orchestrator_calls": auto_requested, "orchestrator_valid_calls": auto_valid,
                             "orchestrator_matching_calls": auto_matched},
            "latency_ms": round(elapsed, 3)}


def run_targeted(*, split="evaluation", client=None, dataset_path=DATASET, repeats=1, checkpoint=None, tools_enabled=True):
    if not tools_enabled and client is None:
        raise ValueError("without-tools requires a client")
    if repeats < 1:
        raise ValueError("repeats must be positive")
    raw = dataset_path.read_bytes()
    data = json.loads(raw)
    if data["version"] not in (2, 3) or data["contract"] != "targeted":
        raise ValueError("unsupported targeted dataset")
    expanded = data["version"] == 3
    if expanded:
        from .targeted_corpus import validate_corpus
        validate_corpus(data)
    cases = [c for c in data["cases"] if split == "all" or c["split"] == split]
    if not cases:
        raise ValueError("empty split")
    config = client.config if client is not None else None
    metadata = {"schema_version": 3, "task_success_basis": "grounded_exact_answer_v3", "dataset_id": "targeted-v2", "dataset_sha256": hashlib.sha256(raw).hexdigest(),
            "mode": "live" if client is not None else "reference", "split": split, "repeats": repeats,
            "execution_protocol": "targeted_selection_then_final_with_gap_routing_v3",
            "model_config": {"model": config.deepseek_model, "thinking": config.deepseek_thinking,
                             "max_tokens": config.deepseek_max_tokens, "tools": tools_enabled} if config else {"model": "scripted-reference"},
            }
    if expanded:
        metadata.update(schema_version=4, task_success_basis="grounded_alternatives_v4",
                        dataset_id="targeted-v3",
                        execution_protocol="targeted_selection_then_final_with_gap_routing_v4")
    if checkpoint is not None:
        checkpoint.initialize(metadata)
    results = []
    for i in range(repeats):
        for case in cases:
            key = f"{i+1}:{case['id']}"
            prior = checkpoint.before(key) if checkpoint else None
            if prior is not None:
                results.append(prior)
                continue
            result = dict(run_case(case, client, tools_enabled=tools_enabled), repeat=i+1)
            if checkpoint:
                checkpoint.after(key, result)
            results.append(result)
    totals = {key: sum(r["tool_calling"][key] for r in results) for key in
              ("requested_calls", "valid_calls", "wrapper_valid_calls", "selected_name_calls", "executed_calls", "successful_matching_calls", "expected_calls",
               "native_skipped_calls", "orchestrator_calls", "orchestrator_valid_calls", "orchestrator_matching_calls")}
    passed = sum(r["task_success"] for r in results)
    strict_passed = sum(r["strict_task_success"] is True for r in results)
    supplemental = {}
    if expanded:
        from .targeted_corpus import numerical_diagnostics
        supplemental["numeric_verifier_diagnostics"] = numerical_diagnostics(results)
        supplemental["breakdowns"] = {}
        for field in ("domain", "category"):
            groups = {}
            for row in results:
                counts = groups.setdefault(row[field], {"total": 0, "passed": 0})
                counts["total"] += 1
                counts["passed"] += int(row["task_success"])
            supplemental["breakdowns"][field] = {
                name: {**counts, "percent": _percent(counts["passed"], counts["total"])}
                for name, counts in groups.items()}
    return {**metadata, **supplemental, "strict_task_success": ({"total": len(results), "passed": strict_passed, "percent": _percent(strict_passed, len(results))} if tools_enabled else None), "case_count": len(results), "task_success": {"total": len(results), "passed": passed,
                                                         "percent": _percent(passed, len(results))},
            "selection_outcomes": dict(Counter(r["selection_status"] for r in results)),
            "native_skipped_reasons": dict(Counter(report["reason"] for r in results
                for report in r["tool_reports"] if report.get("skipped"))),
            "orchestrator_reasons": dict(Counter(report["reason"] for r in results
                for report in r["tool_reports"] if report.get("origin") == "orchestrator")),
            "tool_calling": {**totals,
                "argument_accuracy_percent": _percent(totals["successful_matching_calls"], totals["selected_name_calls"]),
                "selection_accuracy_percent": _percent(totals["selected_name_calls"], totals["requested_calls"]),
                "unnecessary_call_percent": _percent(totals["requested_calls"]-totals["selected_name_calls"], totals["requested_calls"]),
                "execution_success_percent": _percent(totals["valid_calls"], totals["executed_calls"]),
                "correct_percent": _percent(totals["successful_matching_calls"], totals["requested_calls"]),
                "call_validity_percent": _percent(totals["wrapper_valid_calls"], totals["requested_calls"]),
                "tool_accuracy_percent": _percent(totals["successful_matching_calls"], totals["expected_calls"]),
                "orchestrator_correct_percent": _percent(totals["orchestrator_matching_calls"], totals["orchestrator_calls"]),
                "assisted_expected_call_recall_percent": _percent(
                    totals["successful_matching_calls"] + totals["orchestrator_matching_calls"], totals["expected_calls"])},
            "latency": {"scope": "end_to_end_live" if client is not None else "local_reference",
                        **latency_stats([r["latency_ms"] for r in results])},
            "cases": results}
