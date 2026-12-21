"""Candidate retrieval from ZnP atoms to TU requirements.

Scores rank candidates; neither scores nor a bounded batch establish compliance
or completeness. The caller must validate evidence and handle remaining pages.
"""
from dataclasses import asdict, is_dataclass
from time import perf_counter

from app.ai.embeddings import EmbeddingService
from app.requirements.tools import tool_search_znp_clauses


def scoped_query(text, scope):
    """Use literal governing scope, not the entire parent requirement."""
    scope = (scope or "").strip()
    if not scope or scope in text or text in scope or len(scope) > 600:
        return text
    return text + "\n" + scope


def merge_rankings(primary, contextual):
    """Interleave two rankings without deleting candidates or changing IDs."""
    result = []
    seen = set()
    for i in range(max(len(primary), len(contextual))):
        for ranking in (primary, contextual):
            if i >= len(ranking):
                continue
            row = ranking[i]
            key = row["clause_id"]
            if key not in seen:
                result.append(row)
                seen.add(key)
    return result


def _same_source_prescription(requirement, other):
    """Only expand proven structural siblings, never a whole heading subtree."""
    if requirement.section_path != other.section_path:
        return False
    own_fragments = {s.get("fragment_id") for s in _serialize_sources(requirement.sources)
                     if s.get("fragment_id")}
    if own_fragments.intersection(
            s.get("fragment_id") for s in _serialize_sources(other.sources)):
        return True
    # Atomization marks subdivisions of one numbered prescription with #N.
    # A mere common numeric prefix is not an original point.
    own_number, own_split, _ = (requirement.clause_number or "").partition("#")
    other_number, other_split, _ = (other.clause_number or "").partition("#")
    own_number = own_number.strip().rstrip(".")
    other_number = other_number.strip().rstrip(".")
    return bool((own_split or other_split) and own_number == other_number
                and all(part.isdecimal() for part in own_number.split(".")))


class RequirementRetriever:
    def __init__(self, requirements, embedder: EmbeddingService, *, batch_size=10,
                 neighbor_window=2, semantic_weight=0.6, max_section_size=20):
        if batch_size < 1 or neighbor_window < 0 or max_section_size < 1 or not 0 <= semantic_weight <= 1:
            raise ValueError("Invalid retrieval settings")
        self.requirements = list(requirements)
        if len({item.id for item in self.requirements}) != len(self.requirements):
            raise ValueError("Requirement IDs must be unique")
        self.embedder = embedder
        self.batch_size = batch_size
        self.neighbor_window = neighbor_window
        self.semantic_weight = semantic_weight
        self.max_section_size = max_section_size
        self._last_ranking = None
        started = perf_counter()
        vectors = embedder.embed_documents([item.text for item in self.requirements])
        self.timings_ms = {'document_embeddings': (perf_counter()-started)*1000,
                           'query_embeddings': 0.0, 'ranking': 0.0}
        self.vectors = vectors if len(vectors) == len(self.requirements) and vectors else None

    def prepare(self, atom):
        page = self.search(atom)
        return page, self._last_ranking

    def search(self, atom, *, query=None, offset=0, ranking=None):
        if offset < 0:
            raise ValueError("offset must be nonnegative")
        actual_query = atom.text if query is None else query
        ranking_key = (atom.id, actual_query)
        if offset:
            snapshot = self._last_ranking if ranking is None else ranking
            if snapshot is None or snapshot[0] != ranking_key:
                raise ValueError("Pagination requires restarting this query at offset zero")
            _, ranked, status, degradation_reason, channels = snapshot
        else:
            started = perf_counter()
            vector = self.embedder.embed_query(actual_query) if self.vectors is not None else None
            self.timings_ms['query_embeddings'] += (perf_counter()-started)*1000
            vectors = self.vectors if self.embedder.enabled and vector is not None else None
            started = perf_counter()
            ranked = tool_search_znp_clauses(actual_query, self.requirements,
                                             top_k=len(self.requirements), query_embedding=vector,
                                             clause_embeddings=vectors, semantic_weight=self.semantic_weight)
            self.timings_ms['ranking'] += (perf_counter()-started)*1000
            status = self.embedder.status()
            degradation_reason = None
            if vectors is None:
                degradation_reason = status.get("reason") or "semantic vectors unavailable"
            channels = ["lexical", "semantic"] if vectors is not None else ["lexical"]
            # Tokenless literal sources (e.g. isolated values or short labels)
            # must not silently bypass the mandatory first matching pass.
            # Only on an empty ranking, try original source context; if that
            # also yields no terms, keep a bounded, explicitly degraded
            # source-order/parameter ranking. The actual atom text and all
            # provenance stay unchanged in the model prompt.
            if not ranked and self.requirements:
                context = [
                    getattr(atom, "section_path", None),
                    *(source.get("text", "") for source in
                      _serialize_sources(getattr(atom, "context_sources", ()) or ())),
                ]
                context_query = "\n".join(
                    value for value in [actual_query, *context]
                    if isinstance(value, str) and value.strip()
                )
                if context_query != actual_query:
                    ranked = tool_search_znp_clauses(
                        context_query, self.requirements,
                        top_k=len(self.requirements),
                        semantic_weight=self.semantic_weight,
                    )
                if ranked:
                    channels = ["lexical_context_fallback"]
                    degradation_reason = "empty primary ranking; searched source context"
                else:
                    ranked = tool_search_znp_clauses(
                        actual_query, self.requirements,
                        top_k=len(self.requirements),
                        semantic_weight=self.semantic_weight,
                        allow_empty_query=True,
                    )
                    channels = ["unranked_source_fallback"]
                    degradation_reason = "no searchable terms; bounded fallback candidates"
            if ranked and query is None:
                scoped = scoped_query(actual_query, getattr(atom, "section_path", None))
                if scoped != actual_query:
                    contextual = tool_search_znp_clauses(
                        scoped, self.requirements, top_k=len(self.requirements),
                        semantic_weight=self.semantic_weight,
                    )
                    if contextual:
                        ranked = merge_rankings(ranked, contextual)
                        channels.append("lexical_section_context")
            self._last_ranking = (ranking_key, ranked, status, degradation_reason, channels)
        candidates = []
        for item in ranked[offset:offset + self.batch_size]:
            requirement = self.requirements[item["position_index"]]
            candidates.append({**item, "requirement_id": requirement.id,
                               **_source_metadata(requirement)})
        return {"atom_id": atom.id, "atom_sources": _serialize_sources(atom.sources),
                "atom_context_sources": _serialize_sources(getattr(atom, "context_sources", ())),
                "atom_warnings": atom.warnings,
                "query": actual_query, "candidates": candidates, "offset": offset,
                "has_more": offset + self.batch_size < len(ranked),
                "retrieval_complete": False,
                "degraded": degradation_reason is not None, "degradation_reason": degradation_reason,
                "embedding_status": status, "embedding_current_status": self.embedder.status(),
                "ranking_channels": channels}

    def matching_context(self, candidates, point_context=None):
        """Return neighbouring evidence and the allowed IDs for a matching request."""
        by_id = {item["requirement_id"]: item for item in candidates}
        context = self.context(
            [item["requirement_id"] for item in candidates[:2]],
            known_ids=by_id.keys(),
        ) if candidates else []
        if point_context is not None:
            # Keep full original-point context for scope/negations, but do not
            # convert an entire heading subtree into evidence candidates.
            # Separate prescriptions remain searchable in the normal ranking.
            seen = set(by_id) | {item["requirement_id"] for item in context}
            for candidate in candidates:
                requirement = point_context.by_id[candidate["requirement_id"]]
                point = point_context.context(requirement)
                candidate["point_sources"] = point["source_fragments"]
                for member in point["requirements"]:
                    rid = member["id"]
                    if rid not in seen:
                        other = point_context.by_id[rid]
                        if not _same_source_prescription(requirement, other):
                            continue
                        context.append({"requirement_id": rid, "clause_number": other.clause_number,
                                        "text": other.text, **_source_metadata(other),
                                        "point_sources": point["source_fragments"]})
                        seen.add(rid)
        for item in context:
            rid = item["requirement_id"]
            if rid not in by_id:
                by_id[rid] = {**item, "similarity_score": 0.0}
        return context, by_id

    def context(self, requirement_ids, *, known_ids=(), include_section=False):
        return self.context_details(requirement_ids, known_ids=known_ids, include_section=include_section)["items"]

    def context_details(self, requirement_ids, *, known_ids=(), include_section=False):
        known = set(known_ids)
        selected = set()
        targets = set(requirement_ids)
        sections_skipped = []
        visited_sections = set()
        for index, requirement in enumerate(self.requirements):
            if requirement.id not in targets:
                continue
            start = max(0, index - self.neighbor_window)
            end = min(len(self.requirements), index + self.neighbor_window + 1)
            selected.update(range(start, end))
            section = getattr(requirement, "section_path", None)
            if include_section and section and section not in visited_sections:
                visited_sections.add(section)
                section_indices = [i for i, item in enumerate(self.requirements)
                                   if getattr(item, "section_path", None) == section]
                if len(section_indices) <= self.max_section_size:
                    selected.update(section_indices)
                else:
                    sections_skipped.append({"section_path": section, "size": len(section_indices),
                                             "limit": self.max_section_size})
        items = [{"requirement_id": item.id, "clause_number": item.clause_number,
                 "text": item.text, **_source_metadata(item)}
                for index, item in enumerate(self.requirements)
                if index in selected and item.id not in known]
        return {"items": items, "sections_skipped": sections_skipped,
                "unknown_requirement_ids": sorted(targets - {item.id for item in self.requirements})}


def _source_metadata(requirement):
    return {
        "fragment_id": getattr(requirement, "fragment_id", None),
        "sources": _serialize_sources(getattr(requirement, "sources", ())),
        "context_sources": _serialize_sources(getattr(requirement, "context_sources", ())),
        "warnings": getattr(requirement, "warnings", ()),
        "page": getattr(requirement, "page", None),
        "section_path": getattr(requirement, "section_path", None),
    }


def _serialize_sources(sources):
    return [asdict(source) if is_dataclass(source) else source for source in sources]


def diversify_gap_candidates(rankings, limit):
    """Round-robin across distinct obligations, bounded by the existing budget."""
    result = []
    used = set()
    for rank in range(max((len(rows) for rows in rankings), default=0)):
        for rows in rankings:
            if rank >= len(rows):
                continue
            row = rows[rank]
            if row["clause_id"] in used:
                continue
            used.add(row["clause_id"])
            result.append(row)
            if len(result) >= limit:
                return result
    return result


def plan_targeted_batches(rankings_by_obligation, atom_limit, pair_limit):
    """First candidates for every condition, then a bounded round of extras."""
    batches = []
    current = {}
    count = 0
    extras = 0
    for rank in range(max((len(rows) for rows in rankings_by_obligation.values()), default=0)):
        for oid, rows in rankings_by_obligation.items():
            if rank >= len(rows) or (rank and extras >= atom_limit):
                continue
            row = rows[rank]
            aid = row["clause_id"]
            if count >= pair_limit or (aid not in current and len(current) >= atom_limit):
                batches.append(list(current.values()))
                current = {}
                count = 0
            entry = current.setdefault(aid, {**row, "obligation_ids": []})
            if oid not in entry["obligation_ids"]:
                entry["obligation_ids"].append(oid)
                count += 1
                extras += bool(rank)
    if current:
        batches.append(list(current.values()))
    return batches
