"""Deterministic extraction of atomic clauses from document fragments.

Fragments are the smallest traceable unit produced by the document pipeline.
This module groups them into numbered clauses so that every requirement and
every ZnP match can point to a real page and fragment instead of a chunk.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Sequence

from app.core.models import Fragment

MAX_CLAUSE_CHARS = 4000
MIN_PREAMBLE_CHARS = 40
MAX_CLAUSE_NUMBER_CHARS = 32

# Fragments that only repeat page furniture and must never become clauses.
NOISE_PATTERNS = (
    r"^\s*(?:стр(?:аница)?\.?\s*)?\d{1,4}(?:\s*(?:из|/)\s*\d{1,4})?\s*$",
    r"^[\s\-_=—–.·•*]+$",
    r"^\s*(?:подпись|подписи|м\.?\s*п\.?|место\s+печати|"
    r"место\s+постановки\s+печати)\b.*$",
)
_NOISE_RE = tuple(re.compile(pattern, re.IGNORECASE) for pattern in NOISE_PATTERNS)

# Formal TU sections that describe the document itself rather than a requirement.
SERVICE_PATTERNS = (
    r"^\s*основани[ея]\b",
    r"^\s*срок\s+(?:действия|оказания)\b",
    r"^\s*приложени[ея]\b",
    r"^\s*примечани[ея]\b",
    r"^\s*(?:утверждаю|согласовано)\b",
    r"^\s*задание\s+на\s+проектирование\b",
    r"^\s*технические\s+условия\b",
    r"^\s*(?:содержание|оглавление)\s*$",
    r"^\s*(?:перечень|список)\s+(?:сокращени|обозначени)\b",
    r"^\s*перечень\s+нормативн\w*\s+документ\w*",
    r"^\s*термины\s+и\s+определения\b",
    r"^\s*условные\s+обозначения\b",
)
_SERVICE_RE = tuple(re.compile(pattern, re.IGNORECASE) for pattern in SERVICE_PATTERNS)

# Table-of-contents rows and headings that never contain engineering requirements.
_TOC_LINE_RE = re.compile(
    r"(?:\.{3,}|…{2,}|·{3,}|_{3,}|-{3,})\s*\d{1,4}\s*$"
)
_TOC_TITLE_RE = re.compile(r"^\s*(?:содержание|оглавление)\s*[.:]?\s*$", re.IGNORECASE)
_IGNORED_HEADING_PATTERNS = (
    r"^\s*перечень\s+(?:сокращени|обозначени|нормативн|условных)",
    r"^\s*(?:список|перечень)\s+(?:сокращени|обозначени)",
    r"^\s*термины\s+и\s+определения\b",
    r"^\s*условные\s+обозначения\b",
)
_IGNORED_HEADING_RE = tuple(
    re.compile(pattern, re.IGNORECASE) for pattern in _IGNORED_HEADING_PATTERNS
)
# Annex titles are not automatically administrative material. Technical
# specifications, parameter tables and restrictions frequently follow them.
_ANNEX_HEADING_RE = re.compile(
    r"^приложение\s+(?:№\s*)?(?:\d{1,3}|[А-ЯЁA-Z])(?=\s|[.:—–-]|$)",
    re.IGNORECASE,
)


def _technical_annex_heading(text: str) -> bool:
    label = _heading_label(text)
    if not _ANNEX_HEADING_RE.match(label):
        return False
    # Keep ordinary catalogs excluded; do not turn abbreviations into specs.
    remainder = _ANNEX_HEADING_RE.sub("", label, count=1).lstrip(" .:—–-")
    return not (re.match(
        r"^(?:перечень|список)\s+(?:сокращени|обозначени|нормативн)|"
        r"^(?:термины\s+и\s+определения|условные\s+обозначения)\b",
        remainder, re.IGNORECASE,
    ))


def _skip_heading(text: str, *, conservative: bool) -> bool:
    if conservative and _technical_annex_heading(text):
        return False
    return _is_ignored_heading(text)

_PREAMBLE_RE = re.compile(
    r"\b(?:настоящ\w*|требовани\w*|распространя\w*|определя\w*|"
    r"устанавлива\w*|предъявля\w*|должн\w*|необходим\w*)\b",
    re.IGNORECASE,
)
_LEADING_DIRECTIVE_RE = re.compile(
    r"^(?:предусмотр\w*|обеспеч\w*|выполн\w*|установить|не\s+допуска\w*)\b",
    re.IGNORECASE,
)
_TITLE_PREAMBLE_RE = re.compile(
    r"(?im)^\s*(?:утверждаю|согласовано|задание\s+на\s+проектирование|"
    r"технические\s+условия|номер\s+ту|дата\s+выдачи)\b"
)

_NUMBER_START_RE = re.compile(
    r"^\s*(?:п\.?\s*|пункт\s*)?(\d{1,2}(?:\.\d{1,2}){0,5})[.)]?\s+",
    re.IGNORECASE,
)
_NUMBER_PREFIX_RE = re.compile(
    r"^\s*(?:п\.?\s*|пункт\s*)?\d{1,2}(?:\.\d{1,2}){0,5}[.)]?\s*",
    re.IGNORECASE,
)
_SECTION_HEADING_RE = re.compile(
    r"^\s*((?:раздел|section)\s+(?:\d{1,3}|[ivxlcdm]+))(?=\s|$|[.:])",
    re.IGNORECASE,
)
_HEADING_NUMBER_RE = re.compile(r"^\s*(\d{1,3}(?:\.\d{1,3}){0,5})[.)]?\s*(.*)$")
_HEADING_LABEL_PREFIX_RE = re.compile(
    r"^\s*\d{1,3}(?:\.\d{1,3}){0,5}[.)]?\s+"
)


@dataclass(frozen=True)
class Clause:
    """A numbered atomic clause assembled from one or more fragments."""

    clause_number: str
    text: str
    page: int
    fragment_id: str | None
    fragment_ids: list[str]
    section_path: str | None
    fragment_text: str
    warnings: tuple[str, ...] = ()


@dataclass
class _Draft:
    clause_number: str
    sections: list[tuple[Fragment, str]]
    section_path: str | None
    warnings: tuple[str, ...] = ()

    @property
    def text(self) -> str:
        return "\n".join(text for _, text in self.sections)


def is_noise(text: str) -> bool:
    """Return True for page numbers, separators and signature placeholders."""
    stripped = text.strip()
    if len(stripped) < 3:
        return True
    return any(pattern.match(stripped) for pattern in _NOISE_RE)


def is_service_clause(text: str) -> bool:
    """Recognise formal TU sections that are not engineering requirements."""
    first_line = text.strip().splitlines()[0] if text.strip() else ""
    return any(pattern.match(first_line) for pattern in _SERVICE_RE)


def is_table_header(text: str) -> bool:
    """Only a complete row of column labels, never a global keyword filter."""
    cells = [" ".join(cell.split()).strip() for cell in text.split("|")]
    if len(cells) < 2 or any(not cell for cell in cells):
        return False
    label = re.compile(
        r"№(?:\s*п/?п)?|номер|п/?п|параметры?|показател[ьи]|значени[ея]|"
        r"наименование(?:\s+параметра)?|единиц[аы]\s+измерения|ед\.\s*изм\.?|"
        r"функци[яи](?:\s+РЗА\s*/\s*ПА)?|нормативн(?:ый|ые)\s+документ(?:ы)?", re.I,
    )
    if all(label.fullmatch(cell) for cell in cells):
        return True
    # Nominal columns only: do not infer a table header from a unit, an
    # arbitrary noun or a row containing an engineering value.
    nominal = re.compile(
        r"объект|место установки|услови[ея]|режим|точка КЗ\s*/\s*режим|"
        r"место расч[её]та\s*/\s*режим|(?:минимальная\s+)?степень защиты",
        re.I,
    )
    if all(nominal.fullmatch(cell) for cell in cells):
        return True
    if not nominal.fullmatch(cells[0]):
        return False
    from app.requirements.tools import _verification_table_unit
    for cell in cells[1:]:
        parts = cell.rsplit(",", 1)
        if (len(parts) != 2 or not _verification_table_unit(parts[1].strip())
                or not re.fullmatch(r"[а-яёa-z0-9() /_-]{2,100}", parts[0].strip(), re.I)
                or re.search(r"\b(?:долж\w*|необходим\w*|если|при|кроме|только|предусмотр\w*)\b", cell, re.I)):
            return False
        # Digits are allowed in conventional parameter symbols I(3),
        # not in numeric engineering statements.
        if re.search(r"\d", re.sub(r"\([0-9]+\)", "", parts[0])):
            return False
    return True


def verified_toc_metadata_ids(fragments: Sequence[Fragment]) -> set[str]:
    """Recover tabbed index rows from older DOCX extraction without rewriting it.

    Require an explicit contents heading, a tab-separated page number and
    the exact heading later in the body. Never treat a free-standing
    numeric statement or a normal numbered clause as a contents entry.
    """
    ordered = sorted(fragments, key=lambda f: (f.page, f.position))
    start = next((i for i, f in enumerate(ordered)
                  if f.text.strip().casefold() in ("содержание", "оглавление")), None)
    if start is None:
        return set()
    body = next((i for i in range(start + 1, len(ordered))
                 if ordered[i].block_type == "heading"
                 and "\t" not in ordered[i].text
                 and any(f.block_type == "toc" and f.text.strip().startswith(ordered[i].text.strip())
                         for f in ordered[start+1:i])), None)
    if body is None:
        return set()
    titles = {" ".join(f.text.split()).casefold() for f in ordered[body:]
              if f.block_type == "heading"}
    result = set()
    for fragment in ordered[start+1:body]:
        match = re.fullmatch(r"([^\n\t]+)\t+\s*\d{1,4}\s*", fragment.text.strip())
        if match and " ".join(match.group(1).split()).casefold() in titles:
            result.add(fragment.id)
    return result


def verified_cover_caption_ids(fragments: Sequence[Fragment]) -> set[str]:
    """Recognize only bounded nominal cover captions, never a whole preamble.

    A voltage label is administrative only if an explicit delivery-voltage
    parameter in a body table independently repeats the same value.
    Unknown layouts, differing values and additional conditions stay reviewable.
    """
    ordered = sorted(fragments, key=lambda f: (f.page, f.position))
    titles = {"технические условия", "задание на проектирование"}
    title_indices = [i for i, f in enumerate(ordered)
                     if f.text.strip().casefold() in titles]
    if len(title_indices) != 1:
        return set()
    start = title_indices[0]
    toc = next((i for i in range(start + 1, len(ordered))
                if ordered[i].block_type == "toc"
                and ordered[i].text.strip().casefold() in {"содержание", "оглавление"}), None)
    if toc is None or start + 4 >= toc:
        return set()
    body = next((i for i in range(toc + 1, len(ordered))
                 if ordered[i].block_type == "heading"
                 and _HEADING_NUMBER_RE.match(ordered[i].text.strip())), None)
    if body is None:
        return set()
    subtitle, name, caption, code = ordered[start + 1:start + 5]
    # No OCR or unverified table rows may be exempted by a title-like string.
    if any(f.block_type != "paragraph" or f.bbox or f.extraction_method == "ocr"
           or f.section_path for f in (subtitle, name, caption, code)):
        return set()
    if not re.fullmatch(r"«[^»\n]+»", name.text.strip()):
        return set()
    if not re.fullmatch(r"(?:шифр|код)\s+объекта\s*:\s*[\w./-]+", code.text.strip(), re.I):
        return set()
    if not re.fullmatch(
        r"на\s+(?:технологическое\s+присоединение|строительство|реконструкцию|модернизацию)\s+"
        r"(?:генерирующей\s+установки|объекта(?:\s+капитального\s+строительства)?|электростанции)",
        subtitle.text.strip(), re.I,
    ):
        return set()
    result = {subtitle.id}
    voltage = re.fullmatch(
        r"технологическое\s+присоединение\s+к\s+электрическим\s+сетям\s+"
        r"(\d+(?:[.,]\d+)?)\s*кВ", caption.text.strip(), re.I,
    )
    if voltage is None:
        return result

    # Only explicit column values with a delivery-voltage label qualify.
    # Do not equate any occurrence of 110 kV with the connection voltage.
    from decimal import Decimal
    values = set()
    for row in ordered[body:]:
        if (row.block_type != "table_row" or row.extraction_method == "ocr"
                or not (row.container_id or "").startswith("docx-table-")):
            continue
        cells = [c.strip() for c in row.text.split("|")]
        if len(cells) == 4 and cells[0].isdigit():
            cells = cells[1:]
        if len(cells) != 3:
            continue
        label, unit, value = cells
        if not re.fullmatch(
            r"(?:номинальное\s+напряжение|класс\s+напряжения(?:\s+схемы)?)\s+выдачи\s+мощности",
            label, re.I,
        ):
            continue
        if unit.casefold() != "кв" or not re.fullmatch(r"\d+(?:[.,]\d+)?", value):
            return result
        values.add(Decimal(value.replace(",", ".")))
    if values == {Decimal(voltage[1].replace(",", "."))}:
        result.add(caption.id)
    return result


def blank_signature_table_ids(fragments: Sequence[Fragment]) -> set[str]:
    """Only proven Word tables of job labels and empty signature/date slots."""
    tables: dict[str, list[Fragment]] = {}
    for fragment in sorted(fragments, key=lambda f: (f.page, f.position)):
        if fragment.block_type == "table_row" and (fragment.container_id or "").startswith("docx-table-"):
            tables.setdefault(fragment.container_id, []).append(fragment)
    result = set()
    for rows in tables.values():
        cells = [[c.strip() for c in row.text.split("|")] for row in rows]
        if len(cells) < 2 or [c.casefold() for c in cells[0]] != ["должность", "подпись", "дата"]:
            continue
        if all(len(row) == 3 and re.fullmatch(r"[А-ЯЁа-яёA-Za-z-]+(?:\s+[А-ЯЁа-яёA-Za-z-]+){0,5}", row[0])
               and not re.search(r"\b(?:долж\w*|если|при|кроме|только|не|необходим\w*)\b", row[0], re.I)
               and all(re.fullmatch(r"[_\s—–-]*", value) for value in row[1:])
               for row in cells[1:]):
            result.update(row.id for row in rows)
    return result


def is_table_description(text: str) -> bool:
    """Pure navigation prose has no condition/obligation of its own."""
    text = _HEADING_LABEL_PREFIX_RE.sub("", text.strip())
    if re.search(r"\b(?:долж\w*|необходим\w*|предусмотр\w*|соответств\w*|"
                 r"если|кроме|только|либо|или|не|при)\b", text, re.I):
        return False
    return bool(re.fullmatch(
        r"[^.!?;:\n]{3,240}\b(?:приведены|представлены|указаны)\s+"
        r"в\s+таблице\s+\d+(?:\.\d+)*\.?", text, re.I,
    ))


def is_table_metadata(text: str) -> bool:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return bool(lines) and all(is_table_header(line) or is_table_description(line)
                               or is_table_caption(line) for line in lines)


def is_table_caption(text: str) -> bool:
    """A nominal caption, not a sentence imposing a table-related condition."""
    if not re.fullmatch(r'Таблица\s+\d+(?:\.\d+)*\s*[—–-]\s+[^\n]{3,350}', text.strip(), re.I):
        return False
    return not re.search(r'\b(?:долж\w*|необходим\w*|предусмотр\w*|соответств\w*|'
                         r'если|кроме|при)\b', text, re.I)


def _unnumbered_pdf_technical(fragment: Fragment, text: str) -> bool:
    """Recover declarative technical prose, never a project title/reference."""
    if not fragment.bbox or fragment.block_type != "paragraph":
        return False
    parameter = re.match(
        r"^(?:(?:согласованн\w*|номинальн\w*|установленн\w*)\s+"
        r"(?:величин\w*\s+)?)?(?:мощност\w*|напряжени\w*|частот\w*|ток\w*)\b",
        text, re.I,
    )
    action = re.match(r"^(?:предусмотр\w*|обеспеч\w*|выполн\w*|установить|"
                      r"не\s+предусматр\w*)\b", text, re.I)
    technical = re.search(r"мощност|напряжен|электростанци|трансформатор|"
                          r"кабел|защит|заземлен|частот", text, re.I)
    return bool(parameter or (action and technical))


def is_toc_line(text: str) -> bool:
    """Return True for a table-of-contents row with dot leaders and a page number."""
    return bool(_TOC_LINE_RE.search(text.strip()))


def normalize_clause_text(text: str) -> str:
    """Build a deduplication key independent of numbering and whitespace."""
    normalized = text.replace("ё", "е").replace("Ё", "Е").casefold()
    normalized = _NUMBER_PREFIX_RE.sub("", normalized, count=1)
    return re.sub(r"\s+", " ", normalized).strip()


def _container_boundary(previous: Fragment, current: Fragment) -> bool:
    """A numbered group may not silently span distinct tables or table/prose."""
    previous_table = previous.block_type == "table_row"
    current_table = current.block_type == "table_row"
    if not (previous_table or current_table):
        return False
    if previous_table != current_table:
        # An unnumbered note immediately after a table can restrict its
        # preceding rows. Preserve the full text and let atomization warn,
        # rather than silently losing the condition across the boundary.
        return _start_clause_number(current.text.strip()) is not None
    # NULL means legacy extraction: grouping consecutive tables is not proven.
    return not (previous.container_id and current.container_id
                and previous.container_id == current.container_id)


# Require a complete preceding sentence and a new explicit prescription;
# a bare list item, exception, or continuation is not an independent clause.
_STRUCTURAL_DIRECTIVE = re.compile(
    r"^(?:предусмотреть|обеспечить|выполнить|установить|применить|"
    r"разработать|согласовать|представить|организовать|не допускать)\s+", re.I,
)
_SCOPE_CONNECTOR = re.compile(
    r"\b(?:если|либо|или|кроме|исключая|при условии|в случае|только)\b", re.I,
)


def prescription_heading(fragment: Fragment) -> bool:
    """A PDF heading can actually be the opening line of a numbered clause."""
    if fragment.block_type != "heading" or not fragment.bbox:
        return False
    text = fragment.text.strip()
    number = _start_clause_number(text)
    if not number or not number[0].isdigit():
        return False
    body = _NUMBER_PREFIX_RE.sub("", text, count=1)
    if _STRUCTURAL_DIRECTIVE.match(body) or re.search(
            r"\b(?:долж\w*|необходимо|требуется|предусмотреть|обеспечить|выполнить|установить)\b",
            body, re.I):
        return True
    # OCR may turn a prescription into an unreadable pseudo-heading.
    # Preserve the numbered line rather than discarding it; OCR warnings
    # remain hard blockers. Nominal headings in reliable text are unchanged.
    return fragment.extraction_method == "ocr" and len(body.split()) >= 8


def _independent_pdf_boundary(previous, current, previous_text, text):
    return bool(previous.bbox and current.bbox
                and previous.block_type == current.block_type == "paragraph"
                and previous_text.rstrip().endswith((".", "!", "?"))
                and _STRUCTURAL_DIRECTIVE.match(text)
                and not _SCOPE_CONNECTOR.search(previous_text)
                and not _SCOPE_CONNECTOR.search(text)
                and not previous_text.rstrip().endswith(("т.д.", "т.п.", "г.", "им.")))


def _structural_parts(draft):
    """Split only between traceable blocks; do not sever lists or conditions."""
    groups = []
    sections = []
    for fragment, text in draft.sections:
        if sections and _independent_pdf_boundary(
                sections[-1][0], fragment, sections[-1][1], text):
            groups.append(sections)
            sections = []
        sections.append((fragment, text))
    if sections:
        groups.append(sections)
    return groups


def extract_clauses(fragments: Sequence[Fragment], *, conservative: bool = False,
                    merge_numbered_children: bool = True) -> list[Clause]:
    """Group ordered fragments into atomic, deduplicated clauses.

    Numbered lines start clauses. Headings never become clauses by themselves:
    a heading supplies its number and section path to the first unnumbered body
    below it. Headings also close the previous clause, so a heading between two
    points cannot glue the next text to the previous one. Table-of-contents and
    service headings are skipped together with their unnumbered content.
    Conservative mode retains whole numbered groups and short preambles.
    """
    ordered = sorted(
        (fragment for fragment in fragments if (fragment.text or "").strip()),
        key=lambda fragment: (fragment.page, fragment.position),
    )

    signature_ids = blank_signature_table_ids(ordered)
    verified_toc_ids = verified_toc_metadata_ids(ordered)
    drafts: list[_Draft] = []
    preamble: _Draft | None = None
    current: _Draft | None = None
    pending_heading: Fragment | None = None
    toc_mode = False
    skip_section = False
    title_section = False
    pdf_approval = False

    for index, fragment in enumerate(ordered):
        text = fragment.text.strip()
        if fragment.id in signature_ids or fragment.id in verified_toc_ids:
            current = None
            pending_heading = None
            continue
        if is_noise(text):
            continue
        block_type = ("paragraph" if prescription_heading(fragment) else fragment.block_type or "paragraph")
        if ((block_type == "table_row" and is_table_header(text))
                or (block_type == "paragraph" and (is_table_description(text) or is_table_caption(text)))):
            current = None
            pending_heading = None
            continue
        if block_type == "page_furniture":
            continue
        if block_type == "toc":
            current = None
            pending_heading = None
            toc_mode = True
            continue

        if _TOC_TITLE_RE.match(text):
            current = None
            pending_heading = None
            toc_mode = True
            skip_section = False
            continue

        if fragment.bbox and re.fullmatch(r"заказчик\s+подрядчик", text, re.I):
            current = None
            pending_heading = None
            pdf_approval = True
            skip_section = True
            continue

        if is_toc_line(text):
            current = None
            pending_heading = None
            continue

        if toc_mode:
            if (
                _looks_like_toc_entry(text, block_type)
                and not _next_is_body(ordered, index)
            ):
                current = None
                if _skip_heading(text, conservative=conservative):
                    pending_heading = None
                    skip_section = True
                elif block_type == "heading" or _start_clause_number(text):
                    pending_heading = fragment
                continue
            toc_mode = False
            if _is_unlabelled_body_heading(fragment, ordered, index):
                current = None
                pending_heading = fragment
                continue

        if (conservative and current is not None
                and re.match(r"^примечани", _heading_label(text), re.IGNORECASE)):
            current.sections.append((fragment, text))
            continue

        crossed_container = False
        if current is not None and block_type != "heading":
            previous_fragment = current.sections[-1][0]
            crossed_container = _container_boundary(previous_fragment, fragment)
            if block_type == "table_row":
                # A prose note can remain with the preceding table, but must
                # not hide its identity when a new table starts after it.
                previous_table = next((
                    source for source, _ in reversed(current.sections)
                    if source.block_type == "table_row"
                ), None)
                if previous_table is not None:
                    crossed_container = (
                        crossed_container or _container_boundary(previous_table, fragment)
                    )
            # A numbered child in another independently identified section is
            # not part of the previous clause, even if 1/1.1 looks hierarchical.
            if (current.section_path and fragment.section_path
                    and fragment.section_path != current.section_path
                    and not fragment.section_path.startswith(current.section_path + " / ")):
                crossed_container = True
            if crossed_container:
                current = None

        if block_type == "heading":
            current = None
            title_section = text.casefold().strip(" .:") in ("технические условия", "задание на проектирование")
            pdf_approval = False
            if _skip_heading(text, conservative=conservative):
                pending_heading = None
                skip_section = True
            else:
                pending_heading = fragment
                skip_section = False
            continue

        if _skip_heading(text, conservative=conservative) and _looks_like_heading(text):
            title_section = text.casefold().strip(" .:") in ("технические условия", "задание на проектирование")
            current = None
            pending_heading = None
            skip_section = True
            pdf_approval = bool(fragment.bbox and re.match(r"^(утверждаю|согласовано)\b", text, re.I))
            continue

        clause_number = _start_clause_number(text)
        if fragment.bbox and not clause_number:
            compact_number = re.match(r"^(\d{1,3}(?:\.\d{1,3}){0,5})\.(?=[А-ЯЁ][а-яё])", text)
            if compact_number:
                clause_number = compact_number.group(1)
        if (not clause_number and skip_section
                and (_unnumbered_pdf_technical(fragment, text)
                     or (block_type == "paragraph" and _LEADING_DIRECTIVE_RE.match(text))
                     or (conservative and title_section and block_type == "paragraph"
                         and re.search(r"\b(?:предусмотрен[аоы]?|предусматривается|"
                                       r"обеспечен[аоы]?|установлен[аоы]?|выполнен[аоы]?)\b",
                                       text, re.I)))):
            # Do not exit the skipped service block for subsequent fragments,
            # and do not glue this statement to either adjacent requirement.
            drafts.append(_Draft(
                clause_number=f"Без номера {fragment.position}",
                sections=[(fragment, text)], section_path=fragment.section_path,
                warnings=("unnumbered_technical_scope_requires_review",),
            ))
            current = None
            pending_heading = None
            continue
        if skip_section:
            if (conservative and block_type == "paragraph" and not clause_number
                    and not re.match(r"^\s*\d+[.)]\s", text)
                    and _ANNEX_HEADING_RE.match(_heading_label(fragment.section_path or ""))
                    and _PREAMBLE_RE.search(text)):
                # A catalog may introduce rules about applicability/versioning.
                # Retain that prose verbatim without treating every numbered
                # bibliographic entry as a technical requirement.
                drafts.append(_Draft(
                    clause_number=f"Без номера {fragment.position}",
                    sections=[(fragment, text)], section_path=fragment.section_path,
                ))
                current = None
                pending_heading = None
                continue
            # A real subsection ends a service/TOC block; table rows and
            # single-level appendix entries stay excluded.
            if clause_number and ("." in clause_number or pdf_approval) and block_type != "table_row":
                skip_section = False
                title_section = False
                pdf_approval = False
            else:
                current = None
                pending_heading = None
                continue

        if (clause_number is None and block_type == "table_row"
                and (fragment.container_id or "").startswith("docx-table-")
                and len([cell for cell in text.split("|") if cell.strip()]) >= 2):
            # DOCX supplies an actual row boundary. Keep each complete row,
            # including unnumbered parameter/value tables before any clause.
            current = _Draft(
                clause_number=f"Строка {fragment.position}",
                sections=[(fragment, text)],
                section_path=fragment.section_path,
            )
            drafts.append(current)
            pending_heading = None
            continue

        if (conservative and merge_numbered_children and clause_number is not None
                and current is not None and clause_number.startswith(current.clause_number + ".")):
            current.sections.append((fragment, text))
        elif clause_number is not None:
            current = _Draft(
                clause_number=clause_number,
                sections=[(fragment, text)],
                section_path=fragment.section_path or (
                    pending_heading.section_path if conservative and pending_heading else None
                ),
            )
            drafts.append(current)
            pending_heading = None
        elif pending_heading is not None:
            current = _Draft(
                clause_number=_heading_clause_number(pending_heading.text),
                sections=[(fragment, text)],
                section_path=(
                    pending_heading.section_path
                    or " ".join(pending_heading.text.split())
                ),
            )
            drafts.append(current)
            pending_heading = None
        elif current is not None:
            current.sections.append((fragment, text))
        elif (block_type == "paragraph" and index > 0
                and (is_table_caption(ordered[index - 1].text)
                     or is_table_description(ordered[index - 1].text))):
            current = _Draft(
                clause_number=f"Без номера {fragment.position}",
                sections=[(fragment, text)],
                section_path=fragment.section_path,
                warnings=("context_scope_requires_review",),
            )
            drafts.append(current)
        elif conservative and crossed_container:
            # An unnumbered row/comment is still a document statement;
            # after a verified table boundary it must not vanish or inherit
            # the previous table's applicability.
            current = _Draft(
                clause_number=f"Без номера {fragment.position}",
                sections=[(fragment, text)],
                section_path=fragment.section_path,
            )
            drafts.append(current)
        elif not drafts:
            if preamble is None:
                preamble = _Draft(
                    clause_number="Преамбула",
                    sections=[(fragment, text)],
                    section_path=fragment.section_path,
                )
            else:
                preamble.sections.append((fragment, text))

    if not drafts and preamble and preamble.sections[0][0].page != preamble.sections[-1][0].page:
        # Separately addressed and signed pages contain independent letters.
        # Without clause boundaries, leave their fragments available for review.
        addressed = {f.page for f, text in preamble.sections
                     if re.search(r"\bдиректору\b", text, re.I)}
        signed = {f.page for f, text in preamble.sections
                  if re.search(r"\bглавный\s+инженер\b", text, re.I)}
        if len(addressed & signed) >= 2:
            return []
    if preamble is not None:
        if conservative or _keep_preamble(preamble):
            drafts.insert(0, preamble)
        elif not conservative:
            # A title or a short lead-in must not suppress a standalone
            # obligation before the first numbered clause.
            directives = [
                _Draft(
                    clause_number=f"Без номера {fragment.position}",
                    sections=[(fragment, text)], section_path=fragment.section_path,
                )
                for fragment, text in preamble.sections
                if _LEADING_DIRECTIVE_RE.match(text)
            ]
            drafts[0:0] = directives

    clauses: list[Clause] = []
    for draft in drafts:
        clauses.extend(_draft_to_clauses(draft, conservative=conservative))

    deduplicated: list[Clause] = []
    seen: set[tuple] = set()
    for clause in clauses:
        key = (clause.section_path, clause.clause_number, normalize_clause_text(clause.text))
        if not key[2] or (not conservative and key in seen):
            continue
        seen.add(key)
        deduplicated.append(clause)

    numbered: list[Clause] = []
    number_counts: dict[str, int] = {}
    for clause in deduplicated:
        count = number_counts.get(clause.clause_number, 0) + 1
        number_counts[clause.clause_number] = count
        if count > 1:
            clause = replace(
                clause,
                clause_number=_with_suffix(clause.clause_number, f"#{count}"),
            )
        numbered.append(clause)
    return numbered


def _start_clause_number(text: str) -> str | None:
    section = _SECTION_HEADING_RE.match(text)
    if section:
        return section.group(1).strip()[:MAX_CLAUSE_NUMBER_CHARS]

    number = _NUMBER_START_RE.match(text)
    if number:
        return number.group(1)[:MAX_CLAUSE_NUMBER_CHARS]
    return None


def _heading_clause_number(text: str) -> str:
    """Use the heading's own number, or its label when it has no number."""
    cleaned = " ".join(text.split())
    section = _SECTION_HEADING_RE.match(cleaned)
    if section:
        return section.group(1).strip()[:MAX_CLAUSE_NUMBER_CHARS]
    number = _HEADING_NUMBER_RE.match(cleaned)
    if number:
        return number.group(1)[:MAX_CLAUSE_NUMBER_CHARS]
    return (cleaned or "Заголовок")[:MAX_CLAUSE_NUMBER_CHARS]


def _heading_label(text: str) -> str:
    """Strip a leading section number so service headings are recognised."""
    cleaned = " ".join(text.split())
    section = _SECTION_HEADING_RE.match(cleaned)
    if section:
        remainder = cleaned[section.end():].lstrip(" .:—-")
        return remainder or cleaned
    number = _HEADING_LABEL_PREFIX_RE.match(cleaned)
    if number:
        return cleaned[number.end():] or cleaned
    return cleaned


def _is_ignored_heading(text: str) -> bool:
    label = _heading_label(text)
    return any(pattern.match(label) for pattern in _IGNORED_HEADING_RE) or (
        is_service_clause(label)
    )


def _looks_like_heading(text: str) -> bool:
    stripped = " ".join(text.split())
    return len(stripped) <= 160 and not stripped.endswith((".", "!", "?", ";"))


def _looks_like_toc_entry(text: str, block_type: str) -> bool:
    if block_type == "heading":
        return True
    stripped = text.strip()
    if is_toc_line(stripped):
        return True
    if stripped.endswith((".", "!", "?", ";")):
        return False
    if _start_clause_number(stripped) is not None:
        return True
    return bool(re.match(r"^\s*(?:приложение|перечень|термины|условные)\b",
                         stripped, re.IGNORECASE))


def _next_is_body(fragments: Sequence[Fragment], index: int) -> bool:
    """Look one step ahead: TOC entries are followed by entries, not by prose."""
    for fragment in fragments[index + 1:]:
        text = (fragment.text or "").strip()
        if not text or is_noise(text) or is_toc_line(text) or _TOC_TITLE_RE.match(text):
            continue
        if _looks_like_toc_entry(text, fragment.block_type or "paragraph"):
            return False
        return len(text) >= 100 or text.endswith((".", "!", "?", ";"))
    return False


def _is_unlabelled_body_heading(
    fragment: Fragment, fragments: Sequence[Fragment], index: int,
) -> bool:
    """A numbered TOC-like line followed by prose is a real subsection heading."""
    if fragment.block_type == "heading":
        return False
    text = (fragment.text or "").strip()
    return (
        not text.endswith((".", "!", "?", ";"))
        and _start_clause_number(text) is not None
        and _next_is_body(fragments, index)
    )


def _keep_preamble(draft: _Draft) -> bool:
    """Keep only a substantive preamble, not a title page or document metadata."""
    text = draft.text
    if len(text) < MIN_PREAMBLE_CHARS:
        return False
    if _TITLE_PREAMBLE_RE.search(text):
        return False
    return bool(_PREAMBLE_RE.search(text)) or is_service_clause(text)


def _draft_to_clauses(draft: _Draft, *, conservative: bool = False) -> list[Clause]:
    groups = _structural_parts(draft)
    if len(groups) > 1:
        clauses = []
        for index, sections in enumerate(groups, 1):
            # The first block keeps its original number. Later independent
            # prescriptions get stable suffixes and an explicit scope warning.
            number = (draft.clause_number if index == 1 else
                      _with_suffix(draft.clause_number, f" (ч. {index})"))
            warnings = draft.warnings
            if index > 1:
                warnings = tuple(dict.fromkeys((*warnings, "context_scope_requires_review")))
            first, first_text = sections[0]
            clauses.append(Clause(number, "\n".join(t for _, t in sections),
                                  first.page, first.id, _fragment_ids(sections),
                                  first.section_path or draft.section_path, first_text, warnings))
        return clauses
    text = draft.text
    if conservative or len(text) <= MAX_CLAUSE_CHARS:
        first_fragment, first_text = draft.sections[0]
        return [
            Clause(
                clause_number=draft.clause_number,
                text=text,
                page=first_fragment.page,
                fragment_id=first_fragment.id,
                fragment_ids=_fragment_ids(draft.sections),
                section_path=draft.section_path,
                fragment_text=first_text,
                warnings=draft.warnings,
            )
        ]

    parts = _split_long_text(text)
    spans: list[tuple[int, int, Fragment]] = []
    offset = 0
    for fragment, fragment_text in draft.sections:
        spans.append((offset, offset + len(fragment_text), fragment))
        offset += len(fragment_text) + 1  # joined with "\n"

    clauses: list[Clause] = []
    search_from = 0
    for index, part in enumerate(parts, start=1):
        part_start = text.find(part, search_from)
        if part_start < 0:  # pragma: no cover - defensive fallback
            part_start = search_from
        part_end = part_start + len(part)
        search_from = part_end

        overlapping = [
            fragment
            for start, end, fragment in spans
            if start < part_end and end > part_start
        ]
        first_fragment = overlapping[0] if overlapping else draft.sections[0][0]
        first_text = overlapping[0].text.strip() if overlapping else draft.sections[0][1]
        suffix = f" (ч. {index}/{len(parts)})"
        clauses.append(
            Clause(
                clause_number=_with_suffix(draft.clause_number, suffix),
                text=part,
                page=first_fragment.page,
                fragment_id=first_fragment.id,
                fragment_ids=_unique_ids(overlapping) or _fragment_ids(draft.sections),
                section_path=draft.section_path,
                fragment_text=first_text,
                warnings=draft.warnings,
            )
        )
    return clauses


def _split_long_text(text: str) -> list[str]:
    """Split by paragraph boundaries first, then by sentence/word if needed.

    Every returned part is an exact substring of ``text`` so that the caller
    can map it back to the originating fragments.
    """
    parts: list[str] = []
    current = ""

    for paragraph in text.split("\n"):
        if not paragraph.strip():
            continue
        if len(paragraph) > MAX_CLAUSE_CHARS:
            if current:
                parts.append(current)
                current = ""
            parts.extend(_hard_split(paragraph))
            continue

        candidate = f"{current}\n{paragraph}" if current else paragraph
        if len(candidate) <= MAX_CLAUSE_CHARS:
            current = candidate
        else:
            if current:
                parts.append(current)
            current = paragraph

    if current:
        parts.append(current)
    return parts or [text[:MAX_CLAUSE_CHARS]]


def _hard_split(paragraph: str) -> list[str]:
    parts: list[str] = []
    remaining = paragraph
    while len(remaining) > MAX_CLAUSE_CHARS:
        cut = remaining.rfind(". ", 0, MAX_CLAUSE_CHARS)
        if cut < MAX_CLAUSE_CHARS // 2:
            cut = remaining.rfind(" ", 0, MAX_CLAUSE_CHARS)
        if cut < MAX_CLAUSE_CHARS // 2:
            cut = MAX_CLAUSE_CHARS
        piece = remaining[:cut]
        if piece.strip():
            parts.append(piece)
        remaining = remaining[cut:].lstrip()
    if remaining.strip():
        parts.append(remaining)
    return parts


def _fragment_ids(sections: list[tuple[Fragment, str]]) -> list[str]:
    return _unique_ids([fragment for fragment, _ in sections])


def _unique_ids(fragments: Sequence[Fragment]) -> list[str]:
    result: list[str] = []
    for fragment in fragments:
        if fragment.id is not None and fragment.id not in result:
            result.append(fragment.id)
    return result


def _with_suffix(clause_number: str, suffix: str) -> str:
    limit = max(1, MAX_CLAUSE_NUMBER_CHARS - len(suffix))
    return f"{clause_number[:limit].rstrip()}{suffix}"
