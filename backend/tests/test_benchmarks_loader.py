"""Benchmark dataset loader tests."""
import json

import pytest

from app.benchmarks.loader import load_dataset
from app.benchmarks.schema import (
    BenchmarkDataset,
    BenchmarkDatasetError,
    CASE_KIND,
    parse_dataset,
)
from benchmark_fixtures import make_case, make_dataset, write_json


def raw_dataset(case_id="case-1", kind=CASE_KIND):
    return {
        "schema_version": 1,
        "dataset_id": "synthetic-private-001",
        "cases": [{
            "case_id": case_id,
            "kind": kind,
            "packet": {
                "payload": {
                    "phase": "matching",
                    "znp_atoms": [{"id": "A1"}],
                    "tu_candidates": {"R1": {"clause_number": "1.1"}},
                    "text_pool": {"t1": "Текст"},
                    "source_pool": {"s1": {"text_id": "t1"}},
                },
            },
            "responses": [{"role": "assistant", "content": "{\"links\": []}"}],
            "expected": {"tools": [], "links": [], "forbidden_links": [], "link_mode": "exact"},
        }],
    }


def test_load_dataset_reads_valid_json(tmp_path):
    data = raw_dataset()
    path = tmp_path / "dataset.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    loaded = load_dataset(path)
    assert isinstance(loaded, BenchmarkDataset)
    assert loaded == parse_dataset(data)
    assert loaded.cases[0].case_id == "case-1"


def test_load_dataset_accepts_utf8_bom(tmp_path):
    path = tmp_path / "dataset.json"
    path.write_text(json.dumps(raw_dataset(), ensure_ascii=False), encoding="utf-8-sig")
    assert load_dataset(path).dataset_id == "synthetic-private-001"


def test_load_dataset_reports_missing_file(tmp_path):
    path = tmp_path / "missing.json"
    with pytest.raises(BenchmarkDatasetError) as exc:
        load_dataset(path)
    assert str(path) in str(exc.value)


def test_load_dataset_reports_broken_json(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(BenchmarkDatasetError) as exc:
        load_dataset(path)
    assert str(path) in str(exc.value)


def test_load_dataset_reports_invalid_encoding(tmp_path):
    path = tmp_path / "binary.json"
    path.write_bytes(b"\xff\xfe\x00\x01")
    with pytest.raises(BenchmarkDatasetError) as exc:
        load_dataset(path)
    assert str(path) in str(exc.value)


def test_load_dataset_case_error_contains_case_id(tmp_path):
    path = tmp_path / "bad-case.json"
    path.write_text(json.dumps(raw_dataset(case_id="bad-case-42", kind="wrong")), encoding="utf-8")
    with pytest.raises(BenchmarkDatasetError) as exc:
        load_dataset(path)
    assert "bad-case-42" in str(exc.value)


def test_synthetic_case_and_dataset_factories_load(tmp_path):
    data = make_dataset(make_case("case-1"), make_case("case-2"))
    path = write_json(tmp_path / "nested" / "dataset.json", data)
    loaded = load_dataset(path)
    assert [case.case_id for case in loaded.cases] == ["case-1", "case-2"]
    assert loaded.cases[0].expected.links[0].atom_id == "znp-1"
    assert loaded.cases[0].responses[0]["role"] == "assistant"
