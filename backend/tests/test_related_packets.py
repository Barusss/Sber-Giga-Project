from app.requirements.grouped_matching import merge_related_groups


def test_merge_adjacent_direct_candidates_only():
    def block(atom, direct, context=()):
        def candidates(ids):
            return [{"requirement_id": i} for i in ids]
        return [atom], [(atom, candidates(direct), candidates(context))]

    groups = [block(1, "ab"), block(2, "bc"), block(3, "c"), block(4, "d", "c"),
              ([5], []), block(6, "d")]
    merged = list(merge_related_groups(groups, lambda rows: "budget" if len(rows) > 2 else None))
    assert [entries for entries, _ in merged] == [[1, 2], [3], [4], [5], [6]]
    assert [r for _, rows in merged for r in rows] == [r for _, rows in groups for r in rows]


def test_compact_sources_keep_distinct_metadata_and_inline_unique_text():
    import json
    from types import SimpleNamespace
    from app.requirements.stage_batching import StageJob, prepare_stage_request
    from test_compact_payload import expand_records, expand_text

    req = SimpleNamespace(id="req", section_path="", clause_number="1")
    points = SimpleNamespace(context=lambda r: {})
    shared = "Общий текст без сокращений. " * 12
    jobs = [StageJob(str(i), req, {"source_fragments": [{"text": shared, "page": i}],
            "text": "Индивидуальный фрагмент " * 4 + str(i)}, 100) for i in range(10)]
    plain, _ = prepare_stage_request("targeted", jobs, points)
    packed, ids = prepare_stage_request("targeted", jobs, points, compact_format=True)
    data = ids.decode(expand_records(json.loads(packed)))
    assert list(data["text_pool"].values()) == [shared]
    assert [expand_text(j["data"], data["text_pool"]) for j in data["stage_jobs"]] == [
        j.payload for j in jobs]
    assert len(packed.encode()) < len(plain.encode())


def test_tool_finalization_shares_znp_without_cross_claim_decisions():
    import json
    from app.ai.embeddings import EmbeddingService
    from app.requirements.coverage import build_obligations
    from app.requirements.stage_batching import PointContext
    from app.requirements.znp_first import ZnPFirstAgent
    from test_znp_first import atom, requirement
    from test_compact_payload import expand_records

    reqs = [requirement("Предусмотреть насос."), requirement("Предусмотреть датчик.")]
    reqs[1].id = "tu-2"
    source = atom(1, "Предусмотреть насос и датчик с необходимой арматурой.")
    claims = [build_obligations(r)[0].id for r in reqs]
    prepared = [(r, None, ([{"clause_id": source.id, "obligation_ids": [oid]}], 1))
                for r, oid in zip(reqs, claims)]

    class AI:
        calls = 0

        def complete_json(self, *, system_prompt, user_prompt):
            self.calls += 1
            payload = expand_records(json.loads(user_prompt))
            jobs = payload["stage_jobs"]
            assert len(jobs) == 2
            assert user_prompt.count(source.text) == 1
            pairs = [{"atom_id": j["data"]["znp_candidates"][0]["atom_id"],
                      "obligation_id": j["data"]["obligations"][0]["id"]} for j in jobs]
            return {"results": [{"job_id": j["job_id"], "response": {
                "links": [pairs[1-i]], "no_links": pairs}} for i, j in enumerate(jobs)]}

    ai = AI()
    agent = ZnPFirstAgent(ai_client=ai, embedder=EmbeddingService(enabled=False),
                          batch_stages=True, compact_format=True, use_targeted_tools=True)
    results = agent._shared_targeted(prepared, PointContext(reqs), {source.id: source})
    assert ai.calls == 1
    for r, claim in zip(reqs, claims):
        rows, reply = results[f"{r.id}:targeted:0"]
        assert reply["links"] == []
        assert reply["no_links"] == [{"atom_id": source.id, "obligation_id": claim}]


def test_targeted_retry_contains_only_missing_job():
    import json
    from app.requirements.stage_batching import PointContext, StageJob, run_stage_jobs
    from test_znp_first import requirement

    req = requirement()
    jobs = [StageJob(str(i), req, {"znp_candidates": [{"atom_id": "shared"}],
            "ordinal": i}, 180) for i in range(2)]

    class AI:
        calls = []

        def complete_json(self, *, system_prompt, user_prompt):
            rows = json.loads(user_prompt)["stage_jobs"]
            self.calls.append([j["data"]["ordinal"] for j in rows])
            return {"results": [{"job_id": rows[0]["job_id"], "response": {"links": []}}]}

    ai = AI()
    replies = run_stage_jobs("targeted", jobs, PointContext([req]), "", ai, compact_format=True)
    assert ai.calls == [[0, 1], [1]]
    assert replies == {"0": {"links": []}, "1": {"links": []}}


def test_contradiction_batches_share_candidates_preserve_pair_scope():
    from types import SimpleNamespace
    from app.requirements.stage_batching import StageJob, PointContext, stage_batches
    from test_znp_first import requirement

    reqs = [requirement() for _ in range(4)]
    for i, req in enumerate(reqs):
        req.id = str(i)
        req.clause_number = str(i + 1)
    jobs = [StageJob(str(i), req, {"candidates": [
        {"atom_id": str(i % 2), "obligation_ids": [str(i)]}]}, 180)
            for i, req in enumerate(reqs)]
    config = SimpleNamespace(grouped_output_target=460,
                              requirements_grouped_context_tokens=128000, deepseek_max_tokens=1000)
    batches = list(stage_batches("contradictions", jobs, PointContext(reqs), "",
                                 compact_format=True, config=config))
    assert [[j.id for j in batch] for batch, fits in batches] == [["0", "2"], ["1", "3"]]
    assert all(fits for batch, fits in batches)
    assert [j.payload["candidates"][0]["obligation_ids"] for j in jobs] == [[str(i)] for i in range(4)]


def test_conflict_pair_budget_keeps_every_candidate():
    from app.requirements.coverage import conflict_batches
    candidates = [{"atom_id": str(i), "obligation_ids": ["one", "two"]} for i in range(5)]
    batches = list(conflict_batches(candidates, 2, 920))
    assert [len(b) for b in batches] == [2, 2, 1]
    assert [row for b in batches for row in b] == candidates


def test_reuse_negative_coverage_only_for_unchanged_obligation():
    from app.requirements.coverage import (build_obligations, retain_unchanged_coverage,
                                           validate_coverage_response)
    from test_znp_first import requirement
    req = requirement("Предусмотреть насос Н-1. Предусмотреть датчик Д-1.")
    pump, sensor = build_obligations(req)

    def entry(claim, key):
        return {"link_id": key, "clause_number": "1", "tu_quote": claim.text,
                "quote": claim.text, "atom_text": claim.text, "obligation_id": claim.id,
                "relation": "supports"}
    before = [entry(pump, "p"), entry(sensor, "s")]
    after = before + [entry(sensor, "s2")]
    previous = [validate_coverage_response(req, claim, before, {
        "covered": False, "object_consistent": True, "evidence_ids": [],
        "reasoning": "Недостаточно данных"}) for claim in (pump, sensor)]
    retained = retain_unchanged_coverage(req, [pump, sensor], before, after, previous)
    assert set(retained) == {pump.id}
    assert retained[pump.id]["status"] == "needs_review"
    previous[0]["checked"] = False
    assert not retain_unchanged_coverage(req, [pump, sensor], before, after, previous)


def test_reference_catalog_routes_numbers_but_keeps_negations_and_signals():
    from app.requirements.coverage import build_obligations, route_reference_catalog_audit
    from test_znp_first import requirement
    req = requirement('Постановления Правительства РФ:\nот 01.01.2020 № 101 «Правила устройства»;\nот 02.02.2021 № 202 «Правила эксплуатации».')
    obligations = build_obligations(req)
    assert len(obligations) == 2
    rows = [{"atom_id": str(i), "text": t} for i, t in enumerate([
        "Применяется постановление от 01.01.2019 № 101.",
        "Учитывается постановление № 303.",
        "Постановления не применяются.",
        "Сигнал модели.", "Дополнительный пункт."])]
    result = route_reference_catalog_audit(req, rows, {"3"})
    assert [r["atom_id"] for r in result] == ["0", "2", "3"]
    assert result[0]["obligation_ids"] == [obligations[0].id]
    assert result[1:] == rows[2:4]
    req.text += "\nПредусмотреть насос."
    assert route_reference_catalog_audit(req, rows) == rows


def test_matching_fills_remaining_space_across_related_packets():
    def block(ids):
        return ids, [(i, [{"requirement_id": "shared"}], []) for i in ids]
    groups = [block([1, 2]), block([3, 4, 5]), block([6])]
    merged = list(merge_related_groups(groups, lambda rows: "budget" if len(rows) > 3 else None))
    assert [entries for entries, _ in merged] == [[1, 2, 3], [4, 5, 6]]
    assert [row for _, rows in merged for row in rows] == [row for _, rows in groups for row in rows]


def test_affinity_groups_use_all_candidate_ids():
    from app.requirements.stage_batching import related_index_groups
    sets = [["a", "b"], ["b", "c"], ["c"], ["d"], ["a"]]
    groups = list(related_index_groups(sets, limit=3))
    assert groups == [[0, 1, 2], [3], [4]]
    assert sorted(i for group in groups for i in group) == list(range(5))


def test_targeted_no_tools_marker_accepts_commentary_not_textual_calls():
    import pytest
    from app.ai.deepseek import DeepSeekResponseError
    from app.requirements.matching_tools import validate_targeted_selection, targeted_selection_status
    for prose in ("No tools are needed.\n\n", "Источник доступен полностью.\n"):
        message = {"content": prose + '{"no_tools":true}'}
        assert targeted_selection_status(message) == "no_tools"
        assert "tool_calls" not in validate_targeted_selection(message)
    for content in ('<invoke name="search_claim_evidence">\n{"no_tools":true}',
                    '{"tool_calls":[]}\n{"no_tools":true}',
                    'No tools. {"no_tools":false}'):
        with pytest.raises(DeepSeekResponseError):
            validate_targeted_selection({"content": content})


def test_normative_guidance_numbers_are_not_interchangeable():
    from app.requirements.tools import tool_verify_engineering_params, _extract_normative_codes
    tu = "Санитарно-защитная зона устанавливается по МР 1.1.1.03358-24."
    wrong = "Санитарно-защитная зона устанавливается по МР 2.1.1.0358-24."
    assert _extract_normative_codes(tu) == {"мр 1.1.1.03358-24"}
    mismatch = tool_verify_engineering_params(tu, wrong)
    assert not mismatch["supports_safe"]
    assert "missing" in mismatch["mismatch_types"]
    assert tool_verify_engineering_params(tu, tu)["supports_safe"]
    assert _extract_normative_codes("МУК 4.2.1234-20 и МУ 2.1.1.1234-20") == {
        "мук 4.2.1234-20", "му 2.1.1.1234-20"}


def test_display_uses_coverage_selected_evidence():
    from app.requirements.znp_first import select_display_evidence
    wrong = {"link_id": "unselected", "relation": "supports", "quote": "Видеонаблюдение"}
    good = {"link_id": "selected", "relation": "partial", "quote": "Молниезащита"}
    assert select_display_evidence([wrong, good], {"selected"}) is good
    assert select_display_evidence([wrong, good], set()) is wrong
    assert select_display_evidence([], set()) is None
