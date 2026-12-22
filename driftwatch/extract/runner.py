"""Runs one extraction of a source: latest raw page per URL -> records and quarantine."""

import logging
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from driftwatch.config import SourceConfig
from driftwatch.errors import ConfigError, ExtractionError
from driftwatch.extract.html import ParsedPage, parse_page
from driftwatch.extract.spec import ExtractConfig
from driftwatch.extract.validate import (
    FieldProblem,
    InvalidItem,
    PageCheck,
    Problem,
    ValidItem,
    validate_page,
)
from driftwatch.log import kv
from driftwatch.models import RawDocument
from driftwatch.store.blobs import BlobStore, LocalBlobStore, RawIndex
from driftwatch.store.records import Identity, QuarantinedRecord, Record, RecordStore
from driftwatch.track.diff import ChangeKind
from driftwatch.track.versions import next_version

logger = logging.getLogger(__name__)

HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})


@dataclass
class ExtractSummary:
    """Counts and problems for one extraction run, used for the CLI summary and exit code."""

    source: str
    max_quarantine_ratio: float
    pages: int = 0
    missing_raw: int = 0
    changes: Counter[ChangeKind] = field(default_factory=Counter)
    duplicates_merged: int = 0
    quarantined: int = 0
    failed_pages: list[tuple[str, str]] = field(default_factory=list)
    drift: list[tuple[str, str]] = field(default_factory=list)

    @property
    def records(self) -> int:
        return self.changes.total()

    @property
    def quarantine_ratio(self) -> float:
        items = self.records + self.quarantined
        return self.quarantined / items if items else 0.0

    @property
    def over_quarantine_limit(self) -> bool:
        return self.quarantine_ratio > self.max_quarantine_ratio

    @property
    def succeeded(self) -> bool:
        """No unreadable pages, no drift and quarantine within the configured limit."""
        return not self.failed_pages and not self.drift and not self.over_quarantine_limit


@dataclass(frozen=True)
class _Found:
    """A valid item together with the page it came from."""

    document: RawDocument
    page: ParsedPage
    item: ValidItem
    key: dict[str, str]


def run_extract(
    config: SourceConfig,
    data_dir: Path,
    store: RecordStore,
    *,
    now: datetime | None = None,
) -> ExtractSummary:
    """Extract every configured URL's latest raw copy and save records and quarantine."""
    spec = extract_spec(config)
    extracted_at = now or datetime.now(UTC)
    summary = ExtractSummary(config.name, spec.max_quarantine_ratio)
    blobs = LocalBlobStore(data_dir)
    found: list[_Found] = []
    quarantined: list[QuarantinedRecord] = []

    for document in latest_documents(config, RawIndex(data_dir, config.name), summary):
        summary.pages += 1
        checked = _check_document(document, blobs, spec, summary)
        if checked is None:
            continue
        page, check = checked
        found.extend(_Found(document, page, item, record_key(spec, item)) for item in check.valid)
        quarantined.extend(
            _quarantine(config.name, document, item, extracted_at) for item in check.invalid
        )

    unique, conflicts = merge_duplicates(found)
    summary.duplicates_merged = len(found) - len(unique) - sum(map(len, conflicts))
    for group in conflicts:
        for item in group:
            invalid = _duplicate(item, spec, len(group))
            quarantined.append(_quarantine(config.name, item.document, invalid, extracted_at))
    current = store.load_current(config.name)
    config_hash = spec.fingerprint()
    records = [_record(config.name, f, config_hash, extracted_at) for f in unique]
    versions = [next_version(record, current.get(record.identity)) for record in records]

    store.save_versions(versions)
    store.save_quarantined(quarantined)
    summary.changes.update(version.change.kind for version in versions)
    summary.quarantined = len(quarantined)
    return summary


def extract_spec(config: SourceConfig) -> ExtractConfig:
    """The source's extract block, or a ConfigError if it has none."""
    if config.extract is None:
        raise ConfigError(f"source {config.name!r} has no extract block")
    return config.extract


def latest_documents(
    config: SourceConfig, index: RawIndex, summary: ExtractSummary
) -> list[RawDocument]:
    """The newest index entry for each configured URL, in config order."""
    latest = index.latest()
    documents = []
    for url in (str(u) for u in config.urls):
        if url in latest:
            documents.append(latest[url])
        else:
            summary.missing_raw += 1
            logger.info(kv("no_raw_copy", source=config.name, url=url))
    return documents


def _check_document(
    document: RawDocument, blobs: BlobStore, spec: ExtractConfig, summary: ExtractSummary
) -> tuple[ParsedPage, PageCheck] | None:
    """Parse and validate one page, recording failures and drift on the summary."""
    media_type = (document.content_type or "").split(";")[0].strip().lower()
    try:
        if media_type and media_type not in HTML_TYPES:
            raise ExtractionError(f"content type {media_type!r} is not HTML")
        page = parse_page(
            blobs.get(document.blob_key), document.content_type, document.page_url, spec
        )
    except ExtractionError as exc:
        summary.failed_pages.append((document.url, str(exc)))
        logger.warning(kv("page_failed", url=document.url, reason=exc))
        return None
    check = validate_page(page, spec)
    for message in check.drift:
        summary.drift.append((document.url, message))
        logger.warning(kv("drift", url=document.url, reason=message))
    return page, check


def record_key(spec: ExtractConfig, item: ValidItem) -> dict[str, str]:
    """The item's key fields as text, in config order; key fields are always required."""
    return {name: str(item.values[name]) for name in spec.key}


def merge_duplicates(found: list[_Found]) -> tuple[list[_Found], list[list[_Found]]]:
    """One item per key, and the groups that share a key but disagree on the values.

    Identical copies are the same item listed twice, so the most recently fetched one is kept.
    """
    groups: dict[Identity, list[_Found]] = defaultdict(list)
    for item in found:
        groups[tuple(item.key.items())].append(item)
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
    return InvalidItem(found.item.position, raw, (problem,))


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
    source: str, document: RawDocument, item: InvalidItem, quarantined_at: datetime
) -> QuarantinedRecord:
    return QuarantinedRecord(
        source=source,
        url=document.url,
        position=item.position,
        raw=item.raw,
        problems=item.problems,
        raw_sha256=document.sha256,
        quarantined_at=quarantined_at,
    )
