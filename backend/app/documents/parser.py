"""Extract ordered, traceable text blocks from PDFs and DOCX files.

Physical DOCX page numbers cannot be known without rendering: page=1 is a
logical placeholder, and its fragment type/section is preserved instead.
"""
from collections import Counter
from dataclasses import dataclass, replace
from io import BytesIO
import re

import fitz
from app.core.config import settings
from docx import Document as WordDocument
from docx.table import Table
from docx.text.paragraph import Paragraph


class UnsupportedFile(ValueError):
    pass


TABLE_REVIEW = "table_structure_unverified"
OCR_OPERATOR_REVIEW = "ocr_numeric_operator_unverified"


def ocr_operator_requires_review(fragment) -> bool:
    # OCR may drop the lower stroke of ± and produce a perfectly plausible
    # plus sign. A text span alone cannot certify this glyph. Preserve the
    # recognised text (including a genuine plus); require visual verification.
    return (fragment.extraction_method == "ocr"
            and bool(re.search(r"\d\s*\+\s*[−-]?\s*\d", fragment.text or "")))


def pdf_layout_version(version, blocks):
    if any((b.container_id or "").startswith(TABLE_REVIEW) or b.extraction_method == "ocr"
           for b in blocks):
        return version + "+review1"
    return version + "+flow1"


def requires_pdf_layout_review(document):
    return ((document.filename.lower().endswith(".pdf") or document.stored_path.lower().endswith(".pdf"))
            and not document.extraction_version.endswith("+flow1"))


def has_local_pdf_layout_markers(document, fragments):
    return document.extraction_version.endswith("+review1") and any(
        (fragment.container_id or "").startswith(TABLE_REVIEW)
        for fragment in fragments
    )


@dataclass(frozen=True)
class ExtractedBlock:
    page: int
    position: int
    text: str
    block_type: str = "paragraph"
    section_path: str | None = None
    bbox: list[float] | None = None
    extraction_method: str = "text"
    # Stable within one extraction; distinguishes adjacent DOCX tables sharing
    # the same section_path and repeated numbered row labels.
    container_id: str | None = None



# Most engineering DOCX files use numbered headings, but some use "Normal"
# instead of Word heading styles. Detect those only if the document has no
# styled headings, avoiding confusion with numbered requirements in a TU.
_ROOT = re.compile(r"^([1-9]\d?)\.\s+(.+)$")
_SUBHEADING = re.compile(r"^([1-9]\d?(?:\.\d{1,2}){1,2})\.\s+(.+)$")
_APPENDIX = re.compile(r"^Приложение\s+[А-ЯA-Z]\s*[.\-:]\s*.+$", re.I)


def heading_level(text: str, style: str, allow_unstyled: bool = True) -> int | None:
    if style.startswith(("heading", "заголовок")):
        match = re.search(r"\d+", style)
        return min(int(match.group()) if match else 1, 3)

    if not allow_unstyled or style.startswith("list"):
        return None
    root = _ROOT.match(text)
    if root:
        letters = "".join(ch for ch in root.group(2) if ch.isalpha())
        if (letters and len(text) <= 200 and not _CONTENTS_LINE.search(text)
                and not _OCR_CLAUSE_VERBS.search(text)
                and (letters == letters.upper() or not text.endswith((".", ";", "!", "?")))):
            return 1
    sub = _SUBHEADING.match(text)
    if sub and len(text) <= 145 and not text.endswith((".", ";", "!", "?")):
        return min(sub.group(1).count(".") + 1, 3)
    if _APPENDIX.match(text) and len(text) <= 150:
        return 1
    return None


def _extract_docx(data: bytes) -> list[ExtractedBlock]:
    doc = WordDocument(BytesIO(data))
    blocks: list[ExtractedBlock] = []
    headings: dict[int, str] = {}
    elements = list(doc.iter_inner_content())
    # Word sometimes formats TOC entries as actual Heading paragraphs,
    # without dotted leaders or page numbers. Only recognise such entries
    # when the same heading occurs later in the document body.
    has_styled_headings = any(
        isinstance(item, Paragraph) and item.style
        and (item.style.name or "").lower().startswith(("heading", "заголовок"))
        for item in elements
    )
    in_toc = False
    first_index_heading = None
    remaining_headings = Counter()
    outlined_headings = Counter()
    for item in elements:
        if isinstance(item, Paragraph):
            title = item.text.strip()
            style = (item.style.name or "").lower() if item.style else ""
            if heading_level(title, style, allow_unstyled=not has_styled_headings):
                remaining_headings[title] += 1
                if style.startswith(("heading", "заголовок")) or item._p.xpath("./w:pPr/w:outlineLvl"):
                    outlined_headings[title.casefold()] += 1
    table_index = 0

    for element in elements:
        if isinstance(element, Paragraph):
            content = element.text.strip()
            if not content:
                continue
            style = (element.style.name or "").lower() if element.style else ""
            level = heading_level(content, style, allow_unstyled=not has_styled_headings)
            key = content.casefold()
            if level:
                remaining_headings[content] -= 1
                if style.startswith(("heading", "заголовок")) or element._p.xpath("./w:pPr/w:outlineLvl"):
                    outlined_headings[key] -= 1
            # Explicit Word TOC styles are structural provenance, not content.
            if re.match(r"^toc(?:\s*\d+|\s+heading)?$", style):
                blocks.append(ExtractedBlock(1, len(blocks), content, "toc"))
                continue

            if content.casefold() in {"содержание", "оглавление"}:
                in_toc = True
                first_index_heading = None
                headings.clear()
                blocks.append(ExtractedBlock(1, len(blocks), content, "toc"))
                continue

            if in_toc:
                # The first repeated heading marks the return to the body.
                is_repeated_heading = (
                    bool(level) and key != first_index_heading
                    and (remaining_headings[content] > 0 or outlined_headings[key] > 0)
                )
                if is_repeated_heading and first_index_heading is None:
                    first_index_heading = key
                if (_is_toc_entry(content) or _PAGE_FOOTER.match(content)
                        or is_repeated_heading):
                    blocks.append(ExtractedBlock(1, len(blocks), content, "toc"))
                    continue
                # Keep a nonmatching heading visible. Later entries can still
                # match before the body repeats the first confirmed heading.
                in_toc = bool(level and first_index_heading and key != first_index_heading
                              and outlined_headings[first_index_heading])

            if level:
                headings[level] = content
                for previous in list(headings):
                    if previous > level:
                        del headings[previous]

            section = " / ".join(headings[i] for i in sorted(headings)) or None
            block_type = "heading" if level else "paragraph"
            blocks.append(ExtractedBlock(
                1, len(blocks), content, block_type, section,
            ))
        elif isinstance(element, Table):
            table_index += 1
            container_id = f"docx-table-{table_index}"
            section = " / ".join(headings[i] for i in sorted(headings)) or None
            for row in element.rows:
                content = " | ".join(cell.text.strip() for cell in row.cells)
                if content.strip(" |"):
                    if in_toc and not _is_toc_entry(content):
                        in_toc = False
                    block_type = "toc" if in_toc else "table_row"
                    blocks.append(ExtractedBlock(
                        1, len(blocks), content, block_type,
                        None if in_toc else section, container_id=container_id,
                    ))
    return blocks



# Scan OCR has no Word styles. Recover only unambiguous numbered section
# headings; a numbered engineering requirement must remain ordinary prose.
_OCR_CLAUSE_VERBS = re.compile(
    r"\b(?:долж(?:ен|на|но|ны)|обязан\w*|предусматрива\w*|"
    r"обеспечива\w*|устанавлива\w*|выполня\w*|"
    r"применя\w*|производ\w*|необходим\w*|"
    r"установить|выполнить|обеспечить|предусмотреть|разработать|"
    r"подключить|соблюдать|следует)\b", re.I,
)
_PAGE_FOOTER = re.compile(
    r"^\s*(?:стр(?:аница)?\.?\s*)?\d{1,4}\s*(?:из|/)\s*\d{1,4}\s*$",
    re.I,
)
_NUMBERED_LINE = re.compile(
    r"^\s*\d{1,3}(?:\.\d{1,3}){0,5}[.)]?\s+"
)
_BULLET_LINE = re.compile(r"^\s*[-—–•●]\s+\S")
_CONTENTS_LINE = re.compile(r"(?:\.{3,}|…{2,})\s*\d{1,4}\s*$")


def _is_toc_entry(text: str) -> bool:
    return bool(
        _CONTENTS_LINE.search(text)
        or (re.search(r"\s+\d{1,4}\s*$", text)
            and _NUMBERED_LINE.match(text)
            and not _OCR_CLAUSE_VERBS.search(text))
    )


def _ocr_heading_level(text: str) -> int | None:
    """Conservative layout inference: never promote a numbered command."""
    if _OCR_CLAUSE_VERBS.search(text) or re.search(r"\bсохранить\b", text, re.I):
        return None
    if _NUMBERED_LINE.match(text) and re.search(
        r"\d\s*(?:°\s*[СC]|шт\.?)\s*[,;]", text, re.I,
    ):
        return None
    # In scanned conditions, 1.2.3. is usually an atomic requirement,
    # not a section heading. Avoid assuming one from noisy OCR typography.
    if re.match(r"^\s*\d{1,3}(?:\.\d{1,3}){2,}[.)]?\s+", text):
        return None
    return heading_level(text, "", allow_unstyled=True)


def _detached_numbers(lines):
    """Number labels followed separately by nearby text on the same baseline."""
    labels = {}
    for index, (text, box, _) in enumerate(lines):
        number = re.fullmatch(r"(\d{1,3})[.)]?", text)
        if not number:
            continue
        for body, other, _ in lines[index + 1:]:
            if (len(body) >= 12 and body[0].isalpha()
                    and abs(box[1] - other[1]) <= 3 and 0 < other[0] - box[2] <= 24):
                labels[number[1]] = box
                break
    for anchor in labels.values():
        column = {number: box for number, box in labels.items() if abs(box[0] - anchor[0]) <= 4}
        if len(column) >= 3:
            return column
    return {}


def _ocr_lines(page, picture, page_idx: int, *, psm: int = 3):
    """Read OCR word coordinates once, retaining line order and real PDF boxes."""
    if settings.ocr_backend == "paddleocr":
        from app.documents.ocr import paddle_lines
        return paddle_lines(page, picture, page_idx)
    import pytesseract

    def read(image):
        return pytesseract.image_to_data(
            image, lang="rus+eng", config=f"--oem 1 --psm {psm}",
            output_type=pytesseract.Output.DICT, timeout=settings.ocr_timeout_seconds,
        )

    data = read(picture)
    # A vertically oriented line is observable evidence of a rotated scan.
    # Do not rotate ordinary pages or replace symbols based on guesses.
    line_indices = [i for i, level in enumerate(data.get("level", [])) if int(level) == 4]
    vertical = line_indices and all(data["height"][i] > 1.5 * data["width"][i]
                                    for i in line_indices)
    if psm == 3 and vertical:
        def score(result):
            words = [(len(text.strip()), max(0.0, float(conf)))
                     for text, conf in zip(result["text"], result.get("conf", []))
                     if text.strip()]
            return sum(length * conf for length, conf in words) / max(1, sum(length for length, _ in words))

        best_score = score(data)
        best = None
        angle = None
        for rotation in (90, 270):
            try:
                candidate = read(picture.rotate(rotation, expand=True))
            except RuntimeError:
                continue
            candidate_score = score(candidate)
            if candidate_score >= max(70.0, best_score + 15.0):
                best, angle, best_score = candidate, rotation, candidate_score
        if best is not None:
            # Convert the selected recognition boxes back to the original
            # raster coordinate system before mapping them to PDF points.
            for i, (left, top, width, height) in enumerate(zip(
                    best["left"], best["top"], best["width"], best["height"])):
                if angle == 90:
                    best["left"][i], best["top"][i] = picture.width - top - height, left
                else:
                    best["left"][i], best["top"][i] = top, picture.height - left - width
                best["width"][i], best["height"][i] = height, width
            data = best
    scale_x = float(page.rect.width) / picture.width
    scale_y = float(page.rect.height) / picture.height
    lines = []
    key = None
    words = []
    coords = []

    def flush():
        if not words:
            return
        box = [
            round(min(c[0] for c in coords) * scale_x, 2),
            round(min(c[1] for c in coords) * scale_y, 2),
            round(max(c[2] for c in coords) * scale_x, 2),
            round(max(c[3] for c in coords) * scale_y, 2),
        ]
        lines.append((" ".join(words), box, key[:2]))

    for index, raw in enumerate(data["text"]):
        word = (raw or "").strip()
        if not word:
            continue
        line_key = tuple(
            int(data[field][index])
            for field in ("block_num", "par_num", "line_num")
        )
        if key is not None and line_key != key:
            flush()
            words = []
            coords = []
        key = line_key
        words.append(word)
        left = float(data["left"][index])
        top = float(data["top"][index])
        width = float(data["width"][index])
        height = float(data["height"][index])
        coords.append((left, top, left + width, top + height))
    flush()
    if psm == 3:
        detached = _detached_numbers(lines)
        if detached:
            # Tesseract's single-column mode can reunite the labels and body.
            # Keep the first pass if any verified label lacks a numbered row.
            try:
                aligned = _ocr_lines(page, picture, page_idx, psm=4)
            except RuntimeError:
                return lines
            joined = set()
            for text, box, _ in aligned:
                prefix = re.match(r"^(\d{1,3})[.)]?\s+(?:[|—–-]\s*)?\w", text)
                if prefix and prefix[1] in detached:
                    label = detached[prefix[1]]
                    if abs(box[0] - label[0]) <= 4 and abs(box[1] - label[1]) <= 4:
                        joined.add(prefix[1])
            if joined == detached.keys():
                return aligned
    return lines


def _pdf_block_type(text: str, toc_mode: bool, level: int | None) -> str:
    if _PAGE_FOOTER.match(text):
        return "page_furniture"
    if toc_mode or _CONTENTS_LINE.search(text):
        return "toc"
    if level is not None:
        return "heading"
    return "paragraph"


def _ocr_page_blocks(page, picture, page_idx, sections, toc_mode):
    lines = _ocr_lines(page, picture, page_idx)
    output = []
    pending = None

    def flush():
        nonlocal pending
        if pending is not None:
            output.append(pending)
        pending = None

    for content, box, para_key in lines:
        text = content.strip()
        if not text:
            continue

        if text.casefold() in {"содержание", "оглавление"}:
            flush()
            sections.clear()
            toc_mode = True
            output.append((text, "toc", None, box, None))
            continue

        level = _ocr_heading_level(text)
        if toc_mode and not _is_toc_entry(text) and not _PAGE_FOOTER.match(text):
            # Unknown layout must stay searchable. Do not require uppercase
            # typography to end a TOC, especially with wrapped scan headings.
            toc_mode = False

        if level is not None and not toc_mode:
            flush()
            sections[level] = text
            for other in list(sections):
                if other > level:
                    del sections[other]

        block_type = _pdf_block_type(text, toc_mode, level)
        section = " / ".join(sections[i] for i in sorted(sections)) or None

        # Tesseract paragraph IDs join wrapped lines. Never swallow a new
        # requirement, bullet, heading or page footer in the previous block.
        separate = (
            block_type != "paragraph"
            or _NUMBERED_LINE.match(text)
            or _BULLET_LINE.match(text)
            or pending is None
            or pending[1] != "paragraph"
            or pending[2] != section
            or pending[4] != para_key
        )
        if separate:
            flush()
            pending = (text, block_type, section, box, para_key)
        else:
            prev_text, prev_kind, prev_section, prev_box, prev_key = pending
            pending = (
                prev_text + " " + text, prev_kind, prev_section,
                [min(prev_box[0], box[0]), min(prev_box[1], box[1]),
                 max(prev_box[2], box[2]), max(prev_box[3], box[3])],
                prev_key,
            )

    flush()
    return [
        ExtractedBlock(
            page_idx, position, text, kind,
            None if kind == "toc" else section, box, "ocr",
        )
        for position, (text, kind, section, box, _) in enumerate(output)
    ], toc_mode


def _scan_dominates_page(page) -> bool:
    """Detect a scanned image with only a partial native text overlay."""
    for info in page.get_images(full=True):
        for rect in page.get_image_rects(info[0]):
            if rect.get_area() >= 0.55 * page.rect.get_area():
                return True
    return False


def _native_page_footer(text: str, bbox: list[float], page, page_idx: int) -> bool:
    if _PAGE_FOOTER.fullmatch(text):
        return True
    # Standalone values are page furniture only with positional proof.
    return (text == str(page_idx)
            and bbox[1] >= page.rect.height * 0.92
            and abs((bbox[0] + bbox[2]) / 2 - page.rect.width / 2) <= page.rect.width * 0.1)


def _split_native_numbered_blocks(page, native):
    """Recover explicit numbered boundaries inside a MuPDF text block.

    Use only exact line reconstruction and original line geometry. Retain
    all text and leave page-level table warnings unchanged. Do not split
    bare integers, dates, bullet lists or arbitrary line wraps.
    """
    by_box = {tuple(round(float(x), 2) for x in block["bbox"]): block
              for block in page.get_text("dict", sort=True)["blocks"]
              if block.get("type") == 0}
    for text, box in native:
        block = by_box.get(tuple(box))
        lines = block.get("lines", []) if block else []
        literal = ["".join(span["text"] for span in line["spans"]) for line in lines]
        if len(lines) < 2 or "\n".join(literal).strip() != text:
            yield text, box
            continue
        starts = [0] + [
            i for i, value in enumerate(literal[1:], 1)
            if re.match(r"^\s*\d{1,3}(?:\.\d{1,3})+\.[ \t]+\S", value)
            and abs(lines[i]["bbox"][0] - lines[0]["bbox"][0]) <= 4
        ] + [len(lines)]
        if len(starts) == 2:
            yield text, box
            continue
        for left, right in zip(starts, starts[1:]):
            selected = [line["bbox"] for line in lines[left:right]]
            bounds = [min(b[0] for b in selected), min(b[1] for b in selected),
                      max(b[2] for b in selected), max(b[3] for b in selected)]
            part = "\n".join(literal[left:right]).strip()
            if part:
                yield part, [round(float(x), 2) for x in bounds]


# Explicit list markers, unlike bare numbers in a detached column.
_FLOW_MARKER = re.compile(r"(?:[-—–•●▪◦]|\d{1,3}(?:\.\d{1,3})*[.)]|[а-яa-z][.)])\s+", re.I)


def _join_native_numbered_continuations(page, native, furniture):
    """Join proven same-paragraph PDF lines before inferring headings.

    Only plain, single-column text with continuous geometry and matching font
    is eligible. Keep explicit list boundaries, separate paragraphs, page
    furniture and structural uncertainty intact.
    """
    if page.get_images() or any(not _margin_rule(d, page) for d in page.get_drawings()):
        return native

    styles = {}
    for block in page.get_text("dict", sort=True)["blocks"]:
        if block.get("type") != 0:
            continue
        spans = [span for line in block["lines"] for span in line["spans"] if span["text"].strip()]
        style = {(span["font"], round(span["size"], 2), span["flags"]) for span in spans}
        if len(style) == 1:
            styles[tuple(round(float(x), 2) for x in block["bbox"])] = next(iter(style))

    boxes = [box for _, box in native]
    words = page.get_text("words")

    def wrapped_at_margin(previous, current, style):
        # A capitalized continuation is less certain. Require evidence that
        # its first word would not fit on the preceding line in this column.
        aligned = [b[2] for b in boxes if abs(b[0] - previous[0]) <= 4
                   and styles.get(tuple(b)) == style]
        if len(aligned) < 3:
            return False
        right = max(aligned)
        first = min((w for w in words if current[0] - .1 <= w[0] <= current[2]
                     and current[1] - .1 <= w[1] <= current[3]
                     and w[3] <= current[3] + .1),
                    key=lambda w: (w[1], w[0]), default=None)
        return bool(first and previous[2] < right
                    and previous[2] + first[2] - first[0] > right + 1)

    def isolated(box):
        return not any(other is not box and min(box[3], other[3]) >
                       max(box[1], other[1]) + 1 for other in boxes)

    result = []
    previous_box = None
    for text, box in native:
        if result and previous_box is not None:
            prefix, bounds = result[-1]
            gap = box[1] - previous_box[3]
            height = min(previous_box[3] - previous_box[1], box[3] - box[1])
            style = styles.get(tuple(previous_box))
            # A bare number followed by units may be the continuation of
            # a threshold. Only explicit list markers prove a new item.
            continued = (
                _NUMBERED_LINE.match(prefix) and _FLOW_MARKER.match(prefix)
                and not prefix.rstrip().endswith((".", ";", "!", "?", ":"))
                and text and (text[0].islower() or text[0].isdigit()
                              or (style is not None and wrapped_at_margin(previous_box, box, style)))
                and not _FLOW_MARKER.match(text)
                and not furniture(prefix, bounds) and not furniture(text, box)
                and style is not None and style == styles.get(tuple(box))
                and abs(previous_box[0] - box[0]) <= 4
                and 0 <= gap <= height * .8
                and isolated(previous_box) and isolated(box)
            )
            if continued:
                result[-1] = (prefix + "\n" + text,
                              [min(bounds[0], box[0]), min(bounds[1], box[1]),
                               max(bounds[2], box[2]), max(bounds[3], box[3])])
                previous_box = box
                continue
        result.append((text, box))
        previous_box = box
    return result


def _indented_native_flow(lines):
    """Prove common paragraph/list indentation using actual word positions.

    Only called for non-overlapping lines on a page without competing blocks,
    images or body drawings, and without large intra-line word gaps.
    A continuation must align with an observed list marker or its text;
    unexplained offsets still require review.
    """
    if len(lines) < 2:
        return False
    ordered = [sorted(line, key=lambda word: word[0]) for line in lines]
    base = min(line[0][0] for line in ordered)
    starts = [line[0][0] for line in ordered]
    height = max(word[3] - word[1] for line in ordered for word in line)
    tolerance = 4

    def close(x, positions):
        return any(abs(x - position) <= tolerance for position in positions)

    continuation = [base]
    saw_marker = False
    previous_text = ""
    for line in ordered:
        x = line[0][0]
        words = [word[4] for word in line]
        line_text = " ".join(words)
        marker = _FLOW_MARKER.match(line_text)
        # A detached bare value or value/unit pair may be a table cell
        # even if it happens to sit on the expected hanging indent.
        if not marker and re.fullmatch(
            r"[+−-]?\d[\d\s.,±…%/≤≥<>-]*(?:\s*[а-яa-z°]{1,6})?[.;]?",
            line_text, re.I,
        ):
            # A wrapped normative reference is a textual continuation,
            # when the immediately preceding line ends in its explicit prefix
            # and the code aligns with the observed list text indent.
            normative_wrap = (
                saw_marker and x > base + tolerance and close(x, continuation)
                and re.search(r"\b(?:ГОСТ(?:\s+Р)?|СТО|РД|СП)\s*$", previous_text, re.I)
                and re.fullmatch(r"\d{3,}(?:[.-]\d+)+[.;]?", line_text)
            )
            if not normative_wrap:
                return False
        if marker and x <= base + 6 * height:
            # Numbered lists can include a repeated numbering prefix.
            continuation = [base, x]
            prefix = 0
            while prefix < len(words):
                match = _FLOW_MARKER.match(" ".join(words[prefix:]))
                if not match:
                    break
                prefix += len(match.group().split())
                if prefix < len(line):
                    continuation.append(line[prefix][0])
            saw_marker = True
        elif not close(x, continuation):
            break
        previous_text = line_text
    else:
        if saw_marker:
            return True

    # A conventional first-line paragraph indent, followed by a single
    # consistent left margin. Require a long, visibly wrapped first line.
    first = ordered[0]
    return (tolerance < starts[0] - base <= 2.5 * height
            and all(close(x, [base]) for x in starts[1:])
            and first[-1][2] - first[0][0] >= 10 * height
            and not re.search(r"[.!?;:]$", first[-1][4])
            and not any(_FLOW_MARKER.match(" ".join(word[4] for word in line))
                        for line in ordered))


def _margin_rule(drawing, page):
    # A single horizontal page decoration outside the body does not make
    # ordinary paragraphs into a table. Any other vector geometry remains
    # ambiguous, including grids in the body.
    items = drawing.get("items", [])
    if len(items) != 1 or items[0][0] != "l":
        return False
    a, b = items[0][1:]
    return (abs(a.y - b.y) <= 0.5
            and (a.y <= page.rect.height * 0.07
                 or a.y >= page.rect.height * 0.93))


def _numbered_heading_before_child(text, following):
    # A wrapped section heading can be recognized by its explicit child,
    # not by guessing a heading from arbitrary multiline prose.
    joined = " ".join(text.split())
    level = _ocr_heading_level(joined)
    parent = re.match(r"^(\d+(?:\.\d+)*)\.\s+", joined)
    child = re.match(r"^(\d+(?:\.\d+)*)\.\s+", following)
    if (level and parent and child
            and child.group(1).startswith(parent.group(1) + ".")):
        return level
    return None


def _repeated_margin_footers(document):
    # Repeated pagination at a fixed bottom position, including a source
    # page label plus the exported page counter in the same text block.
    # Never classify a standalone engineering number by repetition alone.
    counts = Counter()
    for page in document:
        keys = set()
        for entry in page.get_text("blocks", sort=True):
            if len(entry) <= 6 or entry[6] != 0 or entry[1] < page.rect.height * .92:
                continue
            text = entry[4].strip()
            lines = text.splitlines()
            if (len(lines) in (1, 2)
                    and _PAGE_FOOTER.fullmatch(lines[-1])
                    and all(_PAGE_FOOTER.fullmatch(line.removeprefix("Исходная ").removeprefix("исходная "))
                            for line in lines)):
                keys.add((re.sub(r"\d+", "#", text), round(entry[1] / 2)))
        counts.update(keys)
    return {key for key, count in counts.items() if count >= 3}


def _repeated_margin_headers(document):
    """Repeated short native text at the same top-page position is furniture."""
    pages = Counter()
    for page in document:
        keys = set()
        for entry in page.get_text("blocks", sort=True):
            if len(entry) <= 6 or entry[6] != 0:
                continue
            text = entry[4].strip()
            if (text and len(text) <= 200 and "\n" not in text
                    and entry[3] <= page.rect.height * 0.075
                    and not _NUMBERED_LINE.match(text)
                    and not _OCR_CLAUSE_VERBS.search(text)):
                keys.add((text, round(entry[1] / 2)))
        pages.update(keys)
    return {key for key, count in pages.items() if count >= 3}


def extract_blocks(data: bytes, extension: str) -> list[ExtractedBlock]:
    blocks: list[ExtractedBlock] = []
    if extension == ".pdf":
        sections: dict[int, str] = {}
        toc_mode = False
        with fitz.open(stream=data, filetype="pdf") as document:
            if len(document) > settings.max_pdf_pages:
                raise ValueError("PDF page limit exceeded")
            headers = _repeated_margin_headers(document)
            footers = _repeated_margin_footers(document)
            for page_idx, page in enumerate(document, start=1):
                native = [
                    (entry[4].strip(), [round(float(coord), 2) for coord in entry[:4]])
                    for entry in page.get_text("blocks", sort=True)
                    if len(entry) > 6 and entry[6] == 0 and entry[4].strip()
                ]
                native_chars = sum(len(text) for text, _ in native)
                should_ocr = native_chars < 30
                if not should_ocr:
                    should_ocr = _scan_dominates_page(page)

                if should_ocr:
                    from PIL import Image
                    pix = page.get_pixmap(matrix=fitz.Matrix(settings.ocr_dpi / 72, settings.ocr_dpi / 72), alpha=False)
                    picture = Image.frombytes(
                        "RGB", (pix.width, pix.height), pix.samples,
                    )
                    extracted, toc_mode = _ocr_page_blocks(
                        page, picture, page_idx, sections, toc_mode,
                    )
                    # Keep the page identity, never manufacture table/row/col IDs.
                    marker = f"{TABLE_REVIEW}:{page_idx}"
                    blocks.extend(replace(block, container_id=marker) for block in extracted)
                    if not extracted:
                        blocks.append(ExtractedBlock(page_idx, 0, "", extraction_method="ocr",
                                                     container_id=marker))
                    continue

                def furniture(text, box):
                    return (_native_page_footer(text, box, page, page_idx)
                            or (text, round(box[1] / 2)) in headers
                            or (box[1] >= page.rect.height * .92 and
                                (re.sub(r"\d+", "#", text), round(box[1] / 2)) in footers))

                native = list(_split_native_numbered_blocks(page, native))
                native = _join_native_numbered_continuations(page, native, furniture)
                body = [(text, box) for text, box in native if not furniture(text, box)]
                boxes = sorted((box for _, box in body), key=lambda box: box[1])
                drawings = [d["rect"] for d in page.get_drawings()
                            if not _margin_rule(d, page)]
                # Images retain the conservative page-wide policy. For native
                # text and drawings use vertical overlap of the actual block.
                # This also catches separated columns on the same row.
                def local_ambiguity(box):
                    if page.get_images():
                        return True
                    if drawings and any(rect.height <= 1 or rect.width <= 1 for rect in drawings):
                        # Keep uncertainty inside the full vertical envelope
                        # of rules, including nearby labels. Distant prose
                        # outside that envelope does not belong to this grid.
                        if (min(rect.y0 for rect in drawings) - 80 <= box[3]
                                and max(rect.y1 for rect in drawings) + 80 >= box[1]):
                            return True
                    if any(other != box and min(box[3], other[3]) >
                           max(box[1], other[1]) + 1 for other in boxes):
                        return True
                    return any(rect.y0 <= box[3] + 1 and rect.y1 >= box[1] - 1
                               for rect in drawings)

                words = page.get_text("words", sort=True)
                for pos, (content, bbox) in enumerate(native):
                    block_ambiguous = local_ambiguity(bbox)
                    stripped = content.strip()
                    block_type = "paragraph"
                    is_furniture = furniture(stripped, bbox)
                    if is_furniture:
                        block_type = "page_furniture"
                    # Check local line geometry. A different indented block
                    # elsewhere on a single-column page is not evidence of
                    # ambiguity in this source.
                    lines = {}
                    for word in words:
                        if (bbox[0] - .1 <= word[0] and bbox[1] - .1 <= word[1]
                                and bbox[2] + .1 >= word[2] and bbox[3] + .1 >= word[3]):
                            lines.setdefault((word[5], word[6]), []).append(word)
                    line_boxes = sorted(
                        ((min(w[0] for w in line), min(w[1] for w in line),
                          max(w[2] for w in line), max(w[3] for w in line))
                         for line in lines.values()), key=lambda box: box[1])
                    aligned = bool(line_boxes) and all(
                        abs(box[0] - line_boxes[0][0]) <= 4 for box in line_boxes)
                    separate_lines = all(current[1] >= previous[3] - 1
                                         for previous, current in zip(line_boxes, line_boxes[1:]))
                    interior_gap = any(current[0] - previous[2] > 12
                                       for line in lines.values()
                                       for previous, current in zip(line, line[1:]))
                    if not aligned and not block_ambiguous and separate_lines and not interior_gap:
                        ordered_lines = sorted(lines.values(), key=lambda line: min(w[1] for w in line))
                        aligned = _indented_native_flow(ordered_lines)
                    ambiguous = block_ambiguous or not aligned or not separate_lines or interior_gap
                    marker = f"{TABLE_REVIEW}:{page_idx}" if ambiguous and not is_furniture else None
                    level = None
                    if not is_furniture:
                        if "\n" not in stripped:
                            level = _ocr_heading_level(stripped)
                        elif pos + 1 < len(native):
                            following, next_box = native[pos + 1]
                            if (not furniture(following, next_box)
                                    and next_box[1] >= bbox[3] - 1
                                    and next_box[1] - bbox[3] <= 30):
                                level = _numbered_heading_before_child(stripped, following)
                    if level:
                        block_type = "heading"
                        # A proven multiline heading can be centered or
                        # indented. Its alignment is not table geometry.
                        # Preserve real grid/column/image uncertainty.
                        if not block_ambiguous and separate_lines and not interior_gap:
                            marker = None
                        sections[level] = stripped
                        for other in list(sections):
                            if other > level:
                                del sections[other]
                    section = " / ".join(
                        sections[i] for i in sorted(sections)
                    ) or None
                    blocks.append(ExtractedBlock(
                        page_idx, pos, content, block_type, section, bbox, "text", marker,
                    ))
        return blocks

    if extension == ".docx":
        return _extract_docx(data)

    raise UnsupportedFile("Supported formats: PDF, DOCX")


def extract_pages(data: bytes, extension: str) -> list[str]:
    """Keep the original page-text helper for callers that still use it."""
    blocks = extract_blocks(data, extension)
    pages: dict[int, list[str]] = {}
    for block in blocks:
        pages.setdefault(block.page, []).append(block.text)
    return ["\n\n".join(pages[p]) for p in sorted(pages)]
