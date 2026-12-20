"""Synthetic targeted tool benchmark. Runs the real dispatcher, not a document pipeline."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import time

from app.requirements.matching_tools import TARGETED_TOOLS, TargetedTools
from .metrics import latency_stats, _percent
from .tool_calls import validate_tool_calls

DATASET = Path(__file__).parent / "data" / "targeted_v2.json"
PROMPT = (
    "Сопоставь техническое условие и кандидатов. Используй инструменты, если "
    "нужно получить недостающие доказательства или проверить числа. "
    "Вызовы выполняются одним пакетом, atom_id только из первоначального списка. "
    "Ответ строго JSON: relation (supports, conflicts, partial, needs_review, no_link), "
    "atom_id и quote (дословная цитата кандидата; пустая строка и null atom_id для no_link/needs_review)."
)


def fixture(case):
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
        visible.append({"atom_id": key, "text": preview})
    return dispatcher, {"claim_id": oid, "claim": case["claim"], "candidates": visible}, literal


def _signature(name, arguments):
    return name, json.dumps(arguments, sort_keys=True, ensure_ascii=False)


def _gold(case, literal):
    relation = case["expected_relation"]
    return {"relation": relation,
            "atom_id": None if relation in {"no_link", "needs_review"} else case["atom_id"],
            "quote": "" if relation in {"no_link", "needs_review"} else literal}


def run_case(case, client=None):
    dispatcher, packet, literal = fixture(case)
    expected = Counter(_signature(c["name"], c["arguments"]) for c in case["acceptable_calls"])
    started = time.perf_counter()
    reports, answer, error = [], None, None
    requested = valid = matched = 0
    try:
        if client is None:
            calls = [{"id": str(i), "type": "function", "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])}} for i, c in enumerate(case["acceptable_calls"])]
            first = {"tool_calls": calls} if calls else {"content": json.dumps(_gold(case, literal))}
        else:
            first = client.complete_tool_selection(system_prompt=PROMPT, user_prompt=json.dumps(packet, ensure_ascii=False), tools=TARGETED_TOOLS)
        calls = first.get("tool_calls", [])
        batch = validate_tool_calls(calls)
        requested = batch.requested
        if batch.error:
            raise ValueError(batch.error)
        for call in batch.valid_calls:
            fn = call.get("function", {}) if isinstance(call, dict) else {}
            name, raw = fn.get("name"), fn.get("arguments")
            result = dispatcher.execute(name, raw)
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
            reports.append({"name": name, "success": ok, "correct": correct, "result": result})
        if calls:
            final = {**packet, "tool_results": reports}
            if client is None:
                answer = _gold(case, literal)
            else:
                # Do not expose gold labels or scoring fields to the provider.
                final["tool_results"] = [{"name": r["name"], "result": r["result"]} for r in reports]
                answer = client.complete_json(system_prompt=PROMPT, user_prompt=json.dumps(final, ensure_ascii=False))
        else:
            answer = json.loads(first["content"])
    except Exception as exc:
        error = type(exc).__name__
    elapsed = (time.perf_counter() - started) * 1000
    gold = _gold(case, literal)
    answer_ok = isinstance(answer, dict) and answer.get("relation") == gold["relation"] and answer.get("atom_id") == gold["atom_id"]
    if answer_ok:
        quote = answer.get("quote")
        answer_ok = (isinstance(quote, str) and quote.strip() == literal.strip()
                     and (case["claim_id"], case["atom_id"]) in dispatcher.selected) if gold["quote"] else quote == ""
    success = error is None and answer_ok and requested == matched == len(case["acceptable_calls"])
    return {"case_id": case["id"], "category": case["category"], "split": case["split"],
            "task_success": success, "answer_correct": answer_ok, "expected_relation": gold["relation"],
            "answer": answer, "error": error, "tool_reports": reports,
            "tool_calling": {"requested_calls": requested, "valid_calls": valid,
                             "successful_matching_calls": matched, "expected_calls": len(case["acceptable_calls"])},
            "latency_ms": round(elapsed, 3)}


def run_targeted(*, split="evaluation", client=None, dataset_path=DATASET, repeats=1, checkpoint=None):
    if repeats < 1:
        raise ValueError("repeats must be positive")
    raw = dataset_path.read_bytes()
    data = json.loads(raw)
    if data["version"] != 2 or data["contract"] != "targeted":
        raise ValueError("unsupported targeted dataset")
    cases = [c for c in data["cases"] if split == "all" or c["split"] == split]
    if not cases:
        raise ValueError("empty split")
    config = client.config if client is not None else None
    metadata = {"schema_version": 2, "dataset_id": "targeted-v2", "dataset_sha256": hashlib.sha256(raw).hexdigest(),
            "mode": "live" if client is not None else "reference", "split": split, "repeats": repeats,
            "model_config": {"model": config.deepseek_model, "thinking": config.deepseek_thinking,
                             "max_tokens": config.deepseek_max_tokens} if config else {"model": "scripted-reference"},
            }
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
            result = dict(run_case(case, client), repeat=i+1)
            if checkpoint:
                checkpoint.after(key, result)
            results.append(result)
    totals = {key: sum(r["tool_calling"][key] for r in results) for key in
              ("requested_calls", "valid_calls", "successful_matching_calls", "expected_calls")}
    passed = sum(r["task_success"] for r in results)
    return {**metadata, "case_count": len(results), "task_success": {"total": len(results), "passed": passed,
                                                         "percent": _percent(passed, len(results))},
            "tool_calling": {**totals,
                "correct_percent": _percent(totals["successful_matching_calls"], totals["requested_calls"]),
                "call_validity_percent": _percent(totals["valid_calls"], totals["requested_calls"]),
                "tool_accuracy_percent": _percent(totals["successful_matching_calls"], totals["expected_calls"])},
            "latency": {"scope": "end_to_end_live" if client is not None else "local_reference",
                        **latency_stats([r["latency_ms"] for r in results])},
            "cases": results}
