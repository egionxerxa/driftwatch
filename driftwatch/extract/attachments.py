"""The PDFs that records link to: which ones to download, and reading their text."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urldefrag, urlsplit

from driftwatch.errors import ExtractionError
from driftwatch.extract.pdf import read_pdf
from driftwatch.extract.reader import read_page
from driftwatch.extract.spec import ExtractConfig, PdfConfig
from driftwatch.extract.validate import Value
from driftwatch.models import RawDocument
from driftwatch.store.blobs import BlobStore
from driftwatch.store.records import PdfText


@dataclass
class PdfLinks:
    """The PDFs to download, and what was left out or went wrong."""

    urls: list[str] = field(default_factory=list)
    over_limit: int = 0
    offsite: int = 0
    problems: list[tuple[str, str]] = field(default_factory=list)


def pdf_url(values: Mapping[str, Value | None], pdf: PdfConfig) -> str | None:
    """The address of an item's PDF, or None if it has none."""
    value = values.get(pdf.field)
    return urldefrag(value).url if isinstance(value, str) else None


def collect_pdf_links(
    documents: Iterable[RawDocument], blobs: BlobStore, spec: ExtractConfig, pdf: PdfConfig
) -> PdfLinks:
    """PDFs of the valid items, on the page's own host, cut off at max_files."""
    links = PdfLinks()
    found: dict[str, None] = {}
    offsite: set[str] = set()
    for document in documents:
        try:
            _, check = read_page(document, blobs, spec)
        except ExtractionError as exc:
            links.problems.append((document.url, str(exc)))
            continue
        for item in check.valid:
            url = pdf_url(item.values, pdf)
            if url is None:
                continue
            if urlsplit(url).hostname == urlsplit(document.url).hostname:
                found[url] = None
            else:
                offsite.add(url)
    links.urls = list(found)[: pdf.max_files]
    links.over_limit = len(found) - len(links.urls)
    links.offsite = len(offsite)
    return links


def read_pdf_text(document: RawDocument, blobs: BlobStore, extracted_at: datetime) -> PdfText:
    """The text of a stored PDF, or the reason it can't be read."""
    pages: list[str] = []
    error = None
    try:
        pages = read_pdf(blobs.get(document.blob_key))
    except ExtractionError as exc:
        error = str(exc)
    return PdfText(document.source, document.sha256, document.url, pages, error, extracted_at)
