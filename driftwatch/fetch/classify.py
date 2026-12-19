"""Map an HTTP response to a FetchOutcome."""

from collections.abc import Mapping

from driftwatch.models import FetchOutcome

BLOCK_MARKERS: tuple[tuple[str, FetchOutcome], ...] = (
    ("captcha", FetchOutcome.CAPTCHA),
    ("verify you are human", FetchOutcome.CAPTCHA),
    ("are you a robot", FetchOutcome.CAPTCHA),
    ("access denied", FetchOutcome.BLOCKED),
    ("request blocked", FetchOutcome.BLOCKED),
)

SCANNED_CONTENT_TYPES = ("text/html", "application/xhtml+xml", "text/plain")


def classify(status_code: int, headers: Mapping[str, str], body_text: str) -> FetchOutcome:
    """Decide what a response means, including block pages disguised as 200 OK."""
    if 200 <= status_code < 300:
        return detect_block_page(headers, body_text) or FetchOutcome.OK
    if status_code == 304:
        return FetchOutcome.NOT_MODIFIED
    if status_code == 403:
        return detect_block_page(headers, body_text) or FetchOutcome.BLOCKED
    if status_code in (404, 410):
        return FetchOutcome.NOT_FOUND
    if status_code == 429:
        return FetchOutcome.RATE_LIMITED
    if 500 <= status_code < 600:
        return FetchOutcome.SERVER_ERROR
    return FetchOutcome.UNEXPECTED_STATUS


def detect_block_page(headers: Mapping[str, str], body_text: str) -> FetchOutcome | None:
    """Return CAPTCHA or BLOCKED if a text body contains a known marker, else None."""
    if not _is_scanned_content_type(headers):
        return None
    lowered = body_text.lower()
    for marker, outcome in BLOCK_MARKERS:
        if marker in lowered:
            return outcome
    return None


def _is_scanned_content_type(headers: Mapping[str, str]) -> bool:
    """Only text bodies are scanned, so binary files never match by accident."""
    content_type = header_value(headers, "content-type") or ""
    return content_type.split(";")[0].strip().lower() in SCANNED_CONTENT_TYPES


def header_value(headers: Mapping[str, str], name: str) -> str | None:
    """Look up a header case-insensitively, for plain dicts as well as httpx.Headers."""
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value
    return None
