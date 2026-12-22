"""Regression checks for batched TU->ZnP fallback and truthful diagnostics."""
import json

from app.ai.deepseek import DeepSeekResponseError
from app.ai.embeddings import EmbeddingService
from app.requirements.llm_tracking import TrackedRequirementsLLM
from app.requirements.schemas import RequirementCategory, TURequirement, ZNPClause
from app.requirements.znp_first import ZnPFirstAgent


def requirement(index):
    text = f"{index}. Для КЛ-1 предусмотреть напряжение 10 кВ."
    return TURequirement(
        id=f"tu{index}", clause_number=str(index),
        category=RequirementCategory.voltage, text=text,
        fragment_id=f"t{index}", fragment_text=text,
        sources=[{"fragment_id": f"t{index}", "text": text, "page": 1}],
    )


def atom(index):
    text = f"2.{index}. Для КЛ-1 предусмотреть напряжение 10 кВ."
    return ZNPClause(
        id=f"a{index}", clause_number=f"2.{index}", text=text,
        fragment_id=f"z{index}", fragment_text=text,
        sources=[{"fragment_id": f"z{index}", "text": text, "page": 2}],
    )


class NoLinks:
    def __init__(self):
        self.phases = []

    def complete_json(self, *, system_prompt, user_prompt):
        payload = json.loads(user_prompt)
        self.phases.append(payload.get("phase", "primary"))
        if "znp_candidates" in payload:
            assert payload["tu_requirement"]["id"].startswith("tu")
            assert len(payload["znp_candidates"]) > 1
            return {"links": []}
        if "obligation" in payload:
            return {
                "covered": False, "object_consistent": False,
                "evidence_ids": [], "reasoning": "Нет связей",
            }
        if "candidates" in payload and "requirement" in payload:
            return {"conflicts": [], "uncertain_ids": []}
        return {"links": [], "search_more": False}


def test_targeted_one_batch_per_tu_not_one_request_per_pair():
    model = NoLinks()
    ledger = TrackedRequirementsLLM(model, max_calls=50, targeted_limit=10)
    agent = ZnPFirstAgent(
        ai_client=ledger, embedder=EmbeddingService(enabled=False),
        batch_size=3, max_batches=1,
    )
    result = agent.verify_all([requirement(1)], [atom(i) for i in range(1, 5)])
    assert ledger.trace()["attempted_by_phase"]["targeted"] == 1
    assert model.phases.count("targeted") == 1
    details = result.checked_requirements[0].validation_details
    assert details["targeted_diagnostics"]["checked"] is True
    assert details["targeted_diagnostics"]["candidates"] > 1
    assert details["primary_candidate_evaluations"] > 0
    assert result.checked_requirements[0].status.value == "needs_review"


def test_targeted_limit_keeps_remaining_tu_needing_review():
    model = NoLinks()
    ledger = TrackedRequirementsLLM(model, max_calls=50, targeted_limit=1)
    agent = ZnPFirstAgent(
        ai_client=ledger, embedder=EmbeddingService(enabled=False),
        batch_size=3, max_batches=1,
    )
    result = agent.verify_all(
        [requirement(1), requirement(2)], [atom(i) for i in range(1, 5)]
    )
    assert ledger.trace()["attempted_by_phase"]["targeted"] == 1
    assert result.trace_info["targeted_limit_reached"] is True
    second = result.checked_requirements[1]
    assert second.validation_details["targeted_diagnostics"]["skip_reason"] == "limit"
    assert second.status.value == "needs_review"


def test_batched_targeted_phase_is_accounted_for_in_its_own_budget():
    model = NoLinks()
    ledger = TrackedRequirementsLLM(model, max_calls=3, targeted_limit=0)
    response = '{"phase":"targeted","tu_requirement":{"id":"x"},"znp_candidates":[]}'
    assert TrackedRequirementsLLM.phase(response) == "targeted"
    assert ledger.phase_exhausted("targeted") is True


class TruncateLarge(NoLinks):
    def complete_json(self, *, system_prompt, user_prompt):
        payload = json.loads(user_prompt)
        candidates = payload.get("znp_candidates")
        if candidates is not None:
            if len(candidates) > 2:
                raise DeepSeekResponseError(
                    "DeepSeek response was truncated; increase DEEPSEEK_MAX_TOKENS."
                )
            return {"links": []}
        return super().complete_json(
            system_prompt=system_prompt, user_prompt=user_prompt,
        )


def test_truncated_targeted_batch_retries_with_smaller_batches():
    ledger = TrackedRequirementsLLM(TruncateLarge(), max_calls=50, targeted_limit=10)
    agent = ZnPFirstAgent(
        ai_client=ledger, embedder=EmbeddingService(enabled=False),
        batch_size=3, max_batches=1,
    )
    result = agent.verify_all([requirement(1)], [atom(i) for i in range(1, 5)])
    details = result.checked_requirements[0].validation_details["targeted_diagnostics"]
    assert ledger.trace()["attempted_by_phase"]["targeted"] == 3
    assert ledger.trace()["responses_by_phase"]["targeted"] == 2
    assert details["checked"] is True
    assert details["checked_candidates"] == 4
    assert details["unchecked_candidates"] == 0
    assert details["truncated_responses"] == 1
    assert result.trace_info["targeted_truncated_responses"] == 1
    assert result.trace_info["model_failure_kind"] is None
    assert result.trace_info["degraded"] is False


class TruncateOne(NoLinks):
    def complete_json(self, *, system_prompt, user_prompt):
        payload = json.loads(user_prompt)
        candidates = payload.get("znp_candidates")
        if candidates is not None:
            if len(candidates) > 2 or any(
                row["atom_id"] == "a1" for row in candidates
            ):
                raise DeepSeekResponseError(
                    "DeepSeek response was truncated; increase DEEPSEEK_MAX_TOKENS."
                )
            return {"links": []}
        return super().complete_json(
            system_prompt=system_prompt, user_prompt=user_prompt,
        )


def test_single_candidate_truncation_is_incomplete_not_a_global_failure():
    ledger = TrackedRequirementsLLM(TruncateOne(), max_calls=50, targeted_limit=15)
    agent = ZnPFirstAgent(
        ai_client=ledger, embedder=EmbeddingService(enabled=False),
        batch_size=3, max_batches=1,
    )
    result = agent.verify_all([requirement(1)], [atom(i) for i in range(1, 5)])
    item = result.checked_requirements[0]
    details = item.validation_details["targeted_diagnostics"]
    assert details["checked"] is False
    assert details["checked_candidates"] == 3
    assert details["unchecked_candidates"] == 1
    assert details["skip_reason"] == "truncated"
    assert result.trace_info["targeted_incomplete_requirements"] == 1
    assert result.trace_info["model_failure_kind"] is None
    assert result.trace_info["degraded"] is True
    failed_atom = next(row for row in result.trace_info["znp_atom_results"]
                       if row["atom_id"] == "a1")
    assert failed_atom["outcome"] == "invalid_response"
    assert "truncated" in failed_atom["error"]
    assert item.status.value == "needs_review"


def test_truncated_split_respects_targeted_phase_limit():
    ledger = TrackedRequirementsLLM(TruncateLarge(), max_calls=50, targeted_limit=1)
    agent = ZnPFirstAgent(
        ai_client=ledger, embedder=EmbeddingService(enabled=False),
        batch_size=3, max_batches=1,
    )
    result = agent.verify_all([requirement(1)], [atom(i) for i in range(1, 5)])
    details = result.checked_requirements[0].validation_details["targeted_diagnostics"]
    assert ledger.trace()["attempted_by_phase"]["targeted"] == 1
    assert details["checked"] is False
    assert details["unchecked_candidates"] == 4
    assert details["skip_reason"] == "limit"
    assert result.trace_info["targeted_limit_reached"] is True
    assert result.trace_info["degraded"] is True


class InvalidResponse(NoLinks):
    def complete_json(self, *, system_prompt, user_prompt):
        payload = json.loads(user_prompt)
        if "znp_candidates" in payload:
            raise DeepSeekResponseError("DeepSeek returned invalid JSON.")
        return super().complete_json(
            system_prompt=system_prompt, user_prompt=user_prompt,
        )


def test_non_truncation_response_error_stays_fatal():
    ledger = TrackedRequirementsLLM(InvalidResponse(), max_calls=50)
    agent = ZnPFirstAgent(
        ai_client=ledger, embedder=EmbeddingService(enabled=False),
        batch_size=3, max_batches=1,
    )
    result = agent.verify_all([requirement(1)], [atom(i) for i in range(1, 5)])
    assert result.trace_info["model_failure_kind"] == "DeepSeekResponseError"
    assert "invalid JSON" in result.trace_info["model_failure_reason"]


def test_gap_ranking_reserves_space_for_later_obligations():
    from app.requirements.retrieval import diversify_gap_candidates
    rankings = [[{"clause_id": str(i)} for i in range(10)],
                [{"clause_id": "later"}, {"clause_id": "0"}]]
    result = diversify_gap_candidates(rankings, 3)
    assert [row["clause_id"] for row in result] == ["0", "later", "1"]


def test_targeted_revisits_atom_for_another_obligation():
    from app.requirements.coverage import build_obligations
    text = "Для установки предусмотреть:\n- мощность 150 кВт;\n- напряжение 10 кВ."
    tu = TURequirement(id="tu1", clause_number="1", category=RequirementCategory.power,
                       text=text, fragment_id="t1", fragment_text=text,
                       sources=[{"fragment_id": "t1", "text": text, "page": 1}])
    zntext = "Мощность 150 кВт. Напряжение 10 кВ."
    zn = ZNPClause(id="a1", clause_number="2", text=zntext,
                   fragment_id="z1", fragment_text=zntext,
                   sources=[{"fragment_id": "z1", "text": zntext, "page": 2}])
    first, second = build_obligations(tu)
    class SplitAI:
        def complete_json(self, *, system_prompt, user_prompt):
            payload = json.loads(user_prompt)
            if "znp_candidates" in payload:
                assert payload["obligations"] == [{"id": second.id, "text": second.text, "scope": second.scope}]
                assert payload["znp_candidates"][0]["obligation_ids"] == [second.id]
                return {"links": [{"atom_id": zn.id, "obligation_id": second.id,
                                   "tu_quote": second.text, "znp_quote": "Напряжение 10 кВ.",
                                   "relation": "supports", "confidence": .95}]}
            if "obligation" in payload:
                ob = payload["obligation"]
                evidence = [e["link_id"] for e in payload["evidence"]
                            if e["tu_quote"] == ob["text"]]
                return {"covered": bool(evidence), "object_consistent": True,
                        "evidence_ids": evidence, "reasoning": "Проверено"}
            if "candidates" in payload:
                return {"conflicts": [], "uncertain_ids": []}
            return {"links": [{"requirement_id": tu.id, "tu_quote": first.text,
                               "znp_quote": "Мощность 150 кВт.", "relation": "supports",
                               "confidence": .95}], "search_more": False}
    result = ZnPFirstAgent(ai_client=SplitAI(), embedder=EmbeddingService(enabled=False),
                           review_conditions=False).verify_all([tu], [zn])
    details = result.checked_requirements[0].validation_details
    assert {m["tu_quote"] for m in details["matches"]} == {first.text, second.text}
    assert [row["status"] for row in details["obligation_coverage"]] == ["fulfilled", "fulfilled"]


def test_targeted_payload_contains_only_planned_pairs():
    from app.requirements.retrieval import diversify_gap_candidates
    rankings = [[{"clause_id": str(i)} for i in range(12)] for _ in range(22)]
    assert len(diversify_gap_candidates(rankings, 12)) == 12


def test_twenty_two_distinct_top_candidates_are_scheduled():
    from app.requirements.retrieval import targeted_shortlist
    rankings = {str(i): [{"clause_id": str(i), "similarity_score": 1.0}] for i in range(22)}
    selected = targeted_shortlist(rankings)
    batches = ZnPFirstAgent(ai_client=NoLinks())._targeted_batches(selected)
    assert [len(batch) for batch in batches] == [12, 10]
    assert {oid for batch in batches for row in batch for oid in row["obligation_ids"]} == set(rankings)


def test_compound_targeted_missing_pair_is_unreviewed():
    batch = [{"clause_id": "a", "obligation_ids": ["one", "two"]}]
    assert ZnPFirstAgent._targeted_pair_results(batch, {"links": [], "no_links": [
        {"atom_id": "a", "obligation_id": "one"}]}) == {("one", "a")}
    assert not ZnPFirstAgent._targeted_pair_results(batch, {"links": []})


def test_targeted_shortlist_has_six_per_gap_without_global_quota():
    from app.requirements.retrieval import targeted_shortlist
    rankings = {oid: [{"clause_id": str(i), "similarity_score": 1.0} for i in range(63)]
                for oid in ("one", "two", "three")}
    selected = targeted_shortlist(rankings)
    assert len(selected) == 6  # shared fragments occur once, not 18 times
    pairs = [(oid, row["clause_id"]) for row in selected for oid in row["obligation_ids"]]
    assert len(pairs) == len(set(pairs)) == 18
    assert set(pairs) == {(oid, str(i)) for oid in rankings for i in range(6)}


def test_large_reverse_search_completes_after_one_ranked_batch():
    model = NoLinks()
    ledger = TrackedRequirementsLLM(model, max_calls=100, matching_limit=100)
    result = ZnPFirstAgent(ai_client=ledger, embedder=EmbeddingService(enabled=False)).verify_all(
        [requirement(1)], [atom(i) for i in range(1, 64)])
    details = result.checked_requirements[0].validation_details
    assert ledger.attempted["targeted"] == 1
    diag = details["targeted_diagnostics"]
    assert diag["candidates_total"] == 63
    assert diag["candidates"] == diag["checked_candidates"] == diag["selected_pairs"] == 6
    assert diag["checked"] is True
    assert not diag["skip_reason"]
    assert not details["targeted_incomplete"]
    assert not details["candidate_limit_reached"]
    assert not result.trace_info["targeted_limit_reached"]
    assert result.trace_info["comparison_stages"]["targeted"]["incomplete_requirements"] == 0
