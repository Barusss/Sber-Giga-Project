"""Offline regressions for claim-scoped matching and targeted retrieval."""
from app.requirements.coverage import build_obligations
from test_znp_first import requirement


def test_independent_explicit_prescriptions_are_distinct_claims():
    req = requirement('Предусмотреть насос Н-1. Предусмотреть датчик Д-1.')
    claims = build_obligations(req)
    assert [c.text for c in claims] == ['Предусмотреть насос Н-1.', 'Предусмотреть датчик Д-1.']
    assert len({c.id for c in claims}) == 2
    assert all(c.context == req.text for c in claims)
    assert [c.id for c in build_obligations(req)] == [c.id for c in claims]


def test_conditional_and_alternative_prescriptions_stay_together():
    for text in ('Предусмотреть насос Н-1 или насос Н-2.',
                 'Предусмотреть насос Н-1. При отказе предусмотреть насос Н-2.'):
        assert len(build_obligations(requirement(text))) == 1


def test_reuse_confirmed_claim_only_if_selected_evidence_remains_valid():
    from app.requirements.coverage import retain_confirmed_coverage
    from test_grouped_coverage import case
    req, claims, evidence = case()
    previous = [{"obligation_id": claims[0].id, "status": "fulfilled",
                 "evidence_ids": ["e1"], "reasoning": "confirmed",
                 "model_covered": True, "model_object_consistent": True}]
    assert set(retain_confirmed_coverage(req, claims, evidence, previous)) == {claims[0].id}
    assert retain_confirmed_coverage(req, claims, [], previous) == {}


def test_multi_fragment_claim_exposes_each_literal_range_without_joining():
    from types import SimpleNamespace
    from app.requirements.evidence_ranges import add_review_catalog
    req = requirement("Предусмотреть насос Н-1\nс приводом 150 кВт.")
    req.sources = []
    fragments = {}
    for i, line in enumerate(req.text.splitlines()):
        fid = f"tu-{i}"
        req.sources.append({"fragment_id": fid, "page": i + 1, "start_offset": 0,
                            "end_offset": len(line), "text": line})
        fragments[fid] = SimpleNamespace(id=fid, document_id="tu", page=i+1,
                                         text=line, block_type="paragraph")
    obligation, = build_obligations(req)
    payload = {"tu_requirement": {}, "znp_candidates": [], "obligations": [{"id": obligation.id}]}
    catalog = add_review_catalog(payload, req, [], fragments, {"tu":"tu","znp":"znp"},
                                 candidate_field="znp_candidates", requirement_field="tu_requirement",
                                 obligation_ranges=True)
    assert [catalog[k].text for k in payload["obligations"][0]["range_ids"]] == req.text.splitlines()


def test_targeted_tools_return_only_new_candidates_for_requested_claim():
    import json
    from types import SimpleNamespace
    from app.requirements.matching_tools import TargetedTools
    rows = [{"clause_id": str(i), "obligation_ids": ["c1" if i != 5 else "c2"]}
            for i in range(6)]
    atoms = {str(i): SimpleNamespace(text=f"evidence {i}") for i in range(6)}
    tools = TargetedTools(rows, atoms, {"c1":"first", "c2":"second"}, [rows[0]])
    result = tools.execute("search_claim_evidence", json.dumps({"claim_id":"c1"}))
    assert [r["atom_id"] for r in result["candidates"]] == ["1","2","3"]
    assert tools.execute("search_claim_evidence", '{"claim_id":"c1"}') == {"error":"duplicate_call"}
    assert tools.execute("search_claim_evidence", '{"claim_id":"foreign"}') == {"error":"unknown_claim"}
    assert "5" not in {row["clause_id"] for row in tools.selected_rows()}


def test_native_targeted_finalization_only_discloses_requested_candidates():
    import json
    from types import SimpleNamespace
    from app.requirements.matching_tools import complete_targeted
    rows = [{"clause_id": str(i), "obligation_ids": ["claim"]} for i in range(8)]
    atoms = {str(i): SimpleNamespace(text=f"evidence {i}") for i in range(8)}
    def packet(selected):
        return {"phase": "targeted", "znp_candidates": selected}
    class AI:
        def complete_tool_selection(self, *, system_prompt, user_prompt, tools):
            assert [r["clause_id"] for r in json.loads(user_prompt)["znp_candidates"]] == ["0","1"]
            return {"tool_calls":[{"id":"call1", "type":"function", "function":{
                "name":"search_claim_evidence", "arguments":'{"claim_id":"claim"}'}}]}
        def complete_json(self, *, system_prompt, user_prompt):
            payload = json.loads(user_prompt)
            assert [r["clause_id"] for r in payload["znp_candidates"]] == ["0","1","2","3","4"]
            assert payload["tool_results"][0]["result"]["candidates"] == [
                {"atom_id": "2"}, {"atom_id": "3"}, {"atom_id": "4"}]
            return {"links":[],"no_links":[]}
    reply, selected = complete_targeted(AI(), "prompt", packet, rows, atoms, {"claim":"requirement"})
    assert len(selected) == 5 and reply["links"] == []


def test_explicit_missing_approval_cannot_satisfy_completed_approval_requirement():
    from app.requirements.coverage import validate_coverage_response
    req = requirement("Согласование проекта должно быть получено.")
    obligation, = build_obligations(req)
    text = "Согласование проекта не получено."
    evidence = [{"link_id":"e1", "clause_number":"1", "tu_quote":req.text,
                 "quote":text, "atom_text":text, "warnings":[], "scope_consistent":True}]
    response = {"covered":True, "object_consistent":True, "evidence_ids":["e1"], "reasoning":"yes"}
    result = validate_coverage_response(req, obligation, evidence, response)
    assert result["status"] == "needs_review"
    assert "approval_not_obtained" in result["blocking_reasons"]


def test_duplicate_audit_pair_does_not_invalidate_other_candidate():
    from app.requirements.coverage import assess_conflicts
    req = requirement("Предусмотреть насос Н-1.")
    obligation, = build_obligations(req)
    candidates = [{"atom_id": aid, "text": req.text, "obligation_ids":[obligation.id]}
                  for aid in ("a","b")]
    class AI:
        def complete_json(self, **kwargs):
            def decision(aid):
                return {"atom_id":aid,"obligation_id":obligation.id,"status":"cleared","reasoning":"checked"}
            return {"conflicts":[], "uncertain_ids":[], "decisions":[decision("a"),decision("a"),decision("b")]}
    _, uncertain, _, errors = assess_conflicts(req, candidates, AI())
    assert uncertain == ["a"]
    assert {row["atom_id"] for row in errors} == {"a"}


def test_table_warning_stays_with_affected_independent_prescription():
    from types import SimpleNamespace
    from app.documents.parser import TABLE_REVIEW
    lines = ["Предусмотреть насос Н-1.", "Предусмотреть датчик Д-1."]
    req = requirement("\n".join(lines))
    req.warnings = [TABLE_REVIEW]
    req.sources = []
    fragments = {}
    for i, line in enumerate(lines):
        fid = f"f{i}"
        fragments[fid] = SimpleNamespace(id=fid, document_id="tu", page=i+1,
            text=line, block_type="paragraph", extraction_method="text",
            container_id=TABLE_REVIEW + ":2" if i else None)
        req.sources.append({"fragment_id":fid,"page":i+1,"start_offset":0,"end_offset":len(line),"text":line})
    first, second = build_obligations(req, fragments=fragments)
    assert not first.uncertain_scope and second.uncertain_scope
    assert first.local_source_risks[0]["source_ids"] == ["f1"]


def test_standard_profile_can_opt_into_targeted_without_expert_matching():
    from app.requirements.operation_profile import new_profile, profile_config
    profile = new_profile("standard", use_targeted_tools=True)
    assert profile["use_targeted_tools"] is True and profile["use_tools"] is False
    assert profile_config(profile).deepseek_thinking == "disabled"
    assert not new_profile("standard")["use_targeted_tools"]


def test_native_targeted_does_not_count_hidden_pairs_as_reviewed():
    import json
    from app.ai.embeddings import EmbeddingService
    from app.requirements.znp_first import ZnPFirstAgent
    from test_znp_first import atom
    req = requirement("Предусмотреть насос Н-1.")
    obligation, = build_obligations(req)
    candidates = [atom(i, f"Насос Н-1. Кандидат {i}.") for i in range(8)]
    atoms = {candidate.id: candidate for candidate in candidates}
    rows = [{"clause_id": key, "obligation_ids":[obligation.id]} for key in atoms]
    class AI:
        def complete_tool_selection(self, *, system_prompt, user_prompt, tools):
            payload = json.loads(user_prompt)
            visible = [r["atom_id"] for r in payload["znp_candidates"]]
            assert visible == list(atoms)[:2]
            return {"content": '{"no_tools":true}'}
        def complete_json(self, *, system_prompt, user_prompt):
            visible = [r["atom_id"] for r in json.loads(user_prompt)["znp_candidates"]]
            # A hidden atom must not be accepted even if the model invents its ID.
            return {"links":[],"no_links":[
                {"atom_id":aid,"obligation_id":obligation.id}
                for aid in [*visible, candidates[-1].id]]}
    agent = ZnPFirstAgent(ai_client=AI(), embedder=EmbeddingService(enabled=False),
                          use_targeted_tools=True, batch_size=6)
    result = agent._judge_targeted_adaptive(req, rows, atoms)
    assert result["checked_ids"] == set(list(atoms)[:2])
    batch, answer = result["answers"][0]
    assert agent._targeted_pair_results(batch, answer) == {
        (obligation.id, aid) for aid in list(atoms)[:2]}


def test_multi_fragment_claim_rejects_stale_source():
    from types import SimpleNamespace
    from app.requirements.evidence_ranges import add_review_catalog
    req = requirement("Предусмотреть насос Н-1\nс приводом 150 кВт.")
    req.sources = []
    fragments = {}
    for i, line in enumerate(req.text.splitlines()):
        fid = f"tu-{i}"
        req.sources.append({"fragment_id":fid,"page":i+1,"start_offset":0,"end_offset":len(line),"text":line})
        fragments[fid] = SimpleNamespace(id=fid,document_id="tu",page=i+1,
                                         text=line if i == 0 else line.replace("150","160"),
                                         block_type="paragraph")
    obligation, = build_obligations(req)
    payload = {"tu_requirement":{}, "znp_candidates":[], "obligations":[{"id":obligation.id}]}
    add_review_catalog(payload, req, [], fragments, {"tu":"tu","znp":"znp"},
                       candidate_field="znp_candidates", requirement_field="tu_requirement", obligation_ranges=True)
    assert not payload["obligations"][0]["range_ids"]


def test_malformed_native_selection_is_reported_without_aborting_other_batches():
    from app.ai.embeddings import EmbeddingService
    from app.requirements.znp_first import ZnPFirstAgent
    from test_znp_first import atom
    req = requirement("Предусмотреть насос Н-1.")
    obligation, = build_obligations(req)
    atoms = {a.id: a for a in [atom(i) for i in range(4)]}
    rows = [{"clause_id": key, "obligation_ids":[obligation.id]} for key in atoms]
    class AI:
        def complete_tool_selection(self, **kwargs):
            return {"content":"not JSON"}
    agent = ZnPFirstAgent(ai_client=AI(), embedder=EmbeddingService(enabled=False),
                          use_targeted_tools=True)
    result = agent._judge_targeted_adaptive(req, rows, atoms)
    assert result["invalid_response"] is True
    assert result["checked_ids"] == set()
    assert result["failed_ids"] == set(atoms)


def test_malformed_native_selection_preserves_successful_next_batch():
    import json
    from app.ai.embeddings import EmbeddingService
    from app.requirements.znp_first import ZnPFirstAgent
    from test_znp_first import atom

    req = requirement("Предусмотреть насос Н-1.")
    obligation, = build_obligations(req)
    atoms = {a.id: a for a in [atom(i) for i in range(2)]}
    rows = [{"clause_id": key, "obligation_ids": [obligation.id]} for key in atoms]

    class AI:
        calls = 0

        def complete_json(self, **kwargs):
            response = self.complete_tool_selection(**kwargs)
            try:
                return json.loads(response["content"])
            except ValueError:
                return {"invalid": True}

        def complete_tool_selection(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return {"content": "not JSON"}
            return {"content": json.dumps({"links": [], "no_links": [
                {"atom_id": rows[1]["clause_id"], "obligation_id": obligation.id}
            ]})}

    ai = AI()
    agent = ZnPFirstAgent(ai_client=ai, embedder=EmbeddingService(enabled=False),
                          use_targeted_tools=True)
    # Force independent batches to isolate recovery from batch sizing.
    agent._targeted_batches = lambda candidates: [[row] for row in candidates]
    result = agent._judge_targeted_adaptive(req, rows, atoms)
    assert ai.calls == result["requests"] == 2
    assert result["invalid_response"] is True
    assert result["failed_ids"] == {rows[0]["clause_id"]}
    assert result["checked_ids"] == {rows[1]["clause_id"]}
    assert len(result["answers"]) == 1
    batch, answer = result["answers"][0]
    assert agent._targeted_pair_results(batch, answer) == {
        (obligation.id, rows[1]["clause_id"])}


def test_targeted_gap_routing_respects_claim_scope_and_remaining_limit():
    from types import SimpleNamespace
    from app.requirements.matching_tools import TargetedTools, targeted_gap_calls
    rows = [{"clause_id": "a", "obligation_ids": ["one"]},
            {"clause_id": "b", "obligation_ids": ["two"]},
            {"clause_id": "hidden-one", "obligation_ids": ["one"]},
            {"clause_id": "hidden-two", "obligation_ids": ["two"]}]
    atoms = {r["clause_id"]: SimpleNamespace(text="unrelated note") for r in rows}
    tools = TargetedTools(rows, atoms, {"one": "Насос Н-1.", "two": "Котёл К-2."}, rows[:2])
    packet = {"znp_candidates": [{"atom_id": "a", "text": "Примечание"},
                                 {"atom_id": "b", "text": "Примечание"}]}
    assert not targeted_gap_calls(packet, tools, [], 0)
    planned = targeted_gap_calls(packet, tools, [], 1)
    assert len(planned) == 1
    assert planned[0]["name"] == "search_claim_evidence"
    result = tools.execute(planned[0]["name"], planned[0]["arguments"])
    assert [r["atom_id"] for r in result["candidates"]] == ["hidden-one"]
    assert tools.more_candidate_claim_ids() == ["two"]


def test_targeted_recovery_verifies_disclosed_search_candidate_but_not_hidden_pairs():
    import json
    from types import SimpleNamespace
    from app.requirements.matching_tools import TargetedTools, targeted_recovery_calls

    rows = [{"clause_id": aid, "obligation_ids": ["claim"]} for aid in ("a", "b")]
    rows.append({"clause_id": "foreign", "obligation_ids": ["other"]})
    atoms = {aid: SimpleNamespace(text=text, context_sources=[]) for aid, text in
             (("a", "Служебное примечание"), ("b", "Насос Н-1: давление 99 (единица не указана)."),
              ("foreign", "Насос Н-1: давление 6 МПа."))}
    claims = {"claim": "Насос Н-1: давление 6 МПа."}
    tools = TargetedTools(rows, atoms, claims, rows[:1])
    packet = {"znp_candidates": [{"atom_id": "a", "text": atoms["a"].text}]}
    args = lambda aid: json.dumps({"claim_id": "claim", "atom_id": aid})
    assert tools.execute("verify_params", args("b"), local=True)["error"] == "candidate_outside_claim_scope"
    outputs = []
    for call in targeted_recovery_calls(packet, tools, outputs, 2):
        outputs.append({"name": call["name"], "result": tools.execute(call["name"], call["arguments"], local=True)})
    assert [o["name"] for o in outputs] == ["search_claim_evidence", "verify_params"]
    assert outputs[1]["result"]["atom_id"] == "b"
    assert outputs[1]["result"]["analysis"]["comparison_status"] == "unknown"
    assert tools.execute("verify_params", args("foreign"), local=True)["error"] == "candidate_outside_claim_scope"
    assert tools.execute("verify_params", args("b"))["error"] == "candidate_outside_claim_scope"
