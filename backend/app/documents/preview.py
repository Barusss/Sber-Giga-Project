"""Read-only local rendering of original pages, never an AI operation."""
import base64
from functools import lru_cache
import math
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import fitz
from fastapi import HTTPException
from pydantic import BaseModel, Field

from app.core.config import settings


class PreviewRequest(BaseModel):
    fragment_id: str | None = Field(default=None, max_length=36)
    quote: str = Field(default="", max_length=32000)
    page: int | None = Field(default=None, ge=1)


@lru_cache(maxsize=2)
def _converted_docx(path: str, mtime_ns: int, size: int) -> bytes:
    # Private temporary profile prevents concurrent conversions from attaching
    # to an existing LibreOffice session. Only a bounded in-memory cache remains.
    with TemporaryDirectory(prefix="document-preview-") as directory:
        folder = Path(directory)
        try:
            subprocess.run(
                ["libreoffice", "-env:UserInstallation=" + (folder / "profile").as_uri(),
                 "--headless", "--norestore", "--convert-to", "pdf",
                 "--outdir", directory, path],
                capture_output=True, check=True, timeout=90,
            )
            output = folder / (Path(path).stem + ".pdf")
            if output.stat().st_size > 100 * 1024 * 1024:
                raise ValueError("Preview too large")
            return output.read_bytes()
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise HTTPException(503, "DOCX preview unavailable; download the original") from exc


def _valid_rect(values, page):
    if not values or len(values) != 4 or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in values):
        return None
    box = fitz.Rect(values)
    if box.is_empty or not page.rect.contains(box):
        return None
    return box


def _literal_hits(page, quote, region=None):
    """Match complete words, preserving case, punctuation, and numeric signs."""
    terms = quote.split()
    if not terms or page.rotation != 0:
        return []
    words = page.get_text("words", sort=True, clip=region)
    tokens = [word[4] for word in words]
    hits = []
    for i, token in enumerate(tokens):
        if token == terms[0] and tokens[i:i + len(terms)] == terms:
            selected = words[i:i + len(terms)]
            # Keep each line separately, avoiding a rectangle over unrelated columns.
            lines = {}
            for word in selected:
                key = tuple(word[5:7])
                box = fitz.Rect(word[:4])
                if key in lines:
                    lines[key] |= box
                else:
                    lines[key] = box
            hits.append(list(lines.values()))
    return hits


def render_preview(path: Path, fragment, query: PreviewRequest) -> dict:
    converted = path.suffix.lower() == ".docx"
    try:
        if converted:
            stat = path.stat()
            document = fitz.open(stream=_converted_docx(str(path), stat.st_mtime_ns, stat.st_size), filetype="pdf")
        else:
            document = fitz.open(str(path))
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(422, "Unable to open original document") from exc

    with document:
        if not document.page_count or document.page_count > settings.max_pdf_pages or document.needs_pass:
            raise HTTPException(422, "Document preview unavailable")
        anchor = None
        rectangles = []
        kind = "none"
        if not converted and fragment is not None and 1 <= fragment.page <= document.page_count:
            anchor = fragment.page
            page = document[anchor - 1]
            # PDF extraction and OCR have different coordinate conventions on
            # rotated pages. Until proven, display those pages without a mark.
            region = _valid_rect(fragment.bbox, page) if not page.rotation else None
            if region is not None:
                if fragment.extraction_method != "ocr":
                    hits = _literal_hits(page, query.quote, region)
                    if len(hits) == 1:
                        rectangles, kind = hits[0], "quote"
                if not rectangles:
                    rectangles, kind = [region], "fragment"
        elif query.quote.strip() and query.page is None:
            # DOCX logical page numbers are not physical page numbers. Locate
            # the quote in the actual converted PDF, and decline ambiguous hits.
            found = []
            for index in range(document.page_count):
                for hit in _literal_hits(document[index], query.quote):
                    found.append((index + 1, hit))
                    if len(found) > 1:
                        break
                if len(found) > 1:
                    break
            if len(found) == 1:
                anchor, rectangles = found[0]
                kind = "quote"
        page_number = query.page or anchor or 1
        if page_number > document.page_count:
            raise HTTPException(422, "Page outside document")
        if page_number != anchor:
            rectangles, kind = [], "none"
        page = document[page_number - 1]
        if page.rect.width <= 0 or page.rect.height <= 0:
            raise HTTPException(422, "Invalid page dimensions")
        scale = min(3.0, 2200 / max(page.rect.width, page.rect.height))
        # One page only; maximum long edge prevents excessive raster allocation.
        image = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
        return {
            "page": page_number, "page_count": document.page_count,
            "anchor_page": anchor, "converted": converted, "highlight": kind,
            "rectangles": [[r.x0 / page.rect.width, r.y0 / page.rect.height,
                            r.x1 / page.rect.width, r.y1 / page.rect.height] for r in rectangles],
            "image": base64.b64encode(image.tobytes("png")).decode("ascii"),
        }
