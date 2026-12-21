import json
from types import SimpleNamespace

from app.requirements import matching_tools as tools
from app.requirements.llm_tracking import TrackedRequirementsLLM
from app.requirements.source_recovery import _local_role


def plan(oid):
    atoms = {f"{oid}-{i}": SimpleNamespace(text=f"Кандидат {i}", context_sources=[])
             for i in range(3)}
    ranked = [{"clause_id": aid, "obligation_ids": [oid]} for aid in atoms]

    def packet(rows):
        return {"phase": "targeted", "tu_requirement": {"id": oid, "text": "Требование",
                    "source_fragments": [{"text": "Подлинный источник"}]},
                "znp_candidates": [{"atom_id": row["clause_id"],
                   "text": atoms[row["clause_id"]].text, "obligation_ids": [oid],
                   "context_sources": [], "source_fragments": [{"text": "Дословный источник"}]}
                   for row in rows], "evidence_ranges": ["catalog"]}

    return packet, ranked, atoms, {oid: "Требование"}


def test_grouped_native_selection_routes_calls_and_keeps_final_sources():
    class Model:
        calls = 0

        def complete_tool_selection(self, *, system_prompt, user_prompt, tools):
            self.calls += 1
            assert TrackedRequirementsLLM.phase(user_prompt) == "targeted"
            request = json.loads(user_prompt)
            assert len(request["stage_jobs"]) == 2
            assert "evidence_ranges" not in request["stage_jobs"][0]
            assert "source_fragments" not in request["stage_jobs"][0]["tu_requirement"]
            return {"tool_calls": [
                {"id": str(i), "type": "function", "function": {
                    "name": "search_claim_evidence", "arguments": json.dumps({"claim_id": oid})}}
                for i, oid in enumerate(("a", "b", "foreign"))
            ]}

    ai = Model()
    plans = {"first": plan("a"), "second": plan("b")}
    replies = tools.grouped_targeted_selections(ai, plans)
    assert ai.calls == 1
    for key, oid in (("first", "a"), ("second", "b")):
        selected = replies[key]["tool_calls"]
        assert len(selected) == 1
        assert json.loads(selected[0]["function"]["arguments"]) == {"claim_id": oid}
        _, packet, rows = tools.prepare_targeted(ai, "final", *plans[key], selection_reply=replies[key])
        assert len(rows) == 3
        assert packet["evidence_ranges"] == ["catalog"]
        assert packet["tu_requirement"]["source_fragments"][0]["text"] == "Подлинный источник"
    assert ai.calls == 1


def test_overlapping_claims_not_grouped():
    class Model:
        def complete_tool_selection(self, **kwargs):
            raise AssertionError("ambiguous claim routing must not share selection")

    assert tools.grouped_targeted_selections(Model(), {"first": plan("a"), "second": plan("a")}) == {}


def test_navigation_is_not_recovered_as_an_obligation():
    fragment = SimpleNamespace(block_type="paragraph")
    text = "Основные технические параметры проектируемой генерирующей установки приведены в таблице 1."
    assert _local_role(fragment, text, layout_unverified=False, hard=False) == "metadata"
    assert _local_role(fragment, text, layout_unverified=True, hard=False) is None
    assert _local_role(fragment, "Параметры должны соответствовать таблице 1.",
                       layout_unverified=False, hard=False) != "metadata"
