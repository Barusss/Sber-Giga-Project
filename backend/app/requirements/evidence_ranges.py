"""Exact source ranges for the next evidence contract.

This is a provenance primitive, not an engineering verdict. The caller must
still establish roles, applicable context, table geometry and entailment.
No model-provided offsets or text are trusted during resolution.
"""
from dataclasses import dataclass
from hashlib import sha256
import json


def _field(obj, key):
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


def _owner_id(owner):
    return _field(owner, "id") or _field(owner, "atom_id")


@dataclass(frozen=True)
class EvidenceRange:
    owner_id: str
    side: str
    document_id: str
    fragment_id: str
    page: int
    start_offset: int
    end_offset: int
    parent_start: int
    parent_end: int
    fragment_sha256: str
    role: str
    text: str

    @property
    def id(self):
        fields = (self.owner_id, self.side, self.document_id, self.fragment_id,
                  self.start_offset, self.end_offset, self.parent_start,
                  self.parent_end, self.fragment_sha256, self.role)
        return "e-" + sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()


def make_range(owner, side, document_id, fragments, fragment_id, start, end):
    """Build a server-owned range from a unique, verified direct AtomSource."""
    if side not in {"tu", "znp"} or not _owner_id(owner):
        raise ValueError("Invalid evidence owner")
    fragment = fragments.get(fragment_id)
    raw = _field(fragment, "text")
    if (not isinstance(raw, str) or _field(fragment, "id") != fragment_id
            or _field(fragment, "document_id") != document_id
            or type(start) is not int or type(end) is not int
            or not 0 <= start < end <= len(raw) or not raw[start:end].strip()):
        raise ValueError("Invalid source range")
    candidates = set()
    for source in _field(owner, "sources") or ():
        left, right = _field(source, "start_offset"), _field(source, "end_offset")
        if (_field(source, "fragment_id") == fragment_id
                and _field(source, "page") == _field(fragment, "page")
                and type(left) is int and type(right) is int
                and 0 <= left <= start < end <= right <= len(raw)
                and raw[left:right] == _field(source, "text")):
            candidates.add((left, right))
    if len(candidates) != 1:
        raise ValueError("Range has no unique direct source")
    parent_start, parent_end = next(iter(candidates))
    block_type = _field(fragment, "block_type")
    role = ("evidence" if block_type in {"paragraph", "table_row"} else "context")
    return EvidenceRange(
        _owner_id(owner), side, document_id, fragment_id, _field(fragment, "page"),
        start, end, parent_start, parent_end, sha256(raw.encode()).hexdigest(),
        role, raw[start:end],
    )


def resolve_selection(ids, catalog, owner, side, document_id, fragments):
    """Resolve only registered ranges of the requested side and owner.

    The result contains separate literal slices, never a fabricated joined
    quotation. A successful resolution establishes provenance only.
    """
    if (not isinstance(ids, list) or not ids
            or any(not isinstance(key, str) for key in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("Invalid evidence selection")
    result = []
    for key in ids:
        entry = catalog.get(key)
        if (not isinstance(entry, EvidenceRange) or entry.id != key
                or entry.owner_id != _owner_id(owner) or entry.side != side
                or entry.document_id != document_id or entry.role != "evidence"):
            raise ValueError("Foreign or contextual evidence")
        actual = make_range(owner, side, document_id, fragments,
                            entry.fragment_id, entry.start_offset, entry.end_offset)
        if actual != entry:
            raise ValueError("Source revision or range changed")
        result.append(actual)
    return result
