from types import SimpleNamespace
from app.requirements.stage_diagnostics import requirement_stage_summary


def test_stage_summary_counts_source_downgrade_separately():
    row = SimpleNamespace(status="needs_review", validation_details={
        "matches": [{"link_id": "e"}],
        "obligation_coverage": [{"checked": True, "status": "fulfilled"}],
        "contradiction_audit": {"complete": True},
        "source_coverage_incomplete": True,
        "source_coverage_block_reason": "dependent_source_gap",
    })
    result = requirement_stage_summary(SimpleNamespace(checked_requirements=[
        row, SimpleNamespace(status="needs_review", validation_details={})]))
    assert result["counts"]["requirements"] == 2
    assert result["counts"]["with_validated_links"] == 1
    assert result["counts"]["without_validated_links"] == 1
    assert result["counts"]["all_conditions_fulfilled"] == 1
    assert result["counts"]["source_blocked"] == 1
    assert result["source_blocking_reasons"] == {"source_coverage:dependent_source_gap": 1}


def test_offline_structural_benchmark_has_no_accuracy_claim(tmp_path):
    from docx import Document
    from scripts.benchmark_structural_sources import evaluate
    source = tmp_path / "source.docx"
    doc = Document()
    doc.add_paragraph("1. Установить насос.")
    doc.save(source)
    result = evaluate(source, "tu")
    assert result["atoms"] == 1
    assert result["paid_calls"] == 0
    assert result["accuracy_measured"] is False
    assert "Установить насос" not in repr(result)
