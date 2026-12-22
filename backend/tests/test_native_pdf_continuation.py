"""Regression: wrapped PDF clauses must not become headings plus tails."""
import fitz
import pytest

from app.core.models import Fragment
from app.documents.parser import extract_blocks
from app.requirements.atomization import atomize_fragments


def make_pdf(lines, *, grid=False):
    with fitz.open() as document:
        page = document.new_page()
        for x, y, text, font in lines:
            page.insert_text((x, y), text, fontsize=11, fontname=font)
        if grid:
            page.draw_rect(fitz.Rect(35, 60, 300, 140))
        return document.tobytes()


def test_wrapped_numbered_clause_keeps_prefix_and_numeric_continuation():
    data = make_pdf([
        (50, 80, "1.1. The controller reads the", "helv"),
        (50, 98, "5 V reference.", "helv"),
        (50, 130, "1.2. A separate requirement.", "helv"),
    ])
    with fitz.open(stream=data, filetype="pdf") as document:
        raw = document[0].get_text("blocks")
        assert len(raw) == 3
    blocks = extract_blocks(data, ".pdf")
    assert len(blocks) == 2
    assert blocks[0].text == "1.1. The controller reads the\n5 V reference."
    assert blocks[0].block_type == "paragraph"
    assert blocks[0].page == 1
    assert blocks[0].bbox == [
        round(raw[0][0], 2), round(raw[0][1], 2),
        round(max(raw[0][2], raw[1][2]), 2), round(raw[1][3], 2),
    ]
    fragments = [Fragment(
        id=str(i), document_id="doc", page=b.page, position=b.position,
        text=b.text, block_type=b.block_type, section_path=b.section_path,
        bbox=b.bbox, container_id=b.container_id, extraction_method=b.extraction_method,
    ) for i, b in enumerate(blocks)]
    atoms = atomize_fragments("doc", fragments, merge_numbered_children=False)
    assert [a.clause_number for a in atoms] == ["1.1", "1.2"]
    assert atoms[0].text == blocks[0].text
    assert atoms[0].sources[0].text == blocks[0].text


@pytest.mark.parametrize("second,grid", [
    ((50, 98, "1.2. Independent item.", "helv"), False),
    ((50, 98, "separate paragraph.", "hebo"), False),
    ((50, 140, "separate paragraph.", "helv"), False),
    ((300, 98, "other column.", "helv"), False),
    ((50, 98, "other table cell.", "helv"), True),
])
def test_native_continuations_do_not_cross_structural_boundaries(second, grid):
    blocks = extract_blocks(make_pdf([
        (50, 80, "1.1. First numbered text", "helv"),
        second,
    ], grid=grid), ".pdf")
    assert len(blocks) == 2
    assert blocks[0].text == "1.1. First numbered text"
    assert blocks[1].text == second[2]


def test_wrapped_section_heading_still_has_its_child():
    blocks = extract_blocks(make_pdf([
        (50, 80, "1. Section title", "hebo"),
        (50, 98, "continued title", "hebo"),
        (50, 130, "1.1. A separate requirement.", "helv"),
    ]), ".pdf")
    assert blocks[0].text == "1. Section title\ncontinued title"
    assert blocks[0].block_type == "heading"
    assert blocks[1].section_path == blocks[0].text


def test_capitalized_continuation_requires_measured_line_width():
    blocks = extract_blocks(make_pdf([
        (50, 80, "1.1. The controller mode selector is configured as", "helv"),
        (50, 98, "Automatic/Manual.", "helv"),
        (50, 130, "1.2. The controller mode selector is configured safely.", "helv"),
    ]), ".pdf")
    assert blocks[0].text.endswith("\nAutomatic/Manual.")
    assert len(blocks) == 2


def test_short_heading_does_not_absorb_capitalized_body():
    blocks = extract_blocks(make_pdf([
        (50, 80, "1. Section", "helv"),
        (50, 98, "An independent paragraph.", "helv"),
        (50, 130, "1.1. The controller mode selector is configured safely.", "helv"),
    ]), ".pdf")
    assert blocks[0].block_type == "heading"
    assert blocks[1].text == "An independent paragraph."
