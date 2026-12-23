"""Reading the text of a PDF, page by page, or failing with the reason."""

import io
import unicodedata

from pypdf import PageObject, PdfReader

from driftwatch.errors import ExtractionError

HEADER_SCAN_BYTES = 1024
MAX_PAGES = 2000
MAX_TEXT_BYTES = 12_000_000
MAX_UNREADABLE_RATIO = 0.01
UNREADABLE_CATEGORIES = frozenset({"Cc", "Cn", "Co", "Cs"})
PAINTING = frozenset(
    {b"Do", b"INLINE IMAGE", b"sh", b"S", b"s", b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*"}
    | {b"Tj", b"TJ", b"'", b'"'}
)


def read_pdf(body: bytes) -> list[str]:
    """The text of every page, in order; only a page that is really blank gives ''."""
    if b"%PDF-" not in body[:HEADER_SCAN_BYTES]:
        raise ExtractionError("body is not a PDF")
    try:
        pages, unread = _read_pages(body)
    except ExtractionError:
        raise
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"
        raise ExtractionError(f"PDF is damaged or not supported: {reason}") from exc
    if unread:
        numbers = ", ".join(map(str, unread))
        raise ExtractionError(f"PDF has pages without readable text, maybe scans: {numbers}")
    text = "".join(pages)
    if not text:
        raise ExtractionError("PDF has no text")
    if len(text.encode()) > MAX_TEXT_BYTES:
        raise ExtractionError("PDF has too much text to store")
    ratio = unreadable_ratio(text)
    if ratio > MAX_UNREADABLE_RATIO:
        raise ExtractionError(f"PDF text is garbled: {ratio:.1%} of it is not readable characters")
    return pages


def unreadable_ratio(text: str) -> float:
    """The share of characters that stand for nothing, as when a font has no text mapping."""
    characters = [char for char in text if not char.isspace()]
    bad = sum(
        char == "\ufffd" or unicodedata.category(char) in UNREADABLE_CATEGORIES
        for char in characters
    )
    return bad / len(characters) if characters else 0.0


def _read_pages(body: bytes) -> tuple[list[str], list[int]]:
    """Every page's text, and the numbers of pages that show something but have no text."""
    reader = PdfReader(io.BytesIO(body), strict=True)
    if reader.is_encrypted:
        raise ExtractionError("PDF is encrypted")
    if len(reader.pages) > MAX_PAGES:
        raise ExtractionError(f"PDF has {len(reader.pages)} pages, more than {MAX_PAGES}")
    pages, unread = [], []
    for number, page in enumerate(reader.pages, start=1):
        text = _clean(page.extract_text())
        if not text and _draws_something(page):
            unread.append(number)
        pages.append(text)
    return pages, unread


def _draws_something(page: PageObject) -> bool:
    """Whether the page paints anything; listing an image without drawing it doesn't count."""
    contents = page.get_contents()
    return contents is not None and any(operator in PAINTING for _, operator in contents.operations)


def _clean(text: str) -> str:
    """Keep the lines but drop stray spaces, and make sure the text can be stored."""
    storable = text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return "\n".join(line.strip() for line in storable.splitlines()).strip()
