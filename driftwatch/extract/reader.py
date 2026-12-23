"""Reading one stored page into checked items, whatever its format."""

from driftwatch.extract.html import parse_page
from driftwatch.extract.json_page import parse_json_page
from driftwatch.extract.page import ParsedPage, check_content_type
from driftwatch.extract.spec import ExtractConfig
from driftwatch.extract.validate import PageCheck, validate_page
from driftwatch.models import RawDocument
from driftwatch.store.blobs import BlobStore


def read_page(
    document: RawDocument, blobs: BlobStore, spec: ExtractConfig
) -> tuple[ParsedPage, PageCheck]:
    """Parse and validate a page; an unreadable one raises ExtractionError."""
    check_content_type(document.content_type, spec.is_json)
    parse = parse_json_page if spec.is_json else parse_page
    page = parse(blobs.get(document.blob_key), document.content_type, document.page_url, spec)
    return page, validate_page(page, spec)
