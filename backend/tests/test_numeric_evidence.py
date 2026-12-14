"""Offline tests for source-bound numeric evidence hints, no provider calls."""
import json

import pytest

from scripts import numeric_evidence as evidence


def make_packet():
    texts = {
        "t1": "Турбогенератор с воздушным охлаждением;\nчастота — 55 Гц;\nнапряжение — 10,5 кВ;",
        "t2": "Турбогенератор ТЗФГ-236-2У3 с воздушным охлаждением;",
        "t3": "Параметры на выводах генератора: напряжение 10,5 ± 15 % кВ, частота 50 ± 0,8 Гц;",
        "t4": "Частота — 60 Гц;",
        "t5": "система возбуждения с АРВ сильного действия;",
        "t6": "Давление газа — 5,4 МПа;",
        "t7": "Частота — 70 Гц;",
        "t8": "Котёл-утилизатор: давление пара 12,5 МПа;",
    }
    sources = {"s" + k[1:]: {"text_id": k} for k in texts}
    return {
        "phase": "matching",
        "text_pool": texts, "source_pool": sources,
        "tu_candidates": {
            "i2": {"text_id": "t2", "source_ids": ["s2"], "point_source_ids": ["s2", "s4"]},
            "i3": {"text_id": "t3", "source_ids": ["s3"]},
            "i4": {"text_id": "t4", "source_ids": ["s2"], "context_source_ids": ["s4"]},
            "i5": {"text_id": "t5", "source_ids": ["s5"]},
            "i7": {"text_id": "t7", "source_ids": ["s7"]},
            "i8": {"text_id": "t8", "source_ids": ["s8"]},
        },
        "znp_atoms": [
            {"id": "i1", "text_id": "t1", "source_ids": ["s1"],
             "candidate_ids": ["i2", "i4", "i5", "i3"], "context_candidate_ids": []},
            {"id": "i6", "text_id": "t6", "source_ids": ["s6"],
             "candidate_ids": ["i8"], "context_candidate_ids": []},
        ],
    }


def test_frequency_and_relative_voltage_units():
    assert "гц" in evidence.numeric_units("частота — 55 Гц;")
    assert "гц" in evidence.numeric_units("частота 50 ± 0,8 Гц;")
    assert "кв" in evidence.numeric_units("напряжение 10,5 ± 15 % кВ;")
    assert "мвт" not in evidence.numeric_units("Турбогенератор ТЗФГ-236-2У3")


def test_late_candidate_remains_available_and_hints_are_exact():
    packet = make_packet()
    hints = evidence.build_numeric_hints(packet)
    first, second = hints["atoms"]
    assert first["atom_id"] == "i1"
    assert first["candidate_rows"] == {"i3": [0]}
    assert second["candidate_rows"] == {"i8": [0]}
    assert "i4" not in hints["tu_rows"]  # context alone cannot permit a quote
    assert "i7" not in hints["tu_rows"]  # not allowed for either atom
    assert "i2" not in hints["tu_rows"]  # equipment designation is not a parameter
    row = hints["tu_rows"]["i3"][0]
    assert row["source_id"] == "s3"
    assert row["quote"] == packet["text_pool"]["t3"]
    assert {"гц", "кв"} <= set(row["units"])
    assert all(r["quote"] in packet["text_pool"]["t1"] for r in first["znp_rows"])


def test_augmentation_preserves_original_and_expands_record_refs():
    packet = make_packet()
    packet["record_pool"] = {"r1": ["i2", "i4", "i5", "i3"]}
    packet["znp_atoms"][0]["candidate_ids"] = {"record_ref": "r1"}
    encoded = json.dumps(packet, ensure_ascii=False, separators=(",", ":"))
    result, hints, size = evidence.augment_packet(encoded)
    restored = json.loads(result)
    assert restored.pop("numeric_evidence_hints") == hints
    assert restored == packet
    assert result.startswith(encoded[:-1])
    assert size > 0
    assert hints["atoms"][0]["candidate_rows"] == {"i3": [0]}


def test_hint_budget_never_truncates(monkeypatch):
    monkeypatch.setattr(evidence, "MAX_HINT_BYTES", 1)
    with pytest.raises(ValueError, match="byte budget"):
        evidence.augment_packet(json.dumps(make_packet(), ensure_ascii=False))


def test_quote_audit_rejects_foreign_source_and_flags_wrong_numeric_evidence():
    packet = make_packet()
    def link(rid, tu, znp, relation="conflicts"):
        return {"requirement_id": rid, "tu_quote": tu, "znp_quote": znp, "relation": relation}
    answer = {"links": [{"atom_id": "i1", "links": [
        link("i2", packet["text_pool"]["t2"], "частота — 55 Гц;"),
        link("i3", "частота 50 ± 0,8 Гц;", "частота — 55 Гц;"),
        link("i3", "напряжение 10,5 ± 15 % кВ", "частота — 55 Гц;"),
        link("i4", "Частота — 60 Гц;", "частота — 55 Гц;"),
        link("i7", "Частота — 70 Гц;", "частота — 55 Гц;"),
        link("i2", packet["text_pool"]["t2"], "несуществующая цитата"),
        link("i2", packet["text_pool"]["t2"], "Турбогенератор с воздушным охлаждением;", "supports"),
    ]}]}
    findings = evidence.audit_quote_pairs(packet, answer)
    assert [f["issues"] for f in findings] == [
        ["numeric_evidence_one_sided"], [], ["numeric_evidence_units_disjoint"],
        ["tu_quote_not_in_own_source"], ["candidate_outside_scope"],
        ["znp_quote_not_in_own_source"], [],
    ]
    assert findings[1]["relation"] == "conflicts"
    assert findings[1]["tu_units"] == findings[1]["znp_units"] == ["гц"]



@pytest.mark.parametrize("text, unit", [
    ("Давление газа — 5,4 МПа;", "мпа"),
    ("Температура пара — 540 °С;", "°с"),
    ("Температура пара — 540 °C;", "°с"),
    ("Паропроизводительность — 225 т/ч;", "т/ч"),
])
def test_engineering_units_in_numeric_index(text, unit):
    assert unit in evidence.numeric_units(text)
    if unit == "т/ч":
        assert "т" not in evidence.numeric_units(text)


def test_scan_counts_all_pairs_even_without_numeric_atom_rows():
    packet = make_packet()
    packet["text_pool"]["t9"] = "Предусмотреть систему водоподготовки."
    packet["source_pool"]["s9"] = {"text_id": "t9"}
    packet["znp_atoms"].append({
        "id": "i9", "text_id": "t9", "source_ids": ["s9"],
        "candidate_ids": ["i5", "i7"], "context_candidate_ids": [],
    })
    hints = evidence.build_numeric_hints(packet)
    assert hints["scan"] == {
        "atoms_seen": 3, "atoms_without_numeric_rows": 1,
        "pairs_seen": 7, "requirements_seen": 6,
        "pairs_with_shared_units": 2,
    }
    assert {row["atom_id"] for row in hints["atoms"]} == {"i1", "i6"}


def test_audit_reports_foreign_known_candidate_and_bad_quote_separately():
    packet = make_packet()
    answer = {"links": [{"atom_id": "i1", "links": [{
        "requirement_id": "i7", "relation": "partial",
        "tu_quote": "несуществующая цитата", "znp_quote": "частота — 55 Гц;",
    }]}]}
    finding, = evidence.audit_quote_pairs(packet, answer)
    assert finding["issues"] == ["candidate_outside_scope", "tu_quote_not_in_own_source"]


def test_partial_equipment_presence_is_not_a_numeric_error():
    packet = make_packet()
    answer = {"links": [{"atom_id": "i1", "links": [{
        "requirement_id": "i3", "relation": "partial",
        "tu_quote": packet["text_pool"]["t3"],
        "znp_quote": "Турбогенератор с воздушным охлаждением;",
    }]}]}
    finding, = evidence.audit_quote_pairs(packet, answer)
    assert finding["issues"] == []
    assert finding["notices"] == ["partial_numeric_omission"]


def test_gas_pressure_without_pressure_in_tu_quote_is_flagged():
    packet = make_packet()
    packet["text_pool"]["t8"] += "\nОсновное топливо — природный газ;"
    answer = {"links": [{"atom_id": "i6", "links": [{
        "requirement_id": "i8", "relation": "supports",
        "tu_quote": "Основное топливо — природный газ;",
        "znp_quote": "Давление газа — 5,4 МПа;",
    }]}]}
    finding, = evidence.audit_quote_pairs(packet, answer)
    assert finding["issues"] == ["numeric_evidence_one_sided"]
