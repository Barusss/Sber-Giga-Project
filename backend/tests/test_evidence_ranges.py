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
