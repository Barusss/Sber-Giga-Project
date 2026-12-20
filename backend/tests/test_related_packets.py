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
