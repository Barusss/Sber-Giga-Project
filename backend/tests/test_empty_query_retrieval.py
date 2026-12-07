"""Regression: an empty lexical query must not bypass mandatory matching."""
from types import SimpleNamespace

from app.requirements.retrieval import RequirementRetriever
from app.requirements.tools import tool_search_znp_clauses


class LexicalOnly:
    enabled = False

    def embed_documents(self, texts):
        return []

    def embed_query(self, text):
        raise AssertionError("Lexical fallback must not request embeddings")

    def status(self):
        return {"reason": "disabled"}


def requirement(rid, text):
    return SimpleNamespace(id=rid, clause_number=rid, text=text, sources=[],
                           context_sources=[], warnings=[], section_path=None)


def atom(text, section=None, context=None):
    return SimpleNamespace(id="z", text=text, sources=[], warnings=[],
                           section_path=section, context_sources=context or [])


def test_empty_query_uses_original_source_context_and_keeps_provenance():
    requirements = [
        requirement("r1", "Предусмотреть вентиляцию помещения."),
        requirement("r2", "Предусмотреть автоматическое включение резерва."),
        requirement("r3", "Установить освещение площадки."),
    ]
    source = {"fragment_id": "f", "text": "Автоматическое включение резерва"}
    target = atom("____", context=[source])
    assert not tool_search_znp_clauses(target.text, requirements)
    retriever = RequirementRetriever(requirements, LexicalOnly(), batch_size=1)
    first, ranking = retriever.prepare(target)
    assert first["ranking_channels"] == ["lexical_context_fallback"]
    assert first["degraded"]
    assert first["candidates"][0]["requirement_id"] == "r2"
    assert first["query"] == target.text
    assert first["atom_context_sources"] == [source]
    assert target.text == "____"
    assert target.context_sources == [source]
    second = retriever.search(target, offset=1, ranking=ranking)
    assert second["ranking_channels"] == first["ranking_channels"]
    assert second["candidates"][0]["requirement_id"] != "r2"


def test_empty_query_without_context_has_bounded_degraded_candidates():
    requirements = [requirement(str(i), "Оборудование здания") for i in range(5)]
    target = atom("____")
    retriever = RequirementRetriever(requirements, LexicalOnly(), batch_size=2)
    first, ranking = retriever.prepare(target)
    assert first["ranking_channels"] == ["unranked_source_fallback"]
    assert first["degraded"]
    assert not first["retrieval_complete"]
    assert first["has_more"]
    assert [r["requirement_id"] for r in first["candidates"]] == ["0", "1"]
    assert all(r["similarity_score"] == 0 for r in first["candidates"])
    second = retriever.search(target, offset=2, ranking=ranking)
    assert [r["requirement_id"] for r in second["candidates"]] == ["2", "3"]
    last = retriever.search(target, offset=4, ranking=ranking)
    assert [r["requirement_id"] for r in last["candidates"]] == ["4"]
    assert not last["has_more"]


def test_normal_rankings_and_default_search_contract_are_unchanged():
    requirements = [requirement("r1", "Освещение"), requirement("r2", "Вентиляция")]
    target = atom("Вентиляция")
    expected = tool_search_znp_clauses(target.text, requirements, top_k=2)
    retriever = RequirementRetriever(requirements, LexicalOnly(), batch_size=2)
    result = retriever.search(target)
    assert result["ranking_channels"] == ["lexical"]
    assert [r["requirement_id"] for r in result["candidates"]] == [
        r["clause_id"] for r in expected
    ]
    assert [r["similarity_score"] for r in result["candidates"]] == [
        r["similarity_score"] for r in expected
    ]
    assert tool_search_znp_clauses("____", requirements) == []
    empty = RequirementRetriever([], LexicalOnly()).search(atom("____"))
    assert empty["candidates"] == []
