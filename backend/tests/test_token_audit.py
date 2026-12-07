"""Regression tests for the free, local prompt audit."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core import models as m
from app.core.db import Base
from app.core.config import settings
from tools import token_audit as audit


def test_parallel_prompt_accounting_and_no_raw_text(monkeypatch):
    monkeypatch.setattr(settings, "deepseek_max_tokens", 6000)
    model = audit.AuditModel(len, "baseline")
    private = "PRIVATE_DOCUMENT_TEXT"
    system = "Classify"
    prompt = audit.dump({"phase": "source_recovery", "fragment_id": "f1", "text": private})

    def call(_):
        return model.complete_json(system_prompt=system, user_prompt=prompt)

    with ThreadPoolExecutor(max_workers=10) as pool:
        replies = list(pool.map(call, range(100)))
    assert all(r == {"fragment_id": "f1", "role": "metadata"} for r in replies)
    row = model.rows["source_recovery"]
    assert row["calls"] == 100
    assert row["exact_duplicate_calls"] == 99
    assert row["system_tokens"] == 100 * len(system + audit.JSON_SUFFIX)
    assert row["user_tokens"] == 100 * len(prompt)
    assert row["output_cap_tokens"] == 600_000
    assert row["reservation_estimate"] == 100 * audit.estimate_reservation(system, prompt)
    assert row["compact_json_token_delta"] > 0
    assert private not in json.dumps(model.rows)


@pytest.mark.parametrize("scenario,role,search_more", [
    ("baseline", "metadata", False), ("expanded", "technical", True),
])
def test_scenario_replies(scenario, role, search_more):
    assert audit.fake_reply("source_recovery", {"fragment_id": "a"}, scenario)["role"] == role
    result = audit.fake_reply("matching", {"znp_atom": {}, "tu_candidates": []}, scenario)
    assert result == {"links": [], "search_more": search_more}
    assert audit.fake_reply("atomization", {}, scenario) == {"atoms": []}
    assert audit.fake_reply("targeted", {}, scenario) == {"links": []}
    assert audit.fake_reply("contradictions", {}, scenario) == {"conflicts": [], "uncertain_ids": []}
    result = audit.fake_reply("coverage", {"evidence": [{"link_id": "x"}]}, scenario)
    assert result["covered"] is (scenario == "expanded")


def test_expanded_matching_only_proposes_literal_shared_source():
    candidate = {"requirement_id": "r", "text": "same text", "source_fragments": [{"text": "same text"}]}
    atom = {"text": "same text", "source_fragments": [{"text": "same text"}]}
    result = audit.fake_reply("matching", {"znp_atom": atom, "tu_candidates": [candidate]}, "expanded")
    assert result["links"][0]["tu_quote"] == "same text"
    assert result["links"][0]["znp_quote"] == "same text"
    assert not result["search_more"]
    atom["text"] = "different text"
    assert audit.fake_reply("matching", {"znp_atom": atom, "tu_candidates": [candidate]}, "expanded") == {
        "links": [], "search_more": True,
    }


def test_history_only_matches_unambiguous_pair(tmp_path):
    def short(value):
        return sha256(value.encode()).hexdigest()[:16]

    entry = {"event": "comparison.entry", "tu_document_sha": short("tu"),
             "znp_document_sha": short("znp")}
    usage = {"event": "provider.response.parsed", "phase": "matching",
             "prompt_tokens": 25, "completion_tokens": 5, "total_tokens": 30}
    for name, rows in (
        ("correct", [entry, usage, {"event": "provider.http.attempt", "phase": "matching"}]),
        ("wrong", [{**entry, "znp_document_sha": short("other")}, usage]),
        ("mixed", [entry, entry, usage]),
    ):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "events.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    result = audit.historical_usage(tmp_path, "tu", "znp")
    assert result["matched_trace_files"] == 1
    assert result["phases"]["matching"]["total_tokens"] == 30
    assert result["phases"]["matching"]["http_attempts"] == 1


def test_clone_is_isolated(monkeypatch):
    source = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(source)
    factory = sessionmaker(bind=source)
    monkeypatch.setattr(audit, "SessionLocal", factory)
    with factory() as db:
        db.add(m.Project(id="p", name="Audit fixture"))
        db.flush()
        for doc, kind in (("t", m.DocumentKind.tu), ("z", m.DocumentKind.znp)):
            db.add(m.Document(id=doc, project_id="p", kind=kind, filename=doc + ".docx",
                               stored_path="/not-used", mime_type="application/octet-stream"))
        db.flush()
        db.add_all([
            m.Fragment(id="ft", document_id="t", page=1, position=1, text="TU text"),
            m.Fragment(id="fz", document_id="z", page=1, position=1, text="ZnP text"),
            m.ComparisonPair(id="pair", project_id="p", tu_document_id="t", znp_document_id="z"),
        ])
        db.commit()

    clone, project_id, tu_id, znp_id, counts = audit.copy_project("pair")
    try:
        assert (project_id, tu_id, znp_id, counts) == ("p", "t", "z", {"tu": 1, "znp": 1})
        with Session(clone) as db:
            db.get(m.Fragment, "ft").text = "Changed only in RAM"
            db.commit()
        with factory() as db:
            assert db.get(m.Fragment, "ft").text == "TU text"
    finally:
        clone.dispose()
        source.dispose()


def test_unexpected_network_and_phase_fail_closed():
    with pytest.raises(audit.NetworkForbidden):
        audit.forbid_network()
    with pytest.raises(audit.NetworkForbidden):
        audit.fake_reply("unexpected", {}, "baseline")


def test_matching_profile_separates_literal_repeats_from_source_identity():
    original = {"fragment_id": "f1", "text": "literal", "page": 1}
    other = {**original, "fragment_id": "f2"}
    payload = {
        "tu_candidates": [{"text": "literal", "context_sources": [original]}],
        "related_tu_context": [{"text": "different", "sources": [original, other]}],
    }
    result = audit.matching_source_profile(payload, len)
    assert result["matching_text_occurrences"] == 5
    assert result["matching_repeated_text_occurrences"] == 3
    assert result["matching_source_occurrences"] == 3
    assert result["matching_distinct_source_text_per_request"] == 2
    assert result["matching_repeated_source_text_occurrences"] == 1
    assert result["matching_repeated_source_text_attribution_tokens"] == len(audit.dump("literal"))
    assert result["matching_collection_entries:related_tu_context.sources"] == 2
    assert "literal" not in json.dumps(result)


def test_dictionary_roundtrip_preserves_distinct_ids_ranges_order_and_text():
    source = {"fragment_id": "f1", "page": 2, "start_offset": 0,
              "end_offset": 8, "text": "условие"}
    distinct_id = {**source, "fragment_id": "f2"}
    distinct_range = {**source, "start_offset": 12, "end_offset": 20}
    payload = {
        "phase": "matching",
        "znp_atom": {"text": "условие", "source_fragments": [source]},
        "tu_candidates": [
            {"requirement_id": "r1", "sources": [distinct_id, source],
             "context_sources": [source, distinct_range]},
            {"requirement_id": "r2", "sources": [source, source]},
        ],
        "related_tu_context": [],
    }
    encoded = audit.dictionary_candidate(payload)
    assert len(encoded["source_dictionary"]) == 1
    assert encoded["tu_candidates"][0]["sources"][0] == distinct_id
    assert encoded["tu_candidates"][0]["context_sources"][1] == distinct_range
    assert audit.decode_dictionary_candidate(json.loads(audit.compact_json(encoded))) == payload
    assert json.loads(audit.compact_json(payload)) == payload
    assert "source_dictionary" not in payload


def test_dictionary_no_repeats_and_reserved_keys_leave_payload_unchanged():
    source = {"fragment_id": "f1", "text": "один источник"}
    assert audit.dictionary_candidate({"sources": [source]}) is None
    assert audit.dictionary_candidate({"source_dictionary": {}, "sources": [source, source]}) is None
    assert audit.dictionary_candidate({"sources": [source, source, {"$source": "other"}]}) is None
    assert audit.dictionary_candidate({"text": "same", "other": "same"}) is None


def test_audit_measures_dictionary_without_sending_or_changing_stub_input():
    source = {"fragment_id": "f1", "text": "Длинное условие. " * 100,
              "page": 1, "start_offset": 0, "end_offset": 1800}
    payload = {"phase": "matching", "znp_atom": {"text": "test"},
               "tu_candidates": [
                   {"requirement_id": str(i), "context_sources": [source]}
                   for i in range(5)]}
    model = audit.AuditModel(len, "baseline")
    assert model.complete_json(system_prompt="Compare", user_prompt=audit.dump(payload)) == {
        "links": [], "search_more": False}
    row = model.rows["matching"]
    assert row["dictionary_roundtrip_calls"] == 1
    assert row["dictionary_distinct_shared_records"] == 1
    assert row["dictionary_delta_vs_compact_tokens"] > 0
    assert row["dictionary_if_smaller_delta_tokens"] == row["dictionary_delta_vs_compact_tokens"]
    assert source["text"] not in json.dumps(model.rows, ensure_ascii=False)


def test_fresh_docx_audit_uses_production_parser_and_no_project_db(tmp_path, monkeypatch):
    from docx import Document
    from types import SimpleNamespace
    tu, znp = tmp_path / "TU.docx", tmp_path / "ZNP.docx"
    for path in (tu, znp):
        document = Document()
        document.add_heading("1. Электротехнические решения", level=1)
        document.add_paragraph("1.1. Номинальное напряжение должно составлять 110 кВ.")
        document.add_paragraph("1.2. Предусмотреть автоматическое включение резерва.")
        table = document.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "Параметр"
        table.cell(0, 1).text = "Значение"
        table.cell(1, 0).text = "Номинальное напряжение"
        table.cell(1, 1).text = "110 кВ"
        document.save(path)
    monkeypatch.setattr(audit, "SessionLocal", audit.forbid_network)
    first, project_id, tu_id, znp_id, counts = audit.fresh_project(tu, znp)
    second, p2, t2, z2, counts2 = audit.fresh_project(tu, znp)
    try:
        assert (project_id, tu_id, znp_id, counts) == (p2, t2, z2, counts2)
        assert tu_id != znp_id
        assert counts == {"tu": 5, "znp": 5}
        with Session(first) as db, Session(second) as db2:
            rows = db.query(m.Fragment).filter_by(document_id=tu_id).order_by(m.Fragment.position).all()
            assert [r.block_type for r in rows] == ["heading", "paragraph", "paragraph", "table_row", "table_row"]
            assert rows[-1].container_id == rows[-2].container_id
            assert rows[-1].text == "Номинальное напряжение | 110 кВ"
            assert db2.get(m.Fragment, rows[-1].id).text == rows[-1].text
    finally:
        first.dispose()
        second.dispose()

    monkeypatch.setattr(settings, "embedding_enabled", False)
    monkeypatch.setattr(settings, "requirements_semantic_atomization_enabled", False)
    monkeypatch.setattr(settings, "requirements_source_recovery_enabled", True)
    monkeypatch.setattr(settings, "requirements_llm_max_calls", 5600)
    monkeypatch.setattr(settings, "requirements_llm_source_recovery_calls", 428)
    monkeypatch.setattr(settings, "requirements_llm_targeted_calls", 394)
    monkeypatch.setattr(settings, "requirements_llm_parallelism", 1)
    monkeypatch.setattr("httpx.Client.send", audit.forbid_network)
    monkeypatch.setattr("httpx.AsyncClient.send", audit.forbid_network)
    monkeypatch.setattr("app.ai.deepseek.DeepSeekClient.complete", audit.forbid_network)
    monkeypatch.setattr("app.ai.deepseek.DeepSeekClient.complete_json", audit.forbid_network)
    result = audit.run_scenario(SimpleNamespace(tu=tu, znp=znp), len, "baseline")
    assert result["status"] == "completed_stub", result
    assert result["fragments"] == counts
    assert result["totals"]["calls"] > 0
    assert result["structural_coverage"]["source_coverage"]["total_fragments"] == 5
    assert "Номинальное напряжение" not in json.dumps(result, ensure_ascii=False)
