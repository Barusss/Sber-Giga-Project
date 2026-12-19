"""Regression cases for native PDF list layout and qualitative evidence."""
import json

import fitz
import pytest

from app.ai.embeddings import EmbeddingService
from app.documents.parser import TABLE_REVIEW, extract_blocks
from app.requirements.coverage import build_obligations, conflict_candidates, validate_coverage_response
from app.requirements.znp_first import ZnPFirstAgent
from test_znp_first import PositiveAI, atom, requirement


def native_pdf(text, *, grid=False):
    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((40, 50), text, fontname="cour", fontsize=10)
    if grid:
        page.draw_line((160, 30), (160, 120))
    return extract_blocks(pdf.tobytes(), ".pdf")


@pytest.mark.parametrize("text", [
    "1.1. Install the following equipment:\n   - Pump with a rated flow\n     of 20 litres per second;\n   - Emergency generator.",
    "1.1. Design documentation:\n   1. Electrical design with\n      auxiliary equipment;\n   2. Hydraulic design.",
    "1.2.1. Design of the cooling system, including\n       a redundant pump.",
    "    This is the first line of a long ordinary paragraph\nwith a wrapped continuation.",
])
def test_native_flow_without_table_geometry(text):
    blocks = native_pdf(text)
    assert len(blocks) == 1
    assert blocks[0].text == text.strip()
    assert blocks[0].container_id is None


@pytest.mark.parametrize("text,grid", [
    ("1. Device          Rated power\n   - Pump          7 kW\n   - Motor         9 kW", False),
    ("1. Device\n   - Pump\n   - Motor", True),
    ("1. Device\n         7 kW\n         9 kW", False),
    ("1. Device\n   - Pump\n               7 kW", False),
    ("1. Device\n   7 kW", False),
])
def test_ambiguous_layout_retains_guard(text, grid):
    assert native_pdf(text, grid=grid)[0].container_id == TABLE_REVIEW + ":1"


@pytest.mark.parametrize("citation,expected", [
    ("Состав оборудования: газовая турбина и трансформатор.", False),
    ("Система возбуждения с АРВ слабого действия.", False),
    ("Установлена система возбуждения с АРВ сильного действия.", True),
    ("Установлена система возбуждения с АРВ СД.", True),
    ("Система возбуждения с АРВ СД; предусмотрен АРВ слабого действия.", False),
])
def test_positive_coverage_requires_cited_excitation_mode(citation, expected):
    req = requirement("Система возбуждения генератора с АРВ сильного действия.")
    link = {"link_id": "1", "quote": citation, "atom_text": citation,
            "tu_quote": req.text, "warnings": [], "coverage_scope_consistent": True}
    result = validate_coverage_response(req, build_obligations(req)[0], [link],
        {"covered": True, "object_consistent": True, "evidence_ids": ["1"], "reasoning": "Да"})
    assert (result["status"] == "fulfilled") == expected


def test_qualitative_opposition_detected_across_clauses_even_without_coverage():
    req = requirement("Система возбуждения генератора с АРВ сильного действия.")
    weak = atom(1, "Турбогенератор ТЗФГ-236-2У3 с АРВ слабого действия.")
    assert [c["atom_id"] for c in conflict_candidates(req, [weak])] == [weak.id]

    class Model(PositiveAI):
        def __init__(self):
            self.audit_ids = []

        def complete_json(self, *, system_prompt, user_prompt):
            payload = json.loads(user_prompt)
            if "candidates" in payload and "tu_candidates" not in payload:
                self.audit_ids += [row["atom_id"] for row in payload["candidates"]]
                return {"conflicts": [], "uncertain_ids": []}
            return super().complete_json(system_prompt=system_prompt, user_prompt=user_prompt)

    model = Model()
    result = ZnPFirstAgent(ai_client=model, embedder=EmbeddingService(enabled=False),
                          targeted_enabled=False).verify_all([req], [weak])
    assert weak.id in model.audit_ids
    item = result.checked_requirements[0]
    assert item.status.value == "needs_review"
    assert weak.id in item.validation_details["contradiction_audit"]["uncertain_atom_ids"]


def test_local_source_recovery_does_not_inherit_other_fragments_table_warning():
    from app.core.models import Fragment
    from app.requirements.source_recovery import source_candidates

    plain = Fragment(id="plain", document_id="d", page=1, position=0,
                     block_type="paragraph", text="Техническое условие.", extraction_method="text")
    table = Fragment(id="table", document_id="d", page=1, position=1,
                     block_type="paragraph", text="123", extraction_method="text",
                     container_id=TABLE_REVIEW + ":1")
    ledger = {"records": [{"fragment_id": f.id, "role": "unclassified"} for f in [plain, table]]}
    candidates = source_candidates([plain, table], ledger, side="tu")
    assert TABLE_REVIEW not in candidates[0].atom.warnings and candidates[0].payload is not None
    assert TABLE_REVIEW in candidates[1].atom.warnings and candidates[1].payload is None
    legacy = source_candidates([plain, table], ledger, side="tu", layout_unverified=True)
    assert all(TABLE_REVIEW in candidate.atom.warnings for candidate in legacy)
    assert legacy[0].payload is not None
    assert legacy[1].payload is None  # Numeric-only fragment has no readable role text
