"""Runs one extraction of a source: latest raw page per URL -> records and quarantine."""

import logging
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

from driftwatch.config import SourceConfig
from driftwatch.errors import ConfigError, ExtractionError
from driftwatch.extract.attachments import pdf_url, read_pdf_text
from driftwatch.extract.links import collect_links
from driftwatch.extract.page import ParsedPage, RawItem
from driftwatch.extract.reader import read_page
from driftwatch.extract.spec import PDF_HASH_FIELD, ExtractConfig, PdfConfig
from driftwatch.extract.summary import ExtractSummary
from driftwatch.extract.validate import (
    FieldProblem,
    InvalidItem,
    PageCheck,
    Problem,
    ValidItem,
    Value,
    find_drift,
)
from driftwatch.log import kv
from driftwatch.models import RawDocument
from driftwatch.store.blobs import BlobStore, LocalBlobStore, RawIndex
from driftwatch.store.records import (
    Identity,
    PdfText,
    QuarantinedRecord,
    Record,
    RecordStore,
    RecordVersion,
    StoredRecord,
)
from driftwatch.track.health import suspicious_changes
from driftwatch.track.versions import find_absent, gone_versions, next_version

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Found:
    """A valid item together with the page it came from."""

    document: RawDocument
    page: ParsedPage
    item: ValidItem
    key: dict[str, str]

    @property
    def identity(self) -> Identity:
        return tuple(self.key.items())


@dataclass
class _Items:
    """Everything the pages contained: valid items, rejected ones and every key we could read."""

    found: list[_Found] = field(default_factory=list)
    quarantined: list[QuarantinedRecord] = field(default_factory=list)
    seen: set[Identity] = field(default_factory=set)
    unidentified: int = 0


def run_extract(
    config: SourceConfig,
    data_dir: Path,
    store: RecordStore,
    *,
    run_id: str | None = None,
    accept_changes: bool = False,
    now: datetime | None = None,
) -> ExtractSummary:
    """Extract the latest raw copy of every page and save records and quarantine.

    Records are held back if suspiciously many changed or vanished, unless accept_changes is set.
    """
    spec = extract_spec(config)
    extracted_at = now or datetime.now(UTC)
    summary = ExtractSummary(config.name, spec.max_quarantine_ratio)
    blobs = LocalBlobStore(data_dir)
    latest = RawIndex(data_dir, config.name).latest()
    lists, documents = _find_documents(config, latest, blobs, summary)
    items = _read_items(documents, blobs, config, spec, summary, extracted_at)
    unique = _resolve_duplicates(items, spec, summary, extracted_at)

    if spec.pdf is not None:
        unique, texts = _read_pdfs(unique, spec.pdf, latest, blobs, summary, extracted_at)
        store.save_pdf_texts(texts)

    current = store.load_current(config.name)
    config_hash = spec.fingerprint()
    records = [_record(config.name, found, config_hash, extracted_at) for found in unique]
    versions = [next_version(record, current.get(record.identity)) for record in records]
    if spec.track_gone:
        pages = None if config.follow else {str(url) for url in config.urls}
        absent = find_absent(current, items.seen, pages)
        versions.extend(_prove_gone(absent, lists + documents, items.unidentified, summary))

    summary.quarantined = len(items.quarantined)
    summary.changes.update(version.change.kind for version in versions)
    if not accept_changes:
        live_before = sum(not stored.gone for stored in current.values())
        summary.held = suspicious_changes(summary.changes, live_before, spec)
    if not summary.held:
        store.save_versions(versions, run_id or uuid.uuid4().hex, extracted_at)
    store.save_quarantined(items.quarantined)
    return summary


def _read_items(
    documents: list[RawDocument],
    blobs: BlobStore,
    config: SourceConfig,
    spec: ExtractConfig,
    summary: ExtractSummary,
    extracted_at: datetime,
) -> _Items:
    """Parse and validate every page, noting which records were seen even if rejected.

    Followed pages hold one item each, so missing fields are judged over all of them together.
    """
    items = _Items()
    followed: list[RawItem] = []
    for document in documents:
        summary.pages += 1
        checked = _check_document(document, blobs, spec, summary)
        if checked is None:
            continue
        page, check = checked
        if config.follow and page.items:
            followed.extend(page.items)
        else:
            _add_drift(document.url, check.drift, summary)
        for valid in check.valid:
            found = _Found(document, page, valid, record_key(spec, valid.values))
            items.found.append(found)
            items.seen.add(found.identity)
        for invalid in check.invalid:
            items.quarantined.append(_quarantine(document, invalid, extracted_at))
            if all(name in invalid.values for name in spec.key):
                items.seen.add(tuple(record_key(spec, invalid.values).items()))
            else:
                items.unidentified += 1
    if followed:
        _add_drift(str(config.urls[0]), find_drift(followed, spec), summary)
    return items


def _add_drift(url: str, messages: list[str], summary: ExtractSummary) -> None:
    for message in messages:
        summary.drift.append((url, message))
        logger.warning(kv("drift", url=url, reason=message))


def _resolve_duplicates(
    items: _Items, spec: ExtractConfig, summary: ExtractSummary, extracted_at: datetime
) -> list[_Found]:
    """One item per key; copies that disagree are moved to quarantine."""
    unique, conflicts = merge_duplicates(items.found)
    summary.duplicates_merged = len(items.found) - len(unique) - sum(map(len, conflicts))
    for group in conflicts:
        for found in group:
            rejected = _duplicate(found, spec, len(group))
            items.quarantined.append(_quarantine(found.document, rejected, extracted_at))
    return unique


def _read_pdfs(
    items: list[_Found],
    pdf: PdfConfig,
    latest: Mapping[str, RawDocument],
    blobs: BlobStore,
    summary: ExtractSummary,
    extracted_at: datetime,
) -> tuple[list[_Found], list[PdfText]]:
    """Add each item's PDF hash to its values, and read every PDF once."""
    summary.max_unreadable_pdf_ratio = pdf.max_unreadable_ratio
    texts: dict[str, PdfText] = {}
    completed = []
    for found in items:
        url = pdf_url(found.item.values, pdf)
        document = latest.get(url) if url else None
        if url and document is None:
            summary.pdfs_missing += 1
        if document is not None and document.sha256 not in texts:
            text = read_pdf_text(document, blobs, extracted_at)
            texts[document.sha256] = text
            if text.error is None:
                summary.pdfs_read += 1
            else:
                summary.pdfs_unreadable.append((document.url, text.error))
                logger.warning(kv("pdf_unreadable", url=document.url, reason=text.error))
        values = {**found.item.values, PDF_HASH_FIELD: document.sha256 if document else None}
        completed.append(replace(found, item=replace(found.item, values=values)))
    return completed, list(texts.values())


def _prove_gone(
    absent: list[StoredRecord],
    documents: list[RawDocument],
    unidentified: int,
    summary: ExtractSummary,
) -> list[RecordVersion]:
    """Closing versions for absent records, or none if they might still be on the site."""
    if not absent:
        return []
    unproven = why_absence_is_unproven(documents, summary, unidentified)
    if unproven:
        summary.unproven_absent = len(absent)
        summary.unproven_reason = unproven
        return []
    return gone_versions(absent, max(document.fetched_at for document in documents))


def extract_spec(config: SourceConfig) -> ExtractConfig:
    """The source's extract block, or a ConfigError if it has none."""
    if config.extract is None:
        raise ConfigError(f"source {config.name!r} has no extract block")
    return config.extract


def _find_documents(
    config: SourceConfig,
    latest: Mapping[str, RawDocument],
    blobs: BlobStore,
    summary: ExtractSummary,
) -> tuple[list[RawDocument], list[RawDocument]]:
    """The list pages, if the source follows links, and the pages that hold the items."""
    configured = _latest_documents(config.name, map(str, config.urls), latest, summary)
    if config.follow is None:
        return [], configured
    links = collect_links(configured, blobs, config.follow)
    summary.failed_pages.extend(links.problems)
    summary.links_over_limit = links.over_limit
    return configured, _latest_documents(config.name, links.urls, latest, summary)


def _latest_documents(
    source: str, urls: Iterable[str], latest: Mapping[str, RawDocument], summary: ExtractSummary
) -> list[RawDocument]:
    """The newest index entry for each URL, in the given order."""
    documents = []
    for url in urls:
        if url in latest:
            documents.append(latest[url])
        else:
            summary.missing_raw += 1
            logger.info(kv("no_raw_copy", source=source, url=url))
    return documents


def why_absence_is_unproven(
    documents: list[RawDocument], summary: ExtractSummary, unidentified: int
) -> str | None:
    """Why a missing record might still be on the site, or None if we saw everything."""
    if summary.links_over_limit:
        return "the list has more links than follow.max_pages allows"
    run_ids = {document.run_id for document in documents}
    if summary.missing_raw or len(run_ids) != 1 or None in run_ids:
        return "the pages don't all come from one fetch run"
    if summary.failed_pages or summary.drift:
        return "some pages could not be read properly"
    if unidentified:
        return f"{unidentified} quarantined items could not be identified"
    return None


def _check_document(
    document: RawDocument, blobs: BlobStore, spec: ExtractConfig, summary: ExtractSummary
) -> tuple[ParsedPage, PageCheck] | None:
    """Parse and validate one page, recording a failure on the summary."""
    try:
        return read_page(document, blobs, spec)
    except ExtractionError as exc:
        summary.failed_pages.append((document.url, str(exc)))
        logger.warning(kv("page_failed", url=document.url, reason=exc))
        return None


def record_key(spec: ExtractConfig, values: Mapping[str, Value | None]) -> dict[str, str]:
    """The item's key fields as text, in config order; key fields are always required."""
    return {name: str(values[name]) for name in spec.key}


def merge_duplicates(found: list[_Found]) -> tuple[list[_Found], list[list[_Found]]]:
    """One item per key, and the groups that share a key but disagree on the values.

    Identical copies are the same item listed twice, so the most recently fetched one is kept.
    """
    groups: dict[Identity, list[_Found]] = defaultdict(list)
    for item in found:
        groups[item.identity].append(item)
    unique: list[_Found] = []
    conflicts: list[list[_Found]] = []
    for group in groups.values():
        if all(copy.item.values == group[0].item.values for copy in group):
            unique.append(max(group, key=lambda copy: copy.document.fetched_at))
        else:
            conflicts.append(group)
    return unique, conflicts


def _duplicate(found: _Found, spec: ExtractConfig, count: int) -> InvalidItem:
    """Every conflicting copy is quarantined, since we can't tell which one is right."""
    problem = FieldProblem(
        ",".join(spec.key),
        Problem.DUPLICATE_KEY,
        f"key {found.key} appears {count} times with different values",
    )
    raw = found.page.items[found.item.position]
    return InvalidItem(found.item.position, raw, (problem,), found.item.values)


def _record(source: str, found: _Found, config_hash: str, extracted_at: datetime) -> Record:
    return Record(
        source=source,
        key=found.key,
        url=found.document.url,
        values=found.item.values,
        config_hash=config_hash,
        raw_sha256=found.document.sha256,
        fetched_at=found.document.fetched_at,
        extracted_at=extracted_at,
    )


def _quarantine(
    document: RawDocument, item: InvalidItem, quarantined_at: datetime
) -> QuarantinedRecord:
    return QuarantinedRecord(
        source=document.source,
        url=document.url,
        position=item.position,
        raw=item.raw,
        problems=item.problems,
        raw_sha256=document.sha256,
        quarantined_at=quarantined_at,
    )
