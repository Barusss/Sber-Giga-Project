"""Pilot regression: administrative rows are not engineering obligations."""
from types import SimpleNamespace

from app.core.models import Fragment
from app.requirements.atomization import atomize_fragments
from app.requirements.extraction import blank_signature_table_ids, is_table_header, extract_clauses
from app.requirements.source_coverage import source_coverage_ledger
from app.requirements.coverage import parameter_scope_disjoint, conflict_candidates
from app.requirements.schemas import TURequirement, ZNPClause, RequirementCategory
from app.requirements.znp_first import ZnPFirstAgent


def row(i, text, table="docx-table-1"):
    return Fragment(id=str(i), document_id="doc", page=1, position=i,
                    text=text, block_type="table_row", section_path="Раздел",
                    container_id=table)


def test_nominal_headers_are_not_requirements_but_rows_remain():
    assert is_table_header("Точка КЗ / режим | I(3)кз, кА | Iтерм, кА·√с")
    assert is_table_header("Объект | Условие | Минимальная степень защиты")
    assert not is_table_header("Шины 110 кВ, нормальный режим | 18,5 | 21,0")
    assert not is_table_header("Объект | При наличии двух линий | Степень защиты")
    fragments = [row(1, "Точка КЗ / режим | I(3)кз, кА | Iтерм, кА·√с"),
                 row(2, "Шины 110 кВ, нормальный режим | 18,5 | 21,0")]
    atoms = atomize_fragments("doc", fragments)
    assert len(atoms) == 1
    assert atoms[0].text == fragments[1].text
    assert [s.fragment_id for s in atoms[0].context_sources] == ["1"]
    assert len(extract_clauses(fragments)) == 1


def test_only_empty_proven_signature_table_is_administrative():
    fragments = [row(1, "Должность | Подпись | Дата"),
                 row(2, "Главный инженер | ______ | ______"),
                 row(3, "Руководитель проекта | ______ | ______"),
                 row(4, "1 | Номинальная мощность | МВт | 40", "docx-table-2")]
    assert blank_signature_table_ids(fragments) == {"1","2","3"}
    atoms = atomize_fragments("doc", fragments)
    assert all(s.fragment_id not in {"1","2","3"} for atom in atoms for s in atom.sources)
    ledger = source_coverage_ledger(fragments, atoms)
    assert ledger["excluded_by_reason"]["blank_signature_sheet"] == 3
    fragments[1].text = "Главный инженер | Только при наличии резерва | ______"
    assert not blank_signature_table_ids(fragments)


def test_reactive_axes_are_not_contradictions():
    upper = "5 | Верхняя граница реактивной мощности | Мвар | +90"
    lower = "4 | Реактивная мощность (потребление) | Мвар | −60"
    same_axis = "5 | Реактивная мощность (выдача) | Мвар | +80"
    assert parameter_scope_disjoint(upper, lower)
    assert not parameter_scope_disjoint(upper, same_axis)
    req = TURequirement(id="t", clause_number="5", category=RequirementCategory.power, text=upper)
    atom = ZNPClause(id="z", clause_number="4", text=lower)
    result = ZnPFirstAgent._validated_link(atom, req, {
        "relation":"conflicts","confidence":0.95,"tu_quote":upper,"znp_quote":lower
    }, 1)
    assert result is not None
    assert result["relation"] == "partial"
    assert not result["scope_consistent"]
    assert not conflict_candidates(req,[SimpleNamespace(id="z", text=lower)])


def test_different_network_calculation_rows_not_conflicts():
    assert parameter_scope_disjoint(
        "Шины 110 кВ, нормальный режим | 18,5 | 21,0",
        "Шины 110 кВ, после ввода установки | 22,8 | 26,3",
    )
    assert not parameter_scope_disjoint(
        "Шины 110 кВ, после ввода установки | 22,8 | 26,3",
        "Шины 110 кВ, после ввода установки | 25,8 | 29,3",
    )


def test_legacy_tabbed_contents_only_if_exact_body_heading_exists():
    from app.requirements.extraction import verified_toc_metadata_ids

    def fragment(i, text, block):
        return Fragment(id=str(i), document_id="doc", page=1, position=i,
                        text=text, block_type=block, section_path=None)
    fragments = [
        fragment(1, "Содержание", "toc"),
        fragment(2, "1. Общие положения\t2", "toc"),
        fragment(3, "Приложение А. Ссылочные документы\t5", "paragraph"),
        fragment(4, "1. Общие положения", "heading"),
        fragment(5, "1.1. Предусмотреть защиту.", "paragraph"),
        fragment(6, "Приложение А. Ссылочные документы", "heading"),
        fragment(7, "Предусмотреть напряжение\t110", "paragraph"),
    ]
    assert verified_toc_metadata_ids(fragments) == {"2","3"}
    assert "3" not in {fid for clause in extract_clauses(fragments) for fid in clause.fragment_ids}
    assert not verified_toc_metadata_ids(fragments[3:])


def test_cover_captions_require_proven_boundaries_and_matching_delivery_voltage():
    from app.requirements.extraction import verified_cover_caption_ids

    def fragment(i, text, block="paragraph", section=None, table=None):
        return Fragment(id=str(i), document_id="doc", page=1, position=i,
                        text=text, block_type=block, section_path=section,
                        container_id=table)

    fragments = [
        fragment(0, "ТЕХНИЧЕСКИЕ УСЛОВИЯ"),
        fragment(1, "на технологическое присоединение генерирующей установки"),
        fragment(2, "«Новая электростанция»"),
        fragment(3, "Технологическое присоединение к электрическим сетям 220 кВ"),
        fragment(4, "Шифр объекта: ТУ-42"),
        fragment(5, "Содержание", "toc"),
        fragment(6, "1. Основные параметры\t2", "toc"),
        fragment(7, "1. Основные параметры", "heading", "1. Основные параметры"),
        fragment(8, "№ | Параметр | Ед. изм. | Значение", "table_row",
                 "1. Основные параметры", "docx-table-1"),
        fragment(9, "1 | Номинальное напряжение выдачи мощности | кВ | 220",
                 "table_row", "1. Основные параметры", "docx-table-1"),
    ]
    assert verified_cover_caption_ids(fragments) == {"1", "3"}
    ledger = source_coverage_ledger(fragments, [])
    assert {row["fragment_id"] for row in ledger["records"]
            if row["reason"] == "verified_cover_caption"} == {"1", "3"}
    # A different cover voltage is not disposable metadata.
    fragments[9].text = "1 | Номинальное напряжение выдачи мощности | кВ | 110"
    assert verified_cover_caption_ids(fragments) == {"1"}
    assert "3" in source_coverage_ledger(fragments, [])["unclassified_fragment_ids"]
    # The same numeric value of another engineering parameter is insufficient.
    fragments[9].text = "1 | Номинальное напряжение генератора | кВ | 220"
    assert verified_cover_caption_ids(fragments) == {"1"}
    fragments[9].text = "1 | Класс напряжения схемы выдачи мощности | кВ | 220"
    assert verified_cover_caption_ids(fragments) == {"1", "3"}
    extra = fragment(10, "2 | Номинальное напряжение выдачи мощности | кВ | 110",
                     "table_row", "1. Основные параметры", "docx-table-1")
    assert verified_cover_caption_ids([*fragments, extra]) == {"1"}
    assert not verified_cover_caption_ids([f for f in fragments if f.id != "5"])
    fragments[1].text += " только при наличии резерва"
    assert not verified_cover_caption_ids(fragments)
    fragments[1].text = "на строительство генерирующей установки"
    fragments[3].extraction_method = "ocr"
    assert not verified_cover_caption_ids(fragments)
