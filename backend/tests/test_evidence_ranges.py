"""Synthetic tests of exact range provenance; no API requests."""
import pytest

from app.requirements.evidence_ranges import make_range, resolve_selection


def fixture():
    raw = "Условие: " + "а" * 601 + "\nНе допускается отключение."
    fragments = {"f": {"id": "f", "document_id": "d", "page": 2,
                       "block_type": "paragraph", "text": raw}}
    owner = {"id": "owner", "sources": [{"fragment_id": "f", "page": 2,
              "start_offset": 0, "end_offset": len(raw), "text": raw}]}
    return owner, fragments, raw


def test_long_multiline_range_is_exact_and_not_truncated():
    owner, fragments, raw = fixture()
    entry = make_range(owner, "tu", "d", fragments, "f", 0, len(raw))
    assert len(entry.text) > 600 and entry.text == raw
    assert resolve_selection([entry.id], {entry.id: entry}, owner, "tu", "d", fragments) == [entry]


def test_multiple_ranges_are_returned_separately():
    owner, fragments, raw = fixture()
    entries = [make_range(owner, "tu", "d", fragments, "f", lo, hi)
               for lo, hi in [(0, 7), (raw.index("Не допускается"), len(raw))]]
    assert resolve_selection([e.id for e in entries], {e.id: e for e in entries},
                             owner, "tu", "d", fragments) == entries


@pytest.mark.parametrize("invalid", [[], ["unknown"], [None], [True]])
def test_invalid_range_ids_rejected(invalid):
    owner, fragments, raw = fixture()
    entry = make_range(owner, "tu", "d", fragments, "f", 0, len(raw))
    with pytest.raises(ValueError):
        resolve_selection(invalid, {entry.id: entry}, owner, "tu", "d", fragments)


def test_foreign_owner_side_document_duplicate_and_changed_source_rejected():
    owner, fragments, raw = fixture()
    entry = make_range(owner, "tu", "d", fragments, "f", 0, len(raw))
    catalog = {entry.id: entry}
    for ids, o, side, doc in [
        ([entry.id], {**owner, "id": "other"}, "tu", "d"),
        ([entry.id], owner, "znp", "d"),
        ([entry.id], owner, "tu", "other"),
        ([entry.id, entry.id], owner, "tu", "d"),
    ]:
        with pytest.raises(ValueError):
            resolve_selection(ids, catalog, o, side, doc, fragments)
    fragments["f"]["text"] = raw + " Дополнение."
    with pytest.raises(ValueError):
        resolve_selection([entry.id], catalog, owner, "tu", "d", fragments)


@pytest.mark.parametrize("role", ["heading", "page_furniture", "toc", None])
def test_context_is_not_a_standalone_evidence_range(role):
    owner, fragments, raw = fixture()
    fragments["f"]["block_type"] = role
    entry = make_range(owner, "tu", "d", fragments, "f", 0, len(raw))
    assert entry.role == "context"
    with pytest.raises(ValueError):
        resolve_selection([entry.id], {entry.id: entry}, owner, "tu", "d", fragments)


def test_context_only_and_outside_direct_source_rejected():
    owner, fragments, raw = fixture()
    owner["context_sources"] = owner.pop("sources")
    with pytest.raises(ValueError):
        make_range(owner, "tu", "d", fragments, "f", 0, len(raw))
    owner["sources"] = owner["context_sources"]
    for start, end in [(True, 6), (0, len(raw)+1), (3, 3), (-1, 4)]:
        with pytest.raises(ValueError):
            make_range(owner, "tu", "d", fragments, "f", start, end)

def comparison_fixture(*, long=False, znp_value=150):
    from types import SimpleNamespace
    from test_znp_first import requirement, atom

    tu = requirement("1.1. Предусмотреть мощность 150 кВт.")
    zn = atom(1, f"2.1. Предусмотреть мощность {znp_value} кВт."
              + ("\nОписание оборудования. " * 40 if long else ""))
    fragments = {}
    for side, owner, fid in (("tu", tu, "tu-fragment"), ("znp", zn, "znp-fragment")):
        owner.fragment_id = fid
        owner.page = 1
        owner.fragment_text = owner.text
        owner.sources = [{"fragment_id": fid, "page": 1, "start_offset": 0,
                          "end_offset": len(owner.text), "text": owner.text}]
        fragments[fid] = SimpleNamespace(id=fid, document_id=side, page=1,
                                          text=owner.text, block_type="paragraph",
                                          container_id=None)
    return tu, zn, fragments


def test_matching_v2_long_range_reaches_common_link_gate_and_coverage():
    import json
    from app.ai.embeddings import EmbeddingService
    from app.requirements.znp_first import ZnPFirstAgent
    from test_znp_first import PositiveAI

    class Select(PositiveAI):
        def complete_json(self, *, system_prompt, user_prompt):
            packet = json.loads(user_prompt)
            if "znp_atoms" in packet:
                assert packet["evidence_version"] == 2
                z = packet["znp_atoms"][0]
                t = packet["tu_candidates"]["tu-1"]
                return {"links": [{"atom_id": z["id"], "role": "technical",
                                   "role_reason": "Технический текст", "search_more": False,
                                   "links": [{"requirement_id": "tu-1", "relation": "supports",
                                              "tu_range_id": t["range_ids"][0],
                                              "znp_range_id": z["range_ids"][0],
                                              "confidence": .95}]}]}
            return super().complete_json(system_prompt=system_prompt, user_prompt=user_prompt)

    tu, zn, fragments = comparison_fixture(long=True)
    agent = ZnPFirstAgent(ai_client=Select(), embedder=EmbeddingService(enabled=False),
                          grouped_matching=True, evidence_version=2, targeted_enabled=False)
    agent.bind_source_document("znp", fragments, tu_document_id="tu")
    result = agent.verify_all([tu], [zn])
    row = result.checked_requirements[0]
    match = row.validation_details["matches"][0]
    assert match["quote"] == zn.text and len(match["quote"]) > 600
    assert match["evidence_ranges"][1]["text"] == zn.text
    assert match["evidence_ranges"][1]["start_offset"] == 0
    assert result.trace_info["comparison_stages"]["coverage"]["checked"] == 1


def test_range_packet_rejects_wrong_owner_and_preserves_aliases():
    from app.requirements.grouped_matching import build_payload, resolve_source_quotes
    from app.requirements.compact_payload import LocalIds
    from app.requirements.znp_first import ZnPFirstAgent

    tu, zn, fragments = comparison_fixture()
    candidate = {"requirement_id": tu.id, "clause_number": tu.clause_number,
                 "text": tu.text, "sources": tu.sources}
    catalog = {}
    packet = build_payload([(zn, [candidate], [])], fragments,
                           range_documents={"tu": "tu", "znp": "znp"}, range_catalog=catalog)
    t = packet["tu_candidates"][tu.id]["range_ids"][0]
    z = packet["znp_atoms"][0]["range_ids"][0]
    ids = LocalIds()
    encoded = ids.encode(packet)
    reply = {"links": [{"atom_id": encoded["znp_atoms"][0]["id"], "links": [{
        "requirement_id": next(iter(encoded["tu_candidates"])), "relation": "supports",
        "tu_range_id": t, "znp_range_id": z}]}]}
    decoded = ids.decode(reply)
    resolve_source_quotes(decoded, packet, range_catalog=catalog)
    selected = decoded["links"][0]["links"][0]
    assert ZnPFirstAgent._validated_link(zn, tu, selected, 1, fragments_by_id=fragments,
                                        znp_document_id="znp")["evidence_ranges"]
    for wrong in (t, "foreign", None):
        proposal = {"requirement_id": tu.id, "relation": "supports",
                    "tu_range_id": t, "znp_range_id": wrong,
                    "tu_quote": tu.text, "znp_quote": zn.text}
        resolve_source_quotes({"links": [{"atom_id": zn.id, "links": [proposal]}]},
                              packet, range_catalog=catalog)
        assert ZnPFirstAgent._validated_link(zn, tu, proposal, 1,
                                             fragments_by_id=fragments) is None


def test_targeted_and_audit_resolve_ranges_with_same_provenance():
    import json
    from app.ai.embeddings import EmbeddingService
    from app.requirements.znp_first import ZnPFirstAgent
    from app.requirements.coverage import assess_conflicts

    tu, zn, fragments = comparison_fixture(znp_value=200)

    class Select:
        def complete_json(self, *, system_prompt, user_prompt):
            packet = json.loads(user_prompt)
            if "znp_candidates" in packet:
                target, rows, field = packet["tu_requirement"], packet["znp_candidates"], "links"
            else:
                target, rows, field = packet["requirement"], packet["candidates"], "conflicts"
            z = rows[0]
            return {field: [{"atom_id": z["atom_id"], "relation": "conflicts",
                             "tu_range_id": target["range_ids"][0],
                             "znp_range_id": z["range_ids"][0],
                             "confidence": .95, "reasoning": "Разные мощности"}],
                    "uncertain_ids": []}

    model = Select()
    agent = ZnPFirstAgent(ai_client=model, embedder=EmbeddingService(enabled=False),
                          evidence_version=2)
    agent.bind_source_document("znp", fragments, tu_document_id="tu")
    reply = agent._judge_targeted(tu, [{"clause_id": zn.id}], {zn.id: zn})
    link = agent._validated_link(zn, tu, reply["links"][0], 1,
                                  fragments_by_id=fragments, znp_document_id="znp")
    assert link["evidence_ranges"][1]["text"] == zn.text
    candidate = {"atom_id": zn.id, "clause_number": zn.clause_number, "text": zn.text,
                 "sources": zn.sources, "context_sources": [],
                 "fragment_id": zn.fragment_id, "page": zn.page}
    confirmed, uncertain, _, errors = assess_conflicts(tu, [candidate], model,
        fragments=fragments, range_documents={"tu": "tu", "znp": "znp"})
    assert confirmed and confirmed[0]["evidence_ranges"][1]["id"] == link["evidence_ranges"][1]["id"]
    assert not uncertain and not errors


def test_public_range_revalidation_never_remaps_changed_source():
    from app.requirements.evidence_ranges import public_range, restore_public_pair

    tu, zn, fragments = comparison_fixture()
    pair = [make_range(owner, side, side, fragments, owner.fragment_id, 0, len(owner.text))
            for side, owner in (("tu", tu), ("znp", zn))]
    records = [public_range(entry) for entry in pair]
    assert restore_public_pair(records, tu, zn, fragments, "znp") == tuple(pair)
    fragments[zn.fragment_id].text += " Другая редакция."
    assert restore_public_pair(records, tu, zn, fragments, "znp") is None


def test_exact_narrowing_and_shadow_only_for_complete_identical_statement():
    from app.requirements.evidence_ranges import narrow_range
    from app.requirements.coverage import build_obligations, matching_shadow
    from app.requirements.znp_first import ZnPFirstAgent

    tu, zn, fragments = comparison_fixture()
    pair = [make_range(owner, side, side, fragments, owner.fragment_id, 0, len(owner.text))
            for side, owner in (("tu", tu), ("znp", zn))]
    quote = "Предусмотреть мощность 150 кВт."
    narrowed = [narrow_range(entry, quote) for entry in pair]
    assert all(entry and entry.text == quote and entry.start_offset == 5 for entry in narrowed)
    assert narrow_range(pair[1], "Придуманный факт") is None
    long_tu, long_zn, long_fragments = comparison_fixture(long=True)
    long_entry = make_range(long_zn, "znp", "znp", long_fragments, long_zn.fragment_id, 0, len(long_zn.text))
    assert narrow_range(long_entry, "Описание оборудования.") is None

    proposal = {"requirement_id": tu.id, "relation": "supports", "confidence": .95,
                "tu_quote": tu.text, "znp_quote": zn.text, "_resolved_ranges": pair}
    # Use the real catalogue resolver; do not rely on a fabricated range payload.
    from app.requirements.grouped_matching import build_payload, resolve_source_quotes
    catalog = {}
    packet = build_payload([(zn, [{"requirement_id": tu.id, "clause_number": tu.clause_number,
                                   "text": tu.text, "sources": tu.sources}], [])], fragments,
                           range_documents={"tu": "tu", "znp": "znp"}, range_catalog=catalog)
    proposal.pop("_resolved_ranges")
    proposal.update(tu_range_id=packet["tu_candidates"][tu.id]["range_ids"][0],
                    znp_range_id=packet["znp_atoms"][0]["range_ids"][0])
    resolve_source_quotes({"links": [{"atom_id": zn.id, "links": [proposal]}]},
                          packet, range_catalog=catalog)
    link = ZnPFirstAgent._validated_link(zn, tu, proposal, 1, fragments_by_id=fragments,
                                         znp_document_id="znp")
    assert link is not None
    obligation = build_obligations(tu)[0]
    assert matching_shadow(tu, obligation, [link])["would_fulfill"]
    assert matching_shadow(tu, obligation, [{**link, "quote": "Иной факт"}]) is None
    tu.context_sources = tu.sources
    assert matching_shadow(tu, obligation, [link]) is None


def test_sibling_warning_localized_only_with_exact_source_and_retained_on_sibling():
    from types import SimpleNamespace
    from app.documents.parser import TABLE_REVIEW
    from app.requirements.coverage import build_obligations, blocking_coverage_warnings
    from test_znp_first import requirement

    lines = ["1.1. Требования к оборудованию:", "- Предусмотреть мощность 150 кВт.",
             "- Предусмотреть резервное питание."]
    tu = requirement("\n".join(lines))
    tu.warnings = [TABLE_REVIEW]
    fragments = {}
    tu.sources = []
    for i, line in enumerate(lines):
        fid = f"f{i}"
        fragments[fid] = SimpleNamespace(id=fid, document_id="tu", page=1, text=line,
                                         block_type="paragraph", extraction_method="text",
                                         container_id=TABLE_REVIEW + ":2" if i == 2 else None)
        tu.sources.append({"fragment_id": fid, "page": 1, "start_offset": 0,
                           "end_offset": len(line), "text": line})
    first, second = build_obligations(tu, fragments=fragments)
    assert not first.uncertain_scope and second.uncertain_scope
    assert first.local_source_risks[0]["source_ids"] == ["f2"]
    entry = {"warnings": [TABLE_REVIEW], "tu_warnings": [TABLE_REVIEW], "znp_warnings": []}
    assert blocking_coverage_warnings(entry, first) == []
    assert blocking_coverage_warnings(entry, second) == [TABLE_REVIEW]
    assert blocking_coverage_warnings({**entry, "znp_warnings": [TABLE_REVIEW]}, first) == [TABLE_REVIEW]
    tu.context_sources = [tu.sources[2]]
    assert build_obligations(tu, fragments=fragments)[0].uncertain_scope


def test_legacy_quote_provenance_requires_unique_owned_exact_source():
    from app.requirements.evidence_ranges import unique_quote_range
    owner, fragments, raw = fixture()
    quote = "Не допускается отключение."
    entry = unique_quote_range(owner, "tu", "d", fragments, quote)
    assert entry.fragment_id == "f" and raw[entry.start_offset:entry.end_offset] == quote
    assert unique_quote_range(owner, "tu", "other", fragments, quote) is None
    assert unique_quote_range({**owner, "sources": []}, "tu", "d", fragments, quote) is None
    fragments["f"]["text"] = quote + " " + quote
    owner["sources"][0].update(text=fragments["f"]["text"], end_offset=len(fragments["f"]["text"]))
    assert unique_quote_range(owner, "tu", "d", fragments, quote) is None
