"""Exact source ranges for the next evidence contract.

This is a provenance primitive, not an engineering verdict. The caller must
still establish roles, applicable context, table geometry and entailment.
No model-provided offsets or text are trusted during resolution.
"""
from dataclasses import dataclass, replace
from hashlib import sha256
import json
import re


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


def unique_quote_range(owner, side, document_id, fragments, quote):
    """Resolve a legacy quote only when it occurs once in direct source text."""
    if not document_id or not isinstance(quote, str) or not quote.strip():
        return None
    matches = {}
    for source in _field(owner, "sources") or ():
        text = _field(source, "text")
        start = _field(source, "start_offset")
        fid = _field(source, "fragment_id")
        if not isinstance(text, str) or type(start) is not int:
            continue
        offset = text.find(quote)
        while offset >= 0:
            try:
                entry = make_range(owner, side, document_id, fragments, fid,
                                   start + offset, start + offset + len(quote))
            except ValueError:
                return None
            if entry.role != "evidence" or entry.text != quote:
                return None
            matches[(fid, entry.start_offset, entry.end_offset)] = entry
            offset = text.find(quote, offset + 1)
    return next(iter(matches.values())) if len(matches) == 1 else None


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


def source_candidates(owner, side, document_id, fragments):
    """Enumerate literal whole sources and conservative sentence windows.

    A visual line wrap is not a semantic boundary. Tables stay whole.
    Sentence windows never grant permission to omit applicable qualifiers:
    the request retains the entire owner, original parent source and context.
    Coverage must still decide the complete obligation.
    """
    result = []
    seen = set()
    for source in _field(owner, "sources") or ():
        fid = _field(source, "fragment_id")
        start, end = _field(source, "start_offset"), _field(source, "end_offset")
        if type(start) is not int or type(end) is not int:
            continue
        try:
            whole = make_range(owner, side, document_id, fragments, fid, start, end)
        except ValueError:
            continue
        if whole.role != "evidence":
            continue
        candidates = [(start, end)]
        fragment = fragments[fid]
        if _field(fragment, "block_type") == "paragraph":
            text = whole.text
            # A sentence boundary, not a newline/number/character limit.
            # Short preceding tokens (initials/abbreviations) stay attached.
            boundaries = [0]
            for boundary in re.finditer(r"[.!?]\s+(?=[А-ЯЁA-Z])", text):
                preceding = re.search(r"[^\s.!?]+$", text[:boundary.start()])
                if preceding and len(preceding.group()) > 2:
                    boundaries.append(boundary.end())
            boundaries.append(len(text))
            if len(boundaries) > 2:
                for left, right in zip(boundaries, boundaries[1:]):
                    while left < right and text[left].isspace():
                        left += 1
                    while right > left and text[right - 1].isspace():
                        right -= 1
                    if left < right:
                        candidates.append((start + left, start + right))
        for left, right in candidates:
            try:
                entry = make_range(owner, side, document_id, fragments, fid, left, right)
            except ValueError:
                continue
            if entry.id not in seen:
                seen.add(entry.id)
                result.append(entry)
    return result


def narrow_range(entry, quote):
    """Optional exact refinement within one allowed range, never a text search
    across fragments or an invented offset. Repeated substrings are ambiguous.
    The full original parent remains in the semantic context.
    """
    if quote is None:
        return entry
    if not isinstance(quote, str) or not quote.strip():
        return None
    offset = entry.text.find(quote)
    if offset < 0 or entry.text.find(quote, offset + 1) >= 0:
        return None
    return replace(entry, start_offset=entry.start_offset + offset,
                   end_offset=entry.start_offset + offset + len(quote), text=quote)


def resolve_pair(proposal, requirement, atom, fragments, znp_document_id=None):
    """Reverify server-resolved ranges at the common link gate.

    A JSON response cannot manufacture EvidenceRange instances. Require the
    original owner and source at the gate, rather than trusting resolver text.
    """
    pair = proposal.get("_resolved_ranges")
    if not isinstance(pair, tuple) or len(pair) != 2:
        return None
    for side, owner, entry in zip(("tu", "znp"), (requirement, atom), pair):
        if (not isinstance(entry, EvidenceRange) or entry.side != side
                or entry.owner_id != _owner_id(owner)
                or entry.role != "evidence"
                or (side == "znp" and znp_document_id and entry.document_id != znp_document_id)
                or entry.text != proposal.get(side + "_quote")):
            return None
        try:
            actual = make_range(owner, side, entry.document_id, fragments or {},
                                entry.fragment_id, entry.start_offset, entry.end_offset)
        except ValueError:
            return None
        if actual != entry:
            return None
    return pair


def public_range(entry):
    from dataclasses import asdict
    return {"id": entry.id, **asdict(entry)}


REVIEW_RANGE_PROMPT = """
Если в задании есть evidence_version=2, выбирай tu_range_id и znp_range_id
из range_ids собственного требования и кандидата. evidence_ranges[id]
содержит [source_id, start, end], полуоткрытые границы в range_sources[source_id].
Тексты источников переданы целиком. Для этих ID цитаты не переписывай. При необходимости точнее указать факт
можно дополнительно дать дословную уникальную подстроку выбранного диапазона.
Для нескольких фактов верни отдельные пары. Читай весь исходный контекст
и сохраняй условия, отрицания, единицы, режим и исключения. Ссылка на
заголовок не является техническим доказательством. Если диапазоны не
подходят, разрешены прежние дословные цитаты.
"""


def _claim_source_ranges(owner, document_id, fragments, quote):
    """Project a unique literal span onto separate verified source slices."""
    sources = _field(owner, "sources") or []
    texts = [_field(source, "text") for source in sources]
    if not quote or not all(isinstance(text, str) for text in texts):
        return []
    raw = "\n".join(texts)
    if raw != _field(owner, "text"):
        return []
    start = raw.find(quote)
    if start < 0 or raw.find(quote, start + 1) >= 0:
        return []
    end = start + len(quote)
    cursor = 0
    result = []
    for source, text in zip(sources, texts):
        left, right = max(start, cursor), min(end, cursor + len(text))
        if left < right:
            try:
                base = _field(source, "start_offset")
                entry = make_range(owner, "tu", document_id, fragments,
                                   _field(source, "fragment_id"), base + left - cursor, base + right - cursor)
            except (TypeError, ValueError):
                return []
            if entry.role != "evidence" or entry.text != raw[left:right]:
                return []
            result.append(entry)
        cursor += len(text) + 1
    return result if len(result) > 1 else []


def add_review_catalog(payload, requirement, candidates, fragments, documents, *,
                       candidate_field, requirement_field, obligation_ranges=False):
    """Project the same verified ranges into Targeted or independent audit.

    IDs are local to one task (not to a batch of stage_jobs). Keep full
    source text for contextual reading; compact staging deduplicates it.
    """
    catalog, ranges, texts, text_ids = {}, {}, {}, {}
    by_id = {_owner_id(candidate): candidate for candidate in candidates}
    owners = [("tu", requirement, payload[requirement_field])]
    owners.extend(("znp", by_id[row["atom_id"]], row)
                  for row in payload[candidate_field] if row["atom_id"] in by_id)
    for side, owner, projected in owners:
        projected["range_ids"] = []
        entries = source_candidates(owner, side, documents[side], fragments)
        if side == "tu" and obligation_ranges and payload.get("obligations"):
            # Keep original requirement as provenance owner, but only expose
            # literal unique condition slices as selectable evidence.
            entries = []
            from app.requirements.coverage import build_obligations
            obligations = {o.id: o for o in build_obligations(requirement)}
            for row in payload["obligations"]:
                row["range_ids"] = []
                obligation = obligations.get(row["id"])
                if obligation is None:
                    continue
                matches = {}
                for parent in source_candidates(owner, side, documents[side], fragments):
                    narrowed = narrow_range(parent, obligation.source_quote)
                    if narrowed is not None:
                        matches[narrowed.id] = narrowed
                if len(matches) == 1:
                    entry = next(iter(matches.values()))
                    entries.append(entry)
                    row["range_ids"].append(entry.id)
                elif not matches:
                    slices = _claim_source_ranges(owner, documents[side], fragments, obligation.source_quote)
                    entries.extend(slices)
                    row["range_ids"].extend(entry.id for entry in slices)
        # Multiple claims can share a literal slice. Give it one alias.
        entries = list({entry.id: entry for entry in entries}.values())
        for entry in entries:
            parent = (entry.fragment_id, entry.parent_start, entry.parent_end)
            if parent not in text_ids:
                sid = f"s{len(texts) + 1}"
                text_ids[parent] = sid
                raw = _field(fragments[entry.fragment_id], "text")
                texts[sid] = raw[entry.parent_start:entry.parent_end]
            key = f"e{len(ranges) + 1}"
            ranges[key] = [text_ids[parent], entry.start_offset - entry.parent_start,
                           entry.end_offset - entry.parent_start]
            catalog[key] = entry
            if side == "tu" and obligation_ranges and payload.get("obligations"):
                for row in payload["obligations"]:
                    row["range_ids"] = [key if rid == entry.id else rid for rid in row["range_ids"]]
            else:
                projected["range_ids"].append(key)
    payload.update(evidence_version=2, evidence_ranges=ranges, range_sources=texts)
    return catalog


def resolve_review_proposals(reply, field, requirement, candidates, catalog):
    """Materialize authorized pairs, not arbitrary model-provided offsets."""
    if not isinstance(reply, dict) or not isinstance(reply.get(field), list):
        return reply
    allowed = {_owner_id(candidate) for candidate in candidates}
    for proposal in reply[field]:
        if not isinstance(proposal, dict):
            continue
        proposal.pop("_resolved_ranges", None)
        if not any(side + "_range_id" in proposal for side in ("tu", "znp")):
            continue
        aid = proposal.get("atom_id")
        pair = []
        if isinstance(aid, str) and aid in allowed:
            for side, owner_id in (("tu", _owner_id(requirement)), ("znp", aid)):
                key = proposal.get(side + "_range_id")
                entry = catalog.get(key) if isinstance(key, str) else None
                if entry is None or entry.side != side or entry.owner_id != owner_id:
                    break
                entry = narrow_range(entry, proposal.get(side + "_quote"))
                if entry is None:
                    break
                pair.append(entry)
        if len(pair) == 2:
            proposal["_resolved_ranges"] = tuple(pair)
            proposal["tu_quote"], proposal["znp_quote"] = (entry.text for entry in pair)
        else:
            proposal["tu_quote"] = proposal["znp_quote"] = None
    return reply


def restore_public_pair(records, requirement, atom, fragments, znp_document_id):
    """Verify persisted ranges against the original owners at publication."""
    if not isinstance(records, list) or len(records) != 2:
        return None
    try:
        entries = []
        for record in records:
            entry = EvidenceRange(**{k: v for k, v in record.items() if k != "id"})
            if record.get("id") != entry.id:
                return None
            entries.append(entry)
    except (TypeError, ValueError, AttributeError):
        return None
    return resolve_pair({"_resolved_ranges": tuple(entries), "tu_quote": entries[0].text,
                         "znp_quote": entries[1].text},
                        requirement, atom, fragments, znp_document_id)
