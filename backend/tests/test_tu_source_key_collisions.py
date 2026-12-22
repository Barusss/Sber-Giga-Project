"""Keep source occurrences distinct before building stable TU IDs."""
from dataclasses import replace
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

import fitz

from app.ai.embeddings import EmbeddingService
from app.core.models import Fragment
from app.documents.parser import extract_blocks
from app.requirements.analysis import _disambiguate_tu_numbers, prepare_tu_sources
from app.requirements.retrieval import RequirementRetriever
from app.requirements.schemas import RequirementCategory, TURequirement
from app.requirements.storage import requirement_key


def test_repeated_pdf_table_rows_have_unique_stable_keys_and_own_sources(tmp_path):
    with fitz.open() as pdf:
        for i in range(2):
            page = pdf.new_page(width=600, height=400)
            for y in (80, 130, 180, 230):
                page.draw_line((40, y), (560, y))
            for x in (40, 280, 560):
                page.draw_line((x, 80), (x, 230))
            for y, label, value in (
                (110, "Item", "Technical specification"),
                (160, "1.1", "Install a local indicator."),
                (210, f"2.{i+1}", f"Record temperature at station {i+1}."),
            ):
                page.insert_text((55, y), label)
                page.insert_text((295, y), value)
        data = pdf.tobytes()
    path = tmp_path / "table.pdf"
    path.write_bytes(data)
    blocks = extract_blocks(data, ".pdf")
    fragments = [Fragment(id=str(i), document_id="doc", **vars(block))
                 for i, block in enumerate(blocks)]
    document = SimpleNamespace(id="doc", filename=path.name, stored_path=str(path),
                               extraction_version="pdf+review1")
    db = SimpleNamespace(scalars=lambda _: SimpleNamespace(all=lambda: fragments))

    clauses, atoms, _ = prepare_tu_sources(db, document)
    assert len(clauses) == len(atoms) == 6
    keys = [requirement_key(document.id, c.clause_number, c.text) for c in clauses]
    assert len(set(keys)) == 6
    ids = [str(uuid5(NAMESPACE_URL, repr(key))) for key in keys]
    repeated, _, _ = prepare_tu_sources(db, document)
    assert clauses == repeated
    requirements = [TURequirement(id=rid, clause_number=c.clause_number,
                    text=c.text, category=RequirementCategory.other)
                    for rid, c in zip(ids, clauses)]
    assert len(RequirementRetriever(requirements, EmbeddingService(enabled=False)).requirements) == 6
    for clause in clauses:
        atom = atoms[(clause.clause_number, clause.text)]
        assert {s.page for s in atom.sources} == {clause.page}
        assert set(s.fragment_id for s in atom.sources) == set(clause.fragment_ids)
        for source in atom.sources:
            fragment = fragments[int(source.fragment_id)]
            assert fragment.text[source.start_offset:source.end_offset] == source.text

    labels = [c.clause_number for c in clauses if c.text.startswith("1.1")]
    assert labels == ["1.1", "1.1#2"]


def test_recovery_collision_preserves_existing_and_reserved_keys():
    from app.requirements.atomization import DocumentAtom
    from app.requirements.schemas import AtomSource
    first = DocumentAtom("a", "doc", "Фрагмент 0", "Same text", None,
                         (AtomSource("a", 1, 0, 9, "Same text"),), (), ())
    reserved = replace(first, id="b", clause_number="Фрагмент 0#2")
    other = replace(first, id="c", sources=(AtomSource("c", 2, 0, 9, "Same text"),))
    different = replace(first, id="d", text="Different")
    result = _disambiguate_tu_numbers("doc", [other, reserved, different], existing=[first])
    assert [a.clause_number for a in result] == ["Фрагмент 0#3", "Фрагмент 0#2", "Фрагмент 0"]
    assert result[0] == replace(other, clause_number="Фрагмент 0#3")
    assert result[1:] == [reserved, different]
