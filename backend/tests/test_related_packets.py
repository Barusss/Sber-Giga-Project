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
