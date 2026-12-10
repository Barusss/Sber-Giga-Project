"""Read live official Rosstandart registry cards for GOST and SP standards.

Fail closed on ambiguity. No generic URLs are fetched: both search and detail
requests are restricted to https://protect.gost.ru, and redirects are disabled.
Public HTML is untrusted.

GOST is published under /gost with cards at /gost/details/{uuid}; Svody
pravil (SP) live on a separate section, /sp, with cards at /sp/details/{uuid}.
Both share the same card layout (H1 designation, status badge and labelled
fields), so a single parser handles them after the section is selected by the
designation prefix.
"""
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from threading import Lock
from urllib.parse import urlparse
from uuid import uuid4

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel

from app.normatives.extraction import normalize_code
from app.ai import diagnostics

BASE_URL = "https://protect.gost.ru"
DETAIL_PATH = re.compile(
    r"^/(?:gost|sp)/details/[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$"
)
SEARCH_PATHS = ("/gost", "/sp")
EXACT_GOST = re.compile(
    r"^ГОСТ(?: Р)?(?: (?:ИСО|МЭК|ISO|IEC))? \d+(?:\.\d+){0,5}-\d{2,4}$"
)
# SP uses dots as separators (СП 48.13330.2019); PDF text can contain a
# typographic hyphen instead of the second dot, so both are accepted.
EXACT_SP = re.compile(r"^СП \d+(?:\.\d+){1,4}\.\d{4}$")
STATUS_MAP = {
    "Действует": "active",
    "Действует только в РФ": "active",
    "Заменен": "obsolete",
    "Отменен": "obsolete",
    "Срок действия истек": "obsolete",
    "Утратил силу в РФ": "obsolete",
    "Принят": "unknown",
    "Действует с ограничением": "unknown",
}
STATUS_UNKNOWN = "unknown"
MAX_HTML_BYTES = 2_000_000
TITLE_FIELD = "Заглавие на русском языке"


class RegistryError(Exception):
    """Official site unreachable, changed layout or inconsistent content."""

    def __init__(self, message: str, reason: str = "official_verification_unavailable"):
        super().__init__(message)
        self.reason = reason


class RegistryResult(BaseModel):
    code: str
    status: str = STATUS_UNKNOWN
    registry_status: str | None = None
    title: str | None = None
    replacement: str | None = None
    source_url: str | None = None
    checked_at: datetime | None = None
    reason: str | None = None


def standard_kind(code: str) -> str | None:
    """Return the official registry section for a fully-qualified designation.

    None means the code cannot be verified on protect.gost.ru: an SP without a
    year shares a prefix with every later edition and must not be resolved by
    fuzzy search.
    """
    code = normalize_code(code)
    if EXACT_GOST.fullmatch(code):
        return "gost"
    if EXACT_SP.fullmatch(code):
        return "sp"
    return None


def search_path(kind: str) -> str:
    return f"/{kind}"


def detail_path(url: str | None) -> str | None:
    if not url:
        return None
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.netloc != "protect.gost.ru":
        return None
    if parsed.params or parsed.query or parsed.fragment:
        return None
    if not DETAIL_PATH.fullmatch(parsed.path):
        return None
    return parsed.path


def parse_search(html: str, requested_code: str) -> str | None:
    """Use only an exact designation's link; never take the first fuzzy hit."""
    requested_code = normalize_code(requested_code)
    kind = standard_kind(requested_code)
    if kind is None:
        return None
    soup = BeautifulSoup(html, "html.parser")
    found = set()
    for anchor in soup.select("a[href]"):
        raw_href = anchor.get("href", "")
        path = raw_href if raw_href.startswith("/") else detail_path(raw_href)
        if not path or not DETAIL_PATH.fullmatch(path) or not path.startswith(f"/{kind}/"):
            continue
        if normalize_code(anchor.get_text(" ", strip=True)) == requested_code:
            found.add(path)
    if len(found) == 1:
        return next(iter(found))
    return None


def _labelled_fields(soup: BeautifulSoup, labels: set[str]) -> dict[str, list[str]]:
    """Collect values for known field labels regardless of the card layout.

    Modern cards render each field as a label line followed by its value line,
    while older fixtures used sibling ``div``/``span`` pairs. Both reduce to
    "label line, then the next non-empty line", so the parser scans the visible
    text once and picks only the labels it knows, avoiding false matches from
    prose that happens to repeat a label phrase.
    """
    text = [re.sub(r"\s+", " ", part).strip()
            for part in soup.get_text("\n", strip=True).splitlines()]
    text = [part for part in text if part]
    fields: dict[str, list[str]] = {}
    for index, value in enumerate(text[:-1]):
        if value not in labels:
            continue
        following = text[index + 1]
        if following in {"-", "—"}:
            continue
        fields.setdefault(value, []).append(following)
    return fields


def parse_detail(html: str, code: str, source_url: str) -> RegistryResult:
    """Require an exact H1, exact registered designation and known status."""
    soup = BeautifulSoup(html, "html.parser")
    heading = soup.find("h1")
    if heading is None or normalize_code(heading.get_text(" ", strip=True)) != code:
        raise RegistryError("Official card designation does not match the requested standard")

    text = [re.sub(r"\s+", " ", part).strip()
            for part in soup.get_text("\n", strip=True).splitlines()]
    text = [part for part in text if part]
    try:
        pos = next(i for i, value in enumerate(text) if normalize_code(value) == code)
    except StopIteration as exc:
        raise RegistryError("Official card heading cannot be read") from exc

    # Structured DOM text; the status badge sits right under the H1, before
    # the 'Основные сведения' section and outside the footer legend.
    status_candidates = [
        value for value in text[pos + 1:pos + 12]
        if value in STATUS_MAP
    ]
    if len(status_candidates) != 1:
        raise RegistryError("Official status missing or ambiguous")
    label = status_candidates[0]

    fields = _labelled_fields(soup, {TITLE_FIELD, "Обозначение", "Полное обозначение",
                                     "Обозначение заменяющего"})

    def unique_field(name: str) -> str | None:
        values = fields.get(name, [])
        if len(values) != 1:
            return None
        return values[0]

    short_designations = fields.get("Обозначение", [])
    full_designations = fields.get("Полное обозначение", [])
    # Harmonized GOST cards may append a foreign standard in parentheses to
    # their full designation. The domestic edition must still match exactly.
    def matches_full(value: str) -> bool:
        normalized = normalize_code(value)
        if normalized == code:
            return True
        return standard_kind(code) == "gost" and bool(re.fullmatch(
            re.escape(code) + r" \((?:МЭК|ИСО|IEC|ISO|EN)(?: (?:IEC|ISO))? \d+(?:[.:\-/]\d+)*\)",
            normalized,
        ))

    if (not short_designations and not full_designations
            or any(normalize_code(value) != code for value in short_designations)
            or any(not matches_full(value) for value in full_designations)):
        raise RegistryError("Official card registration differs from its heading")
    replacement = unique_field("Обозначение заменяющего")
    return RegistryResult(
        code=code, status=STATUS_MAP[label], registry_status=label,
        title=unique_field(TITLE_FIELD),
        replacement=replacement, source_url=source_url,
        checked_at=datetime.now(timezone.utc),
        reason=("restrictions_or_pending" if STATUS_MAP[label] == "unknown" else None),
    )


def _retry_after(value: str | None, default: float) -> float:
    if value:
        try:
            if value.isascii() and value.isdigit():
                return float(int(value))
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            return max(0.0, (date - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            pass
    return default


class _RequestGate:
    """One HTTP request at a time per API process, with a shared cooldown.

    The interval is a conservative application policy, not a published
    Rosstandart quota. A long Retry-After never occupies a worker sleeping.
    """
    def __init__(self, client=None, *, clock=time.monotonic, sleep=time.sleep):
        self.client = client
        self.clock = clock
        self.sleep = sleep
        self.lock = Lock()
        self.next_request = 0.0
        self.blocked_until = 0.0
        self.blocked_reason = "official_verification_unavailable"

    def _block(self, seconds: float, reason: str) -> None:
        self.blocked_until = self.clock() + seconds
        self.blocked_reason = reason
        diagnostics.record("registry.cooldown", reason=reason, seconds=seconds)
        raise RegistryError("Official registry temporarily unavailable", reason)

    def get(self, url: str, params: dict | None) -> httpx.Response:
        with self.lock:
            if self.clock() < self.blocked_until:
                diagnostics.record("registry.cooldown", reason=self.blocked_reason,
                                   seconds=round(self.blocked_until - self.clock(), 2))
                raise RegistryError("Official registry cooldown", self.blocked_reason)
            if self.client is None:
                self.client = httpx.Client(timeout=6.0, follow_redirects=False)
            for attempt in range(3):
                delay = self.next_request - self.clock()
                if delay > 0:
                    self.sleep(delay)
                call_id = uuid4().hex
                started = self.clock()
                diagnostics.record("registry.http.request", call_id=call_id,
                                   attempt=attempt + 1, method="GET")
                diagnostics.capture(call_id, "request", {
                    "method": "GET", "url": url, "params": params,
                })
                try:
                    response = self.client.get(url, params=params, timeout=6.0,
                                               follow_redirects=False)
                except httpx.RequestError as exc:
                    diagnostics.record("registry.http.error", call_id=call_id,
                                       error_type=type(exc).__name__)
                    self.blocked_until = self.clock() + 30.0
                    self.blocked_reason = "registry_network_unavailable"
                    raise RegistryError("Cannot reach official Rosstandart registry",
                                        self.blocked_reason) from exc
                self.next_request = self.clock() + 1.0
                status = response.status_code
                diagnostics.record("registry.http.response", call_id=call_id,
                                   status_code=status, response_bytes=len(response.content),
                                   elapsed_ms=round((self.clock() - started) * 1000))
                if diagnostics.captures_payloads():
                    diagnostics.capture(call_id, "response", {
                        "status_code": status,
                        "body": response.text if len(response.content) <= MAX_HTML_BYTES else None,
                        "body_omitted": len(response.content) > MAX_HTML_BYTES,
                    })
                retry_after = response.headers.get("Retry-After")
                if status == 403:
                    self._block(max(600.0, _retry_after(retry_after, 600.0)),
                                "registry_access_denied")
                if status == 429:
                    self._block(max(1.0, _retry_after(retry_after, 60.0)),
                                "registry_rate_limited")
                if status == 503:
                    delay = max(2.0 ** attempt, _retry_after(retry_after, 0.0))
                    if attempt == 2 or delay > 4.0:
                        self._block(max(60.0, delay), "registry_temporarily_unavailable")
                    self.next_request = max(self.next_request, self.clock() + delay)
                    continue
                return response
            raise AssertionError("Unreachable registry retry state")


_SHARED_GATE = _RequestGate()


class RosstandartClient:
    def __init__(self, http_client: httpx.Client | None = None, *, gate=None):
        # Explicit mock transports get isolated state. Production callers
        # share a single rate limiter and persistent connection pool.
        self._gate = gate if gate is not None else (
            _RequestGate(http_client) if http_client is not None else _SHARED_GATE
        )

    def _fetch(self, path: str, params: dict | None = None) -> str:
        if path not in SEARCH_PATHS and not DETAIL_PATH.fullmatch(path):
            raise RegistryError("Refused unexpected registry URL")
        url = BASE_URL + path
        response = self._gate.get(url, params)
        if response.status_code != 200:
            raise RegistryError("Official Rosstandart registry returned an unsuccessful status")
        if len(response.content) > MAX_HTML_BYTES:
            raise RegistryError("Official registry response too large")
        content_type = response.headers.get("content-type", "")
        if "text/html" not in content_type:
            raise RegistryError("Official registry returned unexpected content type")
        return response.text

    def lookup(self, code: str, source_url: str | None = None) -> RegistryResult:
        code = normalize_code(code)
        kind = standard_kind(code)
        if kind is None:
            return RegistryResult(code=code, reason="unsupported_or_incomplete_designation")
        path = detail_path(source_url)
        if path is not None and not path.startswith(f"/{kind}/"):
            # A saved hint for another section cannot describe this code.
            path = None
        try:
            if path is None:
                listing = self._fetch(search_path(kind), params={"search": code})
                path = parse_search(listing, code)
            if path is None:
                return RegistryResult(code=code, reason="exact_official_card_not_found")
            url = BASE_URL + path
            detail = self._fetch(path)
            return parse_detail(detail, code, url)
        except RegistryError as exc:
            return RegistryResult(code=code, reason=exc.reason)
