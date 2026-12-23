"""Behavioral checks for the workspace's conservative ZnP-first comparison."""
import json
import pytest

import pytest

from app.ai.deepseek import DeepSeekError
from app.ai.embeddings import EmbeddingService
from app.requirements.schemas import TURequirement, ZNPClause, RequirementCategory
from app.requirements.znp_first import ZnPFirstAgent


def requirement(text="1.1. Предусмотреть мощность 150 кВт."):
    return TURequirement(
        id="tu-1", clause_number="1.1", category=RequirementCategory.power,
        text=text, fragment_id="t1", fragment_text=text,
    )


def atom(i, text="2.1. Предусмотреть мощность 150 кВт."):
    return ZNPClause(
        id=f"znp-{i}", clause_number=str(i), text=text,
        fragment_id=f"f{i}", fragment_text=text,
        sources=[{"fragment_id": f"f{i}", "page": i, "text": text}],
    )


class PositiveAI:
    def complete_json(self, *, system_prompt, user_prompt):
        payload = json.loads(user_prompt)
        if "obligation" in payload:
            return {
                "covered": True,
                "evidence_ids": [entry["link_id"] for entry in payload["evidence"][:1]],
                "object_consistent": True,
                "reasoning": "Подтверждено точной цитатой",
            }
        if "candidates" in payload and "tu_candidates" not in payload:
            return {"conflicts": [], "uncertain_ids": []}
        if "znp_candidates" in payload:
            return {"links": []}
        znp = payload["znp_atom"]
        candidates = payload["tu_candidates"]
        target = next((item for item in candidates if item["requirement_id"] == "tu-1"), None)
        if target is None:
            return {"links": [], "search_more": True}
        return {"links": [{
            "requirement_id": "tu-1",
            "relation": "supports",
            "tu_quote": target["text"],
            "znp_quote": znp["text"],
            "confidence": 0.93,
            "reasoning": "Требование подтверждается дословным фрагментом",
        }], "search_more": False}


class OfflineAI:
    def complete_json(self, **kwargs):
        raise DeepSeekError("No connection")


def test_multiple_znp_atoms_are_all_linked_to_one_tu():
    agent = ZnPFirstAgent(ai_client=PositiveAI(),
                          embedder=EmbeddingService(enabled=False))
    result = agent.verify_all([requirement()], [atom(i) for i in range(1, 21)])
    item = result.checked_requirements[0]
    assert item.status.value == "fulfilled"
    assert len(item.validation_details["matches"]) == 20
    assert len({match["atom_id"] for match in item.validation_details["matches"]}) == 20
    assert result.trace_info["znp_atoms_processed"] == 20


def test_hundred_znp_atoms_are_processed_without_a_global_top_three_limit():
    result = ZnPFirstAgent(ai_client=PositiveAI(),
                           embedder=EmbeddingService(enabled=False)).verify_all(
        [requirement()], [atom(i) for i in range(1, 101)]
    )
    assert result.trace_info["znp_atoms_processed"] == 100
    assert len(result.checked_requirements[0].validation_details["matches"]) == 100


def test_conflicting_parameter_never_returns_automatic_fulfilled():
    class ConflictAI(PositiveAI):
        def complete_json(self, *, system_prompt, user_prompt):
            answer = super().complete_json(system_prompt=system_prompt, user_prompt=user_prompt)
            answer["links"][0]["relation"] = "conflicts"
            return answer
    result = ZnPFirstAgent(ai_client=ConflictAI(),
                           embedder=EmbeddingService(enabled=False)).verify_all(
        [requirement()], [atom(1, "2.1. Предусмотреть мощность 200 кВт.")]
    )
    item = result.checked_requirements[0]
    assert item.status.value == "needs_review"
    assert item.validation_details["matches"][0]["relation"] == "conflicts"


def test_offline_mode_does_not_claim_absence_or_compliance():
    result = ZnPFirstAgent(ai_client=OfflineAI(),
                           embedder=EmbeddingService(enabled=False)).verify_all(
        [requirement()], [atom(1)]
    )
    item = result.checked_requirements[0]
    assert item.status.value == "needs_review"
    assert not item.validation_details["matches"]
    assert result.trace_info["degraded"] is True
    assert result.trace_info["agent_runs"][0]["steps"][0]["tool"] == "search_tu"


def test_cross_fragment_quote_cannot_confirm():
    first = ZNPClause(
        id="znp-1", clause_number="2.1",
        text="2.1. Предусмотреть мощность 150 кВт.",
        fragment_id="f1", fragment_text="2.1. Предусмотреть",
        sources=[
            {"fragment_id": "f1", "page": 1, "text": "2.1. Предусмотреть"},
            {"fragment_id": "f2", "page": 2, "text": "мощность 150 кВт."},
        ],
    )
    result = ZnPFirstAgent(ai_client=PositiveAI(),
                           embedder=EmbeddingService(enabled=False)).verify_all(
        [requirement()], [first]
    )
    assert result.checked_requirements[0].status.value == "needs_review"
    assert result.checked_requirements[0].validation_details["matches"] == []


def test_ambiguous_atom_warning_never_confirms():
    suspect = atom(1)
    suspect.warnings.append("context_scope_requires_review")
    result = ZnPFirstAgent(ai_client=PositiveAI(),
                           embedder=EmbeddingService(enabled=False)).verify_all(
        [requirement()], [suspect]
    )
    assert result.checked_requirements[0].status.value == "needs_review"
    assert result.checked_requirements[0].validation_details["matches"][0]["relation"] == "partial"


def test_local_match_does_not_inherit_missing_sibling_parameters():
    from app.requirements.coverage import build_obligations, validate_coverage_response
    tu = requirement("Предусмотреть ДЭС 2×630 кВт; СОПТ 220 В.")
    zn = atom(1, "два ДЭС 630 кВт")
    tu.warnings = ["context_scope_requires_review"]
    tu.context_sources = [{"fragment_id": "parent", "text": "Электроснабжение собственных нужд."}]
    proposal = {"relation": "supports", "confidence": .95,
                "tu_quote": "ДЭС 2×630 кВт", "znp_quote": zn.text}
    link = ZnPFirstAgent._validated_link(zn, tu, proposal, 1)
    assert link["relation"] == "supports"
    assert not link["param_check"]["supports_safe"]
    assert "context_scope_requires_review" in link["warnings"]
    assert link["quote_comparison_status"] == "match"
    for obligation in build_obligations(tu):
        if "220 В" in obligation.text:
            row = validate_coverage_response(tu, obligation, [link],
                {"covered": True, "object_consistent": True, "evidence_ids": [link["link_id"]]})
            assert row["status"] != "fulfilled"
            break
    else:
        pytest.fail("The independent voltage obligation was lost")
    tu.warnings.append("table_structure_unverified")
    assert ZnPFirstAgent._validated_link(zn, tu, proposal, 1)["relation"] == "partial"


def test_generic_approval_is_not_positive_local_proof():
    tu = requirement("Согласование технических условий с оператором сети.")
    zn = atom(1, "Должны быть получены согласования.")
    tu.warnings = ["context_scope_requires_review"]
    tu.context_sources = [{"fragment_id": "parent", "text": "Проектные согласования."}]
    link = ZnPFirstAgent._validated_link(zn, tu, {
        "relation": "supports", "confidence": .95,
        "tu_quote": tu.text, "znp_quote": zn.text}, 1)
    assert link["relation"] == "partial"


@pytest.mark.parametrize("relation", ["supports", "partial", "conflicts"])
def test_unrelated_named_systems_retained_as_semantic_review_candidates(relation):
    from collections import Counter
    tu = requirement("Предусмотреть комплекс средств охраны (ИТСО) и АПС.")
    zn = atom(1, "Система оперативного постоянного тока (СОПТ) 220 В.")
    counts = Counter()
    link = ZnPFirstAgent._validated_link(zn, tu, {
        "relation": relation, "confidence": .95,
        "tu_quote": tu.text, "znp_quote": zn.text}, 1, counts)
    assert link["relation"] == "partial"
    assert "different_technical_subject" in link["semantic_signals"]


def test_different_protection_target_retains_cited_candidate_with_signal():
    from collections import Counter
    tu = requirement("Обеспечить защиту от падения деревьев.")
    zn = atom(1, "Обеспечить защиту от перенапряжений.")
    counts, review = Counter(), []
    link = ZnPFirstAgent._validated_link(zn, tu, {
        "relation": "partial", "confidence": .95,
        "tu_quote": tu.text, "znp_quote": zn.text}, 1, counts, review_only=review)
    assert link["relation"] == "partial"
    assert "technical_action_target_mismatch" in link["semantic_signals"]
    assert link["quote"] == zn.text
    assert not review


def test_matching_prompt_uses_retrieved_source_fragments():
    from app.requirements.retrieval import RequirementRetriever

    tu = requirement()
    tu.sources = [{"fragment_id": "t1", "page": 1, "text": tu.text}]
    zn = atom(1)

    class CapturingAI:
        def complete_json(self, *, system_prompt, user_prompt):
            candidates = json.loads(user_prompt)["tu_candidates"]
            assert candidates[0]["source_fragments"] == [
                {"fragment_id": "t1", "text": tu.text}
            ]
            return {"links": []}

    embedder = EmbeddingService(enabled=False)
    agent = ZnPFirstAgent(ai_client=CapturingAI(), embedder=embedder)
    candidates = RequirementRetriever([tu], embedder).search(zn)["candidates"]
    assert agent._judge(zn, candidates, []) == {"links": []}



def test_parallel_matching_keeps_links_and_overlaps_requests():
    from threading import Barrier, Lock

    class ParallelAI(PositiveAI):
        def __init__(self):
            self.barrier = Barrier(4, timeout=5)
            self.lock = Lock()
            self.active = 0
            self.peak = 0

        def complete_json(self, *, system_prompt, user_prompt):
            payload = json.loads(user_prompt)
            if "znp_atom" not in payload:
                return super().complete_json(system_prompt=system_prompt, user_prompt=user_prompt)
            with self.lock:
                self.active += 1
                self.peak = max(self.peak, self.active)
            try:
                self.barrier.wait()
                return super().complete_json(system_prompt=system_prompt, user_prompt=user_prompt)
            finally:
                with self.lock:
                    self.active -= 1

    model = ParallelAI()
    result = ZnPFirstAgent(
        ai_client=model, embedder=EmbeddingService(enabled=False), parallelism=4,
    ).verify_all([requirement()], [atom(i) for i in range(1, 9)])
    assert model.peak == 4
    assert result.trace_info["comparison_stages"]["matching"]["checked"] == 8
    assert [row["atom_id"] for row in result.trace_info["znp_atom_results"]] == [
        f"znp-{i}" for i in range(1, 9)
    ]
    assert len(result.checked_requirements[0].validation_details["matches"]) == 8


def test_different_explicit_operating_modes_cannot_support_requirement():
    tu = requirement("1.1. Для линии КЛ-12 110 кВ предусмотреть защиту в послеаварийном режиме.")
    zn = atom(1, "2.1. Для линии КЛ-12 110 кВ предусмотрена защита в нормальном режиме.")
    link = ZnPFirstAgent._validated_link(
        zn, tu, {"relation": "supports", "confidence": 0.95,
                 "tu_quote": tu.text, "znp_quote": zn.text}, 1.0,
    )
    assert link is not None
    assert link["relation"] == "partial"
    assert not link["scope_consistent"]
    same = atom(2, "2.2. Для линии КЛ-12 110 кВ предусмотрена защита в послеаварийном режиме.")
    link = ZnPFirstAgent._validated_link(
        same, tu, {"relation": "supports", "confidence": 0.95,
                   "tu_quote": tu.text, "znp_quote": same.text}, 1.0,
    )
    assert link is not None and link["scope_consistent"]


def test_operating_mode_in_parent_context_blocks_support():
    tu = requirement("1.1. Предусмотреть защиту КЛ-4.")
    zn = atom(1, "2.1. Предусмотрена защита КЛ-4.")
    tu.context_sources = [{"text": "Для послеаварийного режима:"}]
    zn.context_sources = [{"text": "В нормальном режиме:"}]
    link = ZnPFirstAgent._validated_link(
        zn, tu, {"relation": "supports", "confidence": 0.95,
                 "tu_quote": tu.text, "znp_quote": zn.text}, 1.0,
    )
    assert link is not None and link["relation"] == "partial"
    assert not link["scope_consistent"]


def test_parallel_coverage_runs_independent_obligations_concurrently():
    from threading import Barrier, Lock

    class Model(PositiveAI):
        def __init__(self):
            self.barrier = Barrier(4, timeout=5)
            self.lock = Lock()
            self.active = self.peak = 0

        def complete_json(self, *, system_prompt, user_prompt):
            payload = json.loads(user_prompt)
            if "obligation" in payload:
                with self.lock:
                    self.active += 1
                    self.peak = max(self.peak, self.active)
                try:
                    self.barrier.wait()
                    return {"covered": True, "object_consistent": True,
                            "evidence_ids": [payload["evidence"][0]["link_id"]]}
                finally:
                    with self.lock:
                        self.active -= 1
            if "znp_atom" in payload:
                atom_text = payload["znp_atom"]["text"]
                return {"links": [{
                    "requirement_id": candidate["requirement_id"],
                    "relation": "supports", "tu_quote": candidate["text"],
                    "znp_quote": atom_text, "confidence": 0.95,
                } for candidate in payload["tu_candidates"]
                   if candidate["text"].split(" ")[-2:] == atom_text.split(" ")[-2:]],
                    "search_more": False}
            return super().complete_json(system_prompt=system_prompt, user_prompt=user_prompt)

    requirements = [requirement(f"1.{i}. Для КЛ-{i} предусмотреть напряжение {i * 10} кВ.")
                    for i in range(1, 5)]
    for i, req in enumerate(requirements):
        req.id = f"tu-{i}"
        req.clause_number = f"1.{i+1}"
    atoms = [atom(i, f"2.{i}. Для КЛ-{i} предусмотрено напряжение {i * 10} кВ.")
             for i in range(1, 5)]
    model = Model()
    result = ZnPFirstAgent(ai_client=model, embedder=EmbeddingService(enabled=False),
                           parallelism=4, targeted_enabled=False).verify_all(requirements, atoms)
    assert model.peak == 4
    assert result.trace_info["comparison_stages"]["coverage"]["checked"] == 4
    assert result.stats["fulfilled"] == 4


def test_optimistic_model_cannot_override_opposite_prescription_or_outage_scope():
    cases = [
        ("1.1. Не предусматривать защиту линии КЛ-12 110 кВ.",
         "2.1. Предусмотреть защиту линии КЛ-12 110 кВ."),
        ("1.1. Предусмотреть резервирование питания КЛ-12 при отключении основного ввода.",
         "2.1. Предусмотреть резервирование питания КЛ-12 в штатном режиме."),
        ("1.1. Предусмотреть защиту линии КЛ-12 110 кВ.",
         "2.1. Защита линии КЛ-12 110 кВ не предусмотрена."),
    ]
    for tu_text, znp_text in cases:
        req, zn = requirement(tu_text), atom(1, znp_text)
        result = ZnPFirstAgent(ai_client=PositiveAI(),
                               embedder=EmbeddingService(enabled=False),
                               targeted_enabled=False).verify_all([req], [zn])
        item = result.checked_requirements[0]
        assert item.status.value != "fulfilled", (tu_text, znp_text)
        assert item.validation_details["matches"]
        assert all(m["relation"] != "supports" for m in item.validation_details["matches"])

    for tu_text, znp_text in [
        ("1.1. Не предусматривать защиту КЛ-12.", "2.1. Не предусматривать защиту КЛ-12."),
        ("1.1. Предусмотреть защиту КЛ-12 в нормальном режиме.",
         "2.1. Предусмотреть защиту КЛ-12 в штатном режиме."),
        ("1.1. Предусмотреть резервирование КЛ-12 при отключении основного ввода.",
         "2.1. Предусмотреть резервирование КЛ-12 при отключении основного ввода."),
        ("1.1. Предусмотреть мощность не менее 150 кВт.",
         "2.1. Предусмотреть мощность 150 кВт."),
    ]:
        result = ZnPFirstAgent(ai_client=PositiveAI(), embedder=EmbeddingService(enabled=False),
                               targeted_enabled=False).verify_all(
            [requirement(tu_text)], [atom(1, znp_text)]
        )
        assert result.checked_requirements[0].status.value == "fulfilled", (tu_text, znp_text)


def test_coverage_independently_rejects_unsafe_link_even_if_scope_flag_is_true():
    from app.requirements.coverage import assess_coverage, build_obligations
    req = requirement("1.1. Не предусматривать защиту КЛ-12 110 кВ.")
    zn = atom(1, "2.1. Предусмотреть защиту КЛ-12 110 кВ.")
    entry = {"link_id": "test", "clause_number": zn.clause_number,
             "tu_quote": req.text, "quote": zn.text, "atom_text": zn.text,
             "scope_consistent": True, "warnings": []}
    result = assess_coverage(req, build_obligations(req)[0], [entry], PositiveAI())
    assert result["status"] == "needs_review"


def test_parallel_contradiction_audit_overlaps_and_preserves_results():
    from threading import Barrier, Lock

    class Model(PositiveAI):
        def __init__(self, parallelism, fail=False):
            self.barrier = Barrier(4, timeout=5) if parallelism > 1 else None
            self.lock = Lock()
            self.active = self.peak = 0
            self.fail = fail

        def complete_json(self, *, system_prompt, user_prompt):
            payload = json.loads(user_prompt)
            if "znp_atom" in payload:
                text = payload["znp_atom"]["text"]
                return {"links": [{
                    "requirement_id": candidate["requirement_id"],
                    "relation": "supports", "confidence": 0.95,
                    "tu_quote": candidate["text"], "znp_quote": text,
                } for candidate in payload["tu_candidates"]
                    if candidate["text"].split(". ", 1)[1] == text.split(". ", 1)[1]],
                    "search_more": False}
            if "requirement" in payload and "candidates" in payload:
                with self.lock:
                    self.active += 1
                    self.peak = max(self.peak, self.active)
                try:
                    if self.barrier is not None:
                        self.barrier.wait()
                    req = payload["requirement"]
                    if self.fail and req["id"] == "tu-2":
                        raise DeepSeekError("Audit unavailable")
                    return {"conflicts": [
                        {"atom_id": c["atom_id"], "tu_quote": req["text"],
                         "znp_quote": c["text"], "reasoning": "Несовпадение напряжения"}
                        for c in payload["candidates"]
                    ], "uncertain_ids": []}
                finally:
                    with self.lock:
                        self.active -= 1
            return super().complete_json(system_prompt=system_prompt, user_prompt=user_prompt)

    requirements, atoms = [], []
    for i in range(1, 5):
        body = f"Для линии КЛ-{i} предусмотреть напряжение {i * 10} кВ."
        req = requirement(f"1.{i}. {body}")
        req.id = f"tu-{i}"
        req.clause_number = f"1.{i}"
        requirements.append(req)
        atoms.append(atom(i, f"2.{i}. {body}"))
        atoms.append(atom(i + 4, f"3.{i}. Для линии КЛ-{i} предусмотреть напряжение {i * 10 + 5} кВ."))

    def run(parallelism, fail=False):
        model = Model(parallelism, fail)
        response = ZnPFirstAgent(ai_client=model, embedder=EmbeddingService(enabled=False),
                                 parallelism=parallelism, targeted_enabled=False).verify_all(
            requirements, atoms
        )
        return model, response

    serial_model, serial = run(1)
    parallel_model, parallel = run(4)
    assert serial_model.peak == 1
    assert parallel_model.peak == 4
    def audit_results(response):
        return [(item.requirement.id, item.status.value,
                 item.validation_details["contradiction_audit"])
                for item in response.checked_requirements]
    assert audit_results(serial) == audit_results(parallel)
    assert parallel.trace_info["independent_conflict_links"] == 4
    assert parallel.stats["fulfilled"] == 0
    failed_model, failed = run(4, fail=True)
    assert failed_model.peak == 4
    assert failed.trace_info["independent_conflict_links"] == 3
    assert failed.stats["fulfilled"] == 0
    failed_audit = failed.checked_requirements[1].validation_details["contradiction_audit"]
    assert not failed_audit["complete"] and failed_audit["uncertain_atom_ids"]


def test_raw_secondary_source_participates_in_independent_contradiction_audit():
    class Model(PositiveAI):
        def complete_json(self, *, system_prompt, user_prompt):
            payload = json.loads(user_prompt)
            if "candidates" in payload and "requirement" in payload:
                return {"conflicts": [
                    {"atom_id": c["atom_id"], "tu_quote": payload["requirement"]["text"],
                     "znp_quote": c["text"], "reasoning": "Разные значения"}
                    for c in payload["candidates"] if c["atom_id"] == "znp-2"
                ], "uncertain_ids": []}
            return super().complete_json(system_prompt=system_prompt, user_prompt=user_prompt)

    req = requirement("1.1. Для линии КЛ-1 предусмотреть напряжение 10 кВ.")
    primary = atom(1, "2.1. Для линии КЛ-1 предусмотреть напряжение 10 кВ.")
    raw = atom(2, "Для линии КЛ-1 предусмотреть напряжение 20 кВ.")
    raw.warnings = ["source_role_requires_review"]
    result = ZnPFirstAgent(ai_client=Model(), embedder=EmbeddingService(enabled=False),
                           targeted_enabled=False).verify_all(
        [req], [primary], secondary_znp_clauses=[raw],
    )
    assert result.trace_info["comparison_stages"]["matching"]["total"] == 1
    assert result.trace_info["comparison_stages"]["matching"]["checked"] == 1
    assert result.trace_info["secondary_source_candidates"] == 1
    assert result.trace_info["independent_conflict_links"] == 1
    assert result.checked_requirements[0].status.value == "needs_review"
    secondary = result.trace_info["znp_atom_results"][1]
    assert secondary["atom_id"] == raw.id and not secondary["model_checked"]
    assert secondary["audit_checked"]



def test_conflict_cannot_borrow_numeric_mismatch_from_other_clause_text():
    tu = requirement("Турбогенератор с воздушным охлаждением;\nмощность 200 МВт.")
    zn = atom(1, "мощность 236 МВт;\nчастота — 55 Гц.")
    link = ZnPFirstAgent._validated_link(
        zn, tu, {"relation": "conflicts",
                 "tu_quote": "Турбогенератор с воздушным охлаждением;",
                 "znp_quote": "частота — 55 Гц.", "confidence": 0.95}, 1.0,
    )
    assert link is not None
    assert link["param_check"]["comparison_status"] == "mismatch"
    assert link["quote_comparison_status"] != "mismatch"
    assert link["relation"] == "partial"
    assert link["proposed_relation"] == "conflicts"
    assert "conflict_not_supported_by_quote_pair" in link["warnings"]


def test_conflict_with_actual_frequency_tolerance_evidence():
    tu = requirement("частота 50 ± 0,8 Гц;")
    zn = atom(1, "частота — 55 Гц.")
    link = ZnPFirstAgent._validated_link(
        zn, tu, {"relation": "conflicts", "tu_quote": tu.text,
                 "znp_quote": zn.text, "confidence": 0.95}, 1.0,
    )
    assert link is not None
    assert link["quote_comparison_status"] == "mismatch"
    assert link["relation"] == "conflicts"


def test_qualitative_conflict_keeps_exact_quotes_for_review_without_borrowed_mismatch():
    tu = requirement("система возбуждения с АРВ сильного действия;\nмощность 200 МВт.")
    zn = atom(1, "система возбуждения с АРВ слабого действия;\nмощность 236 МВт.")
    link = ZnPFirstAgent._validated_link(
        zn, tu, {"relation": "conflicts",
                 "tu_quote": "система возбуждения с АРВ сильного действия;",
                 "znp_quote": "система возбуждения с АРВ слабого действия;",
                 "confidence": 0.95}, 1.0,
    )
    assert link is not None
    assert link["relation"] == "partial"
    assert link["proposed_relation"] == "conflicts"
    assert "сильного действия" in link["tu_quote"]
    assert "слабого действия" in link["quote"]
    assert "conflict_not_supported_by_quote_pair" in link["warnings"]


def test_scalar_tolerance_check_does_not_certify_in_range_or_different_parameter():
    from app.requirements.tools import tool_verify_engineering_params

    required = "частота 50 ± 0,8 Гц;"
    for stated in ("частота — 50 Гц;", "частота генератора Б — 55 Гц;",
                   "частота не более 55 Гц;", "частота около 55 Гц;"):
        assert tool_verify_engineering_params(required, stated)["comparison_status"] != "mismatch"



def test_independent_audit_cannot_borrow_numeric_mismatch_from_other_text():
    from app.requirements.coverage import assess_conflicts

    tu = requirement("Турбогенератор с воздушным охлаждением;\nчастота 50 ± 0,8 Гц;\nсистема возбуждения с АРВ сильного действия;")
    zn = atom(1, "частота — 55 Гц;\nсистема возбуждения с АРВ слабого действия;")
    candidate = {
        "atom_id": zn.id, "text": zn.text, "clause_number": zn.clause_number,
        "sources": zn.sources, "fragment_id": zn.fragment_id, "page": zn.page,
        "mismatches": ["Расхождение вне выбранной цитаты"],
    }

    class AuditAI:
        def __init__(self, tu_quote, znp_quote):
            self.tu_quote = tu_quote
            self.znp_quote = znp_quote

        def complete_json(self, **kwargs):
            return {"conflicts": [{
                "atom_id": zn.id, "tu_quote": self.tu_quote,
                "znp_quote": self.znp_quote, "reasoning": "Различие параметра",
            }], "uncertain_ids": []}

    confirmed, uncertain, _, errors = assess_conflicts(
        tu, [candidate], AuditAI("Турбогенератор с воздушным охлаждением;",
                                 "частота — 55 Гц;"),
    )
    assert confirmed == [] and uncertain == [zn.id] and errors == []

    confirmed, uncertain, _, errors = assess_conflicts(
        tu, [candidate], AuditAI("частота 50 ± 0,8 Гц;", "частота — 55 Гц;"),
    )
    assert uncertain == [] and errors == [] and len(confirmed) == 1
    assert confirmed[0]["param_check"]["comparison_status"] == "mismatch"
    assert candidate["mismatches"][0] not in confirmed[0]["param_check"]["mismatches"]

    confirmed, uncertain, _, errors = assess_conflicts(
        tu, [candidate], AuditAI("система возбуждения с АРВ сильного действия;",
                                 "система возбуждения с АРВ слабого действия;"),
    )
    assert uncertain == [] and errors == [] and len(confirmed) == 1
    assert confirmed[0]["param_check"]["comparison_status"] != "mismatch"
    assert candidate["mismatches"][0] not in confirmed[0]["param_check"]["mismatches"]



@pytest.mark.parametrize("stated, proposed", [
    ("давление пара 4,2 МПа", "supports"),
    ("давление пара 8,6 МПа", "conflicts"),
    ("давление 4,2 МПа", "supports"),
])
def test_pressure_requires_same_medium_in_quoted_parameter(stated, proposed):
    from app.requirements.tools import tool_verify_engineering_params

    tu = requirement("давление газа 4,2 МПа")
    zn = atom(1, stated)
    params = tool_verify_engineering_params(tu.text, zn.text)
    assert params["comparison_status"] == "unknown"
    assert not params["supports_safe"]
    link = ZnPFirstAgent._validated_link(
        zn, tu, {"relation": proposed, "tu_quote": tu.text,
                 "znp_quote": zn.text, "confidence": 0.95}, 1.0,
    )
    assert link is not None
    assert link["relation"] == "partial"


@pytest.mark.parametrize("required, stated, expected", [
    ("давление газа 4,2 МПа", "давление газа 4,2 МПа", "match"),
    ("давление газа 4,2 МПа", "давление газа 8,6 МПа", "mismatch"),
    ("температура газа 400 °С", "температура пара 400 °С", "unknown"),
    ("массовый расход газа 4 т/ч", "массовый расход пара 8 т/ч", "unknown"),
    ("Газ: температура 100 °С, давление 4,2 МПа",
     "Пар: температура 100 °С, давление 4,2 МПа", "unknown"),
    ("давление газа не более 4,2 МПа", "давление пара не более 8,6 МПа", "unknown"),
])
def test_medium_sensitive_parameter_comparison(required, stated, expected):
    from app.requirements.tools import tool_verify_engineering_params

    assert tool_verify_engineering_params(required, stated)["comparison_status"] == expected


def test_letter_ids_are_not_lost_by_context_normalization():
    from app.requirements.tools import tool_verify_engineering_params
    from app.requirements.coverage import parameter_scope_disjoint

    tu = "частота генератора А 60 ± 0,5 Гц"
    zn = "частота генератора Б 64 Гц"
    assert tool_verify_engineering_params(tu, zn)["comparison_status"] == "unknown"
    assert parameter_scope_disjoint(tu, zn)
    assert tool_verify_engineering_params(
        tu, "частота генератора А 64 Гц",
    )["comparison_status"] == "mismatch"
    link = ZnPFirstAgent._validated_link(
        atom(1, zn), requirement(tu),
        {"relation": "conflicts", "tu_quote": tu,
         "znp_quote": zn, "confidence": 0.95}, 1.0,
    )
    assert link is not None and link["relation"] == "partial"


def test_compound_tolerance_keeps_distinct_parameter_labels_and_physical_units():
    from app.requirements.tools import tool_verify_engineering_params

    # Synthetic compound requirement, not a document-specific control.
    tu = requirement("Параметры на выводах генератора: напряжение 12 ± 10 % кВ, частота 60 ± 0,5 Гц;")
    zn = atom(1, "Основные параметры:\nнапряжение — 12 кВ;\nчастота — 64 Гц;")
    params = tool_verify_engineering_params(tu.text, zn.text)
    assert params["comparison_status"] == "mismatch"
    tolerances = {row["unit"]: row for row in params["extracted"]["tu"]["tolerances"]}
    assert tolerances["кв"]["lower"] == "10.8"
    assert tolerances["кв"]["upper"] == "13.2"
    assert tolerances["гц"]["lower"] == "59.5"
    assert tolerances["гц"]["upper"] == "60.5"
    assert "%" not in tolerances
    for quote in ("частота 60 ± 0,5 Гц;", tu.text):
        link = ZnPFirstAgent._validated_link(
            zn, tu, {"relation": "conflicts", "tu_quote": quote,
                     "znp_quote": "частота — 64 Гц;", "confidence": 0.95}, 1.0,
        )
        assert link is not None
        assert link["quote_comparison_status"] == "mismatch"
        assert link["relation"] == "conflicts"


@pytest.mark.parametrize("stated, expected", [
    ("напряжение 12 кВ", "unknown"),
    ("напряжение 10,8 кВ", "unknown"),
    ("напряжение 15 кВ", "mismatch"),
    ("напряжение не более 15 кВ", "unknown"),
    ("напряжение около 15 кВ", "unknown"),
    ("напряжение 12 ± 10 % кВ", "match"),
])
def test_relative_tolerance_against_scalar_and_equal_interval(stated, expected):
    from app.requirements.tools import tool_verify_engineering_params

    params = tool_verify_engineering_params("напряжение 12 ± 10 % кВ", stated)
    assert params["comparison_status"] == expected


def test_parent_equipment_scope_blocks_conflict_even_with_matching_parameter_labels():
    from app.requirements.coverage import assess_conflicts

    tu = requirement("частота 60 ± 0,5 Гц;")
    zn = atom(1, "частота — 64 Гц;")
    tu.context_sources = [{"text": "Генератор А"}]
    zn.context_sources = [{"text": "Генератор Б"}]
    link = ZnPFirstAgent._validated_link(
        zn, tu, {"relation": "conflicts", "tu_quote": tu.text,
                 "znp_quote": zn.text, "confidence": 0.95}, 1.0,
    )
    assert link is not None and link["relation"] == "partial"

    class AuditAI:
        def complete_json(self, **kwargs):
            return {"conflicts": [{
                "atom_id": zn.id, "tu_quote": tu.text,
                "znp_quote": zn.text, "reasoning": "Различие частоты",
            }], "uncertain_ids": []}
    candidate = {
        "atom_id": zn.id, "text": zn.text, "clause_number": zn.clause_number,
        "sources": zn.sources, "fragment_id": zn.fragment_id, "page": zn.page,
        "context_sources": zn.context_sources, "mismatches": ["Различие частоты"],
    }
    confirmed, uncertain, _, errors = assess_conflicts(tu, [candidate], AuditAI())
    assert confirmed == [] and uncertain == [zn.id] and errors == []



def test_equal_compound_text_cannot_certify_cross_medium_quote_pair():
    tu = requirement("давление газа 4,2 МПа;\nдавление пара 4,2 МПа;")
    zn = atom(1, tu.text)
    link = ZnPFirstAgent._validated_link(
        zn, tu, {"relation": "supports",
                 "tu_quote": "давление газа 4,2 МПа;",
                 "znp_quote": "давление пара 4,2 МПа;", "confidence": 0.95}, 1.0,
    )
    assert link is not None
    assert link["param_check"]["comparison_status"] == "match"
    assert link["quote_comparison_status"] == "unknown"
    assert "object_scope_unknown" in link["quote_mismatch_types"]
    assert link["relation"] == "partial"


def test_bare_pressure_label_cannot_establish_medium_identity():
    from app.requirements.tools import tool_verify_engineering_params

    params = tool_verify_engineering_params("давление 4,2 МПа", "давление 4,2 МПа")
    assert params["comparison_status"] == "unknown"
    assert not params["supports_safe"]



@pytest.mark.parametrize("left,right,disjoint", [
    ("Генератор №1", "генератора № 2", True),
    ("Генератор №1", "генератора № 1", False),
    ("Генератор №1", "Генератор №10", True),
    ("Генератор №1А", "Генератор №1Б", True),
    ("Генератор №1.2", "Генератор №1.3", True),
    ("Трансформатор№1", "Трансформатор №2", True),
    ("Генератор А", "Генератор Б", True),
    ("Генератор А", "Генератор А", False),
    ("Генератор 150 МВт", "Генератор 200 МВт", False),
    ("Пункт №1", "Пункт №2", False),
    ("Генератор №1", "Генератор\u00a0№\u00a02", True),
    ("Генератор №1", "Генератор\u202f№\u202f1", False),
    ("Генератор №1", "Генератор\u2009№\u20092", True),
    ("Генератор А", "Генератор\u00a0Б", True),
    ("Генератор А", "Генератор\u202fА", False),
    ("Генератор\n№1", "Генератор №2", False),
    ("Генератор №\n1", "Генератор №2", False),
    ("Генератор\nА", "Генератор Б", False),
    ("Генератор\u00a0150 МВт", "Генератор\u202f200 МВт", False),
])
def test_explicit_equipment_identifier_scope(left, right, disjoint):
    from app.requirements.tools import explicit_equipment_scope_conflict

    assert explicit_equipment_scope_conflict(left, right) is disjoint


@pytest.mark.parametrize("location", ["inline", "separate_line", "parent"])
@pytest.mark.parametrize("same_object", [False, True])
@pytest.mark.parametrize("space", [" ", "\u00a0", "\u202f"], ids=["ascii", "nbsp", "nnbsp"])
@pytest.mark.parametrize("identifier_kind", ["number", "letter"])
@pytest.mark.parametrize("parameter,tu_value,znp_value,proposed", [
    ("мощность", "150 МВт", "150 МВт", "supports"),
    ("мощность", "150 МВт", "200 МВт", "conflicts"),
    ("частота", "50 ± 0,8 Гц", "55 Гц", "conflicts"),
])
def test_numbered_equipment_scope_in_primary_validator_and_audit(
        location, same_object, space, identifier_kind, parameter, tu_value, znp_value, proposed):
    from app.requirements.coverage import assess_conflicts

    if identifier_kind == "number":
        left_id = "№1"
        right_id = f"№{space}{'1' if same_object else '2'}"
    else:
        left_id = "А"
        right_id = "А" if same_object else "Б"
    tu_quote = f"{parameter} {tu_value}"
    znp_quote = f"{parameter} {znp_value}"
    if location == "inline":
        tu_quote = f"{parameter} генератора {left_id} {tu_value}"
        znp_quote = f"{parameter} генератора{space}{right_id} {znp_value}"
    if location == "separate_line":
        tu = requirement(f"Генератор {left_id}.\n{tu_quote}")
        zn = atom(1, f"Генератор{space}{right_id}.\n{znp_quote}")
    else:
        tu = requirement(tu_quote)
        zn = atom(1, znp_quote)
    if location == "parent":
        tu.context_sources = [{"text": f"Генератор {left_id}"}]
        zn.context_sources = [{"text": f"Генератор{space}{right_id}"}]

    link = ZnPFirstAgent._validated_link(
        zn, tu, {"relation": proposed, "tu_quote": tu_quote,
                 "znp_quote": znp_quote, "confidence": 0.95}, 1.0,
    )
    assert link is not None
    assert link["relation"] == (proposed if same_object else "partial")
    assert link["proposed_relation"] == proposed
    assert link["tu_quote"] == tu_quote
    assert link["quote"] == znp_quote

    # An audit proposing a conflict must not confirm different equipment.
    if proposed == "conflicts":
        class AuditAI:
            def complete_json(self, **kwargs):
                return {"conflicts": [{
                    "atom_id": zn.id, "tu_quote": tu_quote,
                    "znp_quote": znp_quote, "reasoning": "Различие параметра",
                }], "uncertain_ids": []}
        candidate = {
            "atom_id": zn.id, "text": zn.text, "clause_number": zn.clause_number,
            "sources": zn.sources, "fragment_id": zn.fragment_id, "page": zn.page,
            "context_sources": zn.context_sources, "mismatches": ["Различие параметра"],
        }
        confirmed, uncertain, _, errors = assess_conflicts(tu, [candidate], AuditAI())
        assert errors == []
        if same_object:
            assert len(confirmed) == 1 and uncertain == []
        else:
            assert confirmed == [] and uncertain == [zn.id]

@pytest.mark.parametrize("side", ["tu", "znp", "both"])
def test_semantic_scope_with_supplied_context_can_be_resolved_by_coverage(side):
    req, zn = requirement(), atom(1)
    for clause in ([req, zn] if side == "both" else [req if side == "tu" else zn]):
        clause.warnings = ["context_scope_requires_review"]
        clause.context_sources = [{"fragment_id": clause.id + "-parent",
                                   "page": 1, "text": "Электроснабжение здания."}]
    result = ZnPFirstAgent(ai_client=PositiveAI(), embedder=EmbeddingService(enabled=False),
                           targeted_enabled=False).verify_all([req], [zn])
    item = result.checked_requirements[0]
    assert item.status.value == "fulfilled"
    coverage = item.validation_details["obligation_coverage"][0]
    assert coverage["scope_resolved_by_model"]
    assert not coverage["selected_blocking_warnings"]
    assert not coverage["obligation_scope_uncertain"]


@pytest.mark.parametrize("warning", ["parent_scope_unresolved", "section_context_unresolved",
                                    "table_structure_unverified", "ocr_numeric_operator_unverified",
                                    "tu_source_mapping_unverified", "unknown_warning"])
def test_model_cannot_clear_missing_or_unverified_sources(warning):
    req, zn = requirement(), atom(1)
    req.context_sources = [{"fragment_id": "parent", "page": 1, "text": "Электроснабжение здания."}]
    req.warnings = ["context_scope_requires_review", warning]
    result = ZnPFirstAgent(ai_client=PositiveAI(), embedder=EmbeddingService(enabled=False),
                           targeted_enabled=False).verify_all([req], [zn])
    item = result.checked_requirements[0]
    assert item.status.value != "fulfilled"
    coverage = item.validation_details["obligation_coverage"][0]
    assert not coverage["scope_resolved_by_model"]
    assert warning in coverage["selected_blocking_warnings"]


def test_context_warning_does_not_override_explicit_scope_or_negative_coverage():
    from app.requirements.coverage import build_obligations, validate_coverage_response
    req, zn = requirement(), atom(1)
    req.warnings = ["context_scope_requires_review"]
    req.context_sources = [{"fragment_id": "tu-parent", "text": "КЛ-1"}]
    zn.context_sources = [{"fragment_id": "znp-parent", "text": "КЛ-2"}]
    proposal = dict(relation="supports", tu_quote=req.text, znp_quote=zn.text, confidence=1)
    link = ZnPFirstAgent._validated_link(zn, req, proposal, 1)
    assert link is not None
    row = {"covered": True, "object_consistent": True, "evidence_ids": [link["link_id"]],
           "reasoning": "Optimistic model"}
    assert validate_coverage_response(req, build_obligations(req)[0], [link], row)["status"] != "fulfilled"
    zn.context_sources = req.context_sources
    link = ZnPFirstAgent._validated_link(zn, req, proposal, 1)
    row["evidence_ids"] = [link["link_id"]]
    for change in ({"covered": False}, {"object_consistent": False}, {"evidence_ids": ["invented"]}):
        assert validate_coverage_response(req, build_obligations(req)[0], [link],
                                          {**row, **change})["status"] != "fulfilled"

def test_coverage_semantics_does_not_receive_local_extraction_blockers():
    from app.requirements.coverage import (
        build_obligations, coverage_payload, grouped_coverage_payload,
        validate_coverage_response,
    )
    req, zn = requirement(), atom(1)
    req.warnings = ["table_structure_unverified", "context_scope_requires_review"]
    req.context_sources = [{"fragment_id": "tu-parent", "text": "Электроснабжение объекта."}]
    zn.context_sources = [{"fragment_id": "znp-parent", "text": "Проект электроснабжения."}]
    proposal = dict(relation="supports", tu_quote=req.text, znp_quote=zn.text, confidence=1)
    link = ZnPFirstAgent._validated_link(zn, req, proposal, 1)
    obligations = build_obligations(req)
    assert obligations[0].uncertain_scope
    single = coverage_payload(req, obligations[0], [link])
    group = grouped_coverage_payload(req, obligations, [link])
    assert "uncertain_scope" not in single["obligation"]
    assert "uncertain_scope" not in group["obligations"][0]
    for packet in (single, group):
        assert "warnings" not in packet["tu_requirement"]
        assert "warnings" not in packet["evidence"][0]
        assert packet["tu_requirement"]["context_sources"] == req.context_sources
        assert packet["evidence"][0]["context_sources"] == zn.context_sources
        assert packet["evidence"][0]["znp_quote"] == zn.text
    verdict = validate_coverage_response(req, obligations[0], [link], {
        "covered": True, "object_consistent": True, "evidence_ids": [link["link_id"]],
        "reasoning": "Техническое условие подтверждено в другом документе.",
    })
    assert verdict["model_covered"] is True
    assert verdict["status"] == "needs_review"
    assert "table_structure_unverified" in verdict["selected_blocking_warnings"]

def test_semantic_paraphrase_is_not_rejected_for_lack_of_shared_words():
    from app.requirements.coverage import build_obligations, validate_coverage_response
    req = requirement("Предусмотреть молниезащиту.")
    zn = atom(1, "Установить громоотвод.")
    link = ZnPFirstAgent._validated_link(zn, req, dict(
        relation="supports", confidence=1, tu_quote=req.text, znp_quote=zn.text), 1)
    assert link is not None and link["coverage_scope_consistent"]
    assert not link["scope_consistent"]
    result = validate_coverage_response(req, build_obligations(req)[0], [link], {
        "covered": True, "object_consistent": True, "evidence_ids": [link["link_id"]],
    })
    assert result["status"] == "fulfilled"


def test_coverage_cannot_borrow_number_from_another_sentence_of_atom():
    from app.requirements.coverage import build_obligations, validate_coverage_response
    req = requirement("Предусмотреть мощность 150 кВт.")
    link = {"link_id": "test", "scope_consistent": True, "warnings": [],
            "quote": "Установить шкаф управления.",
            "atom_text": "Установить шкаф управления. Мощность составляет 150 кВт."}
    result = validate_coverage_response(req, build_obligations(req)[0], [link], {
        "covered": True, "object_consistent": True, "evidence_ids": ["test"],
    })
    assert result["status"] != "fulfilled"

@pytest.mark.parametrize("tu_value,znp_value", [
    ("не ниже 5", "не ниже 6"),
    ("не выше 6", "не выше 5"),
    ("более 5", "не менее 6"),
])
def test_stronger_bound_on_same_parameter_is_not_conflict(tu_value, znp_value):
    from app.requirements.tools import tool_verify_engineering_params
    tu = f"Пропускная способность каналов — {tu_value} Мбит/с."
    zn = f"Пропускная способность каналов — {znp_value} Мбит/с."
    result = tool_verify_engineering_params(tu, zn)
    assert result["supports_safe"], result
    assert result["comparison_status"] != "mismatch"


def test_stricter_bound_does_not_approve_weaker_bound_or_another_parameter():
    from app.requirements.tools import tool_verify_engineering_params
    tu = "Пропускная способность каналов — более 5 Мбит/с."
    for zn in (
        "Пропускная способность каналов — не ниже 5 Мбит/с.",
        "Пропускная способность каналов — не ниже 4 Мбит/с.",
        "Скорость передачи телеметрии — не ниже 6 Мбит/с.",
    ):
        assert not tool_verify_engineering_params(tu, zn)["supports_safe"]


def test_normative_identifier_wrap_preserves_the_year():
    from app.requirements.tools import _extract_normative_codes, tool_verify_engineering_params
    tu = "Устройство соответствует РД 12.34-56.789-\n2002."
    same = "Устройство соответствует РД 12.34-56.789-2002."
    other = "Устройство соответствует РД 12.34-56.789-2003."
    assert _extract_normative_codes(tu) == _extract_normative_codes(same)
    assert tool_verify_engineering_params(tu, same)["supports_safe"]
    assert not tool_verify_engineering_params(tu, other)["supports_safe"]

@pytest.mark.parametrize("unchecked_text, expected", [
    ("Окраска фасада белая.", "fulfilled"),
    ("Предусмотреть мощность 200 кВт.", "needs_review"),
])
def test_unreviewed_atom_blocks_only_related_verdict(unchecked_text, expected):
    class OneInvalidReply(PositiveAI):
        def complete_json(self, *, system_prompt, user_prompt):
            payload = json.loads(user_prompt)
            if payload.get("znp_atom", {}).get("id") == "znp-2":
                return {"unexpected": True}
            return super().complete_json(system_prompt=system_prompt, user_prompt=user_prompt)

    result = ZnPFirstAgent(ai_client=OneInvalidReply(),
                          embedder=EmbeddingService(enabled=False)).verify_all(
        [requirement()], [atom(1), atom(2, unchecked_text)]
    )
    assert result.trace_info["comparison_stages"]["matching"]["unreviewed"] == 1
    assert result.checked_requirements[0].status.value == expected


def test_audit_multiple_distinct_conflicts_same_candidate():
    from app.requirements.coverage import assess_conflicts
    req = requirement("Мощность 150 кВт. Напряжение 10 кВ.")
    zn = atom(1, "Мощность 120 кВт. Напряжение 6 кВ.")
    candidate = dict(atom_id=zn.id, text=zn.text, clause_number=zn.clause_number,
                     fragment_id=zn.fragment_id, page=zn.page, sources=zn.sources,
                     context_sources=[], mismatches=[])
    class Audit:
        def complete_json(self, **kwargs):
            return {"conflicts": [
                {"atom_id": zn.id, "tu_quote": "Мощность 150 кВт", "znp_quote": "Мощность 120 кВт"},
                {"atom_id": zn.id, "tu_quote": "Напряжение 10 кВ", "znp_quote": "Напряжение 6 кВ"},
            ], "uncertain_ids": []}
    confirmed, uncertain, _, errors = assess_conflicts(req, [candidate], Audit())
    assert len(confirmed) == 2 and not uncertain and not errors


@pytest.mark.parametrize("stated", ["СОПТ 110 В.", "Токопровод генератора 10,5 кВ."])
def test_audit_delivery_route_does_not_conflict_with_other_voltage_axis(stated):
    from app.requirements.coverage import assess_conflicts, conflict_candidates
    tu = requirement("Выдача мощности предусматривается через:\n"
                     "— генератор 236 МВт → ячейка № 12 КРУЭ 110 кВ;\n"
                     "— генератор 236 МВт → ячейка № 14 КРУЭ 110 кВ.")
    zn = atom(1, stated)
    candidate = dict(atom_id=zn.id, text=zn.text, clause_number=zn.clause_number,
                     fragment_id=zn.fragment_id, page=zn.page, sources=zn.sources,
                     context_sources=[], mismatches=[])
    class Audit:
        def complete_json(self, **kwargs):
            return {"conflicts": [{"atom_id": zn.id, "tu_quote": tu.text,
                                   "znp_quote": zn.text}], "uncertain_ids": []}
    confirmed, _, _, errors = assess_conflicts(tu, [candidate], Audit())
    assert not confirmed and not errors
    assert not conflict_candidates(tu, [zn])


def test_audit_confirms_same_dc_supply_voltage_and_records_obligation():
    from app.requirements.coverage import assess_conflicts, build_obligations
    tu, zn = requirement("СОПТ 220 В."), atom(1, "СОПТ 110 В.")
    candidate = dict(atom_id=zn.id, text=zn.text, clause_number=zn.clause_number,
                     fragment_id=zn.fragment_id, page=zn.page, sources=zn.sources,
                     context_sources=[], mismatches=[])
    class Audit:
        def complete_json(self, **kwargs):
            return {"conflicts": [{"atom_id": zn.id, "tu_quote": tu.text,
                                   "znp_quote": zn.text}], "uncertain_ids": []}
    confirmed, uncertain, _, errors = assess_conflicts(tu, [candidate], Audit())
    assert len(confirmed) == 1 and not uncertain and not errors
    assert confirmed[0]["obligation_id"] == build_obligations(tu)[0].id


def test_audit_clears_explicitly_disjoint_uncertainty():
    from app.requirements.coverage import assess_conflicts
    tu, zn = requirement("Выдача мощности 110 кВ."), atom(1, "СОПТ 110 В.")
    candidate = dict(atom_id=zn.id, text=zn.text, clause_number=zn.clause_number,
                     fragment_id=zn.fragment_id, page=zn.page, sources=zn.sources,
                     context_sources=[], mismatches=[])
    class Audit:
        def complete_json(self, **kwargs):
            return {"conflicts": [], "uncertain_ids": [zn.id]}
    confirmed, uncertain, _, errors = assess_conflicts(tu, [candidate], Audit())
    assert not confirmed and not uncertain and not errors


def test_audit_does_not_discard_shared_generator_with_different_turbines():
    from app.requirements.coverage import conflict_candidates, parameter_scope_disjoint
    tu = requirement('Установка: газовая турбина 174,4 МВт, генератор 236 МВт.')
    zn = atom(1, 'Установка: паровая турбина 65 МВт, генератор 220 МВт.')
    assert not parameter_scope_disjoint(tu.text, zn.text)
    assert conflict_candidates(tu, [zn])


def test_missing_context_cannot_clear_table_source_warning():
    from app.requirements.coverage import build_obligations, validate_coverage_response
    req = requirement('Предусмотреть мощность 150 кВт.')
    zn = atom(1, 'Предусмотреть мощность 150 кВт.')
    zn.sources = [{'fragment_id': 'znp-1', 'text': zn.text, 'page': 1,
                   'start_offset': 0, 'end_offset': len(zn.text)}]
    zn.context_sources = [{'fragment_id': 'missing', 'text': 'Условие', 'page': 1}]
    zn.warnings = ['table_structure_unverified']
    fragments = {'znp-1': {'text': zn.text, 'block_type': 'paragraph', 'page': 1}}
    proposal = {'relation': 'supports', 'confidence': 1,
                'tu_quote': req.text, 'znp_quote': zn.text}
    link = ZnPFirstAgent._validated_link(zn, req, proposal, 1, fragments_by_id=fragments)
    assert link is not None
    assert 'table_structure_unverified' in link['warnings']
    result = validate_coverage_response(req, build_obligations(req)[0], [link], {
        'covered': True, 'object_consistent': True,
        'evidence_ids': [link['link_id']], 'reasoning': 'Совпадает'})
    assert result['status'] != 'fulfilled'


def test_explicit_audit_pair_decision_cannot_clear_numeric_conflict():
    from app.requirements.coverage import assess_conflicts, build_obligations
    req = requirement("СОПТ 220 В.")
    zn = atom(1, "СОПТ 110 В.")
    oid = build_obligations(req)[0].id
    candidate = dict(atom_id=zn.id, text=zn.text, clause_number=zn.clause_number,
                     fragment_id=zn.fragment_id, page=zn.page, sources=zn.sources,
                     context_sources=[], mismatches=[], obligation_ids=[oid])
    class Audit:
        def complete_json(self, **kwargs):
            return {"conflicts": [], "uncertain_ids": [], "decisions": [
                {"atom_id": zn.id, "obligation_id": oid, "status": "cleared",
                 "reasoning": "Совпадает"}]}
    assess_conflicts(req, [candidate], Audit())
    assert not candidate.get("audit_explicitly_cleared")


def test_coverage_catalog_keeps_evidence_after_thirty_fifth_link():
    from app.requirements.coverage import build_obligations, coverage_payload
    req = requirement()
    obligation = build_obligations(req)[0]
    links = [{"link_id": f"e{i}", "clause_number": str(i), "tu_quote": req.text,
              "quote": req.text, "atom_text": req.text} for i in range(50)]
    payload = coverage_payload(req, obligation, links)
    assert {row["link_id"] for row in payload["evidence"]} == {f"e{i}" for i in range(50)}


def test_ordinary_first_page_is_not_candidate_limit():
    requirements = [requirement().model_copy(update={"id": f"tu-{i}"}) for i in range(1, 8)]
    result = ZnPFirstAgent(ai_client=PositiveAI(), embedder=EmbeddingService(enabled=False),
                           batch_size=6, targeted_enabled=False).verify_all(requirements, [atom(1)])
    assert result.trace_info["retrieval_limited_atoms"] == 0
    assert not any(i.validation_details["candidate_limit_reached"] for i in result.checked_requirements)


def test_reconcile_only_same_confirmed_conflict_evidence():
    from app.requirements.znp_first import reconcile_conflict_links

    base = dict(atom_id="atom", tu_fragment_id="tu-fragment", fragment_id="znp-fragment",
                tu_quote="1.1. Давление не более 5 бар.", quote="2.1. Давление 7 бар.")
    demoted = dict(base, link_id="demoted", relation="partial", proposed_relation="conflicts")
    conflict = dict(base, link_id="conflict", relation="conflicts")
    audit = dict(base, obligation_id="obligation", relation="conflicts",
                 tu_quote="Давление не более 5 бар.", quote="Давление 7 бар.")
    independent = dict(demoted, link_id="independent", quote="Температура 20 °C.")
    other_source = dict(demoted, link_id="other-source", fragment_id="other-fragment")
    partial = dict(demoted, link_id="partial", proposed_relation="partial")
    other_obligation = dict(demoted, link_id="other-obligation", obligation_id="other")
    unknown_source = dict(demoted, link_id="unknown-source", fragment_id=None)
    matches = [demoted, conflict, independent, other_source, partial, other_obligation, unknown_source]
    assert reconcile_conflict_links(matches, [audit, dict(audit)]) == [
        independent, other_source, partial, other_obligation, unknown_source, audit
    ]
    assert reconcile_conflict_links(matches, []) == matches
    assert demoted["relation"] == "partial"  # raw diagnostics unchanged


def test_reconcile_does_not_merge_disjoint_occurrences_in_one_fragment():
    from app.requirements.znp_first import reconcile_conflict_links

    def span(side, start):
        return dict(side=side, fragment_id=side, start_offset=start, end_offset=start + 10)
    base = dict(atom_id="a", tu_fragment_id="tu", fragment_id="znp",
                tu_quote="Давление 5 бар.", quote="Давление 7 бар.")
    demoted = dict(base, relation="partial", proposed_relation="conflicts",
                   evidence_ranges=[span("tu", 0), span("znp", 0)])
    audit = dict(base, relation="conflicts", evidence_ranges=[span("tu", 0), span("znp", 20)])
    assert reconcile_conflict_links([demoted], [audit]) == [demoted, audit]


@pytest.mark.parametrize("required, stated, distinct", [
    ("К-21", "К-22", True),
    ("Л–9", "Л-9", False),
    ("КУ-21", "КУ-22", True),
    ("20 В", "24 В", False),
])
def test_explicit_object_identity_recognizes_single_letter_tags(required, stated, distinct):
    from app.requirements.coverage import explicit_object_ids_disjoint
    assert explicit_object_ids_disjoint(required, stated) is distinct


@pytest.mark.parametrize("stated, expected", [("К-21", "fulfilled"), ("К-22", "needs_review")])
def test_coverage_cannot_approve_a_different_explicit_object(stated, expected):
    from app.requirements.coverage import build_obligations, validate_coverage_response
    req = requirement("Для блока К-21 предусмотреть съёмную крышку.")
    zn = atom(1, f"Для блока {stated} предусмотрена съёмная крышка.")
    proposal = {"relation": "partial", "tu_quote": req.text, "znp_quote": zn.text,
                "confidence": 0.9}
    link = ZnPFirstAgent._validated_link(zn, req, proposal, 1.0)
    assert link is not None
    # Even if the model's positive decision contradicts actual object IDs, the
    # local gate must reject it; no prediction or reasoning text is needed.
    response = {"covered": True, "object_consistent": True, "evidence_ids": [link["link_id"]]}
    check = validate_coverage_response(req, build_obligations(req)[0], [link], response)
    assert check["status"] == expected
    if expected == "needs_review":
        assert not link["coverage_scope_consistent"]
        assert "object_mismatch" in check["blocking_reasons"]
