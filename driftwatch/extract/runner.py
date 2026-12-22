"""Runs one extraction of a source: latest raw page per URL -> records and quarantine."""

import logging
from collections import Counter, defaultdict
from collections.abc import Mapping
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
    Value,
    validate_page,
)
from driftwatch.log import kv
from driftwatch.models import RawDocument
from driftwatch.store.blobs import BlobStore, LocalBlobStore, RawIndex
from driftwatch.store.records import (
    Identity,
    QuarantinedRecord,
    Record,
    RecordStore,
    RecordVersion,
    StoredRecord,
)
from driftwatch.track.diff import ChangeKind
from driftwatch.track.health import suspicious_changes
from driftwatch.track.versions import find_absent, gone_versions, next_version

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
    unproven_absent: int = 0
    unproven_reason: str | None = None
    held: list[str] = field(default_factory=list)
    failed_pages: list[tuple[str, str]] = field(default_factory=list)
    drift: list[tuple[str, str]] = field(default_factory=list)

    @property
    def records(self) -> int:
        """Records extracted in this run; vanished ones were not."""
        return self.changes.total() - self.changes[ChangeKind.GONE]

    @property
    def quarantine_ratio(self) -> float:
        items = self.records + self.quarantined
        return self.quarantined / items if items else 0.0

    @property
    def over_quarantine_limit(self) -> bool:
        return self.quarantine_ratio > self.max_quarantine_ratio

    @property
    def succeeded(self) -> bool:
        """No unreadable pages, no drift, nothing held back and quarantine within the limit."""
        return not (self.failed_pages or self.drift or self.held or self.over_quarantine_limit)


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
    accept_changes: bool = False,
    now: datetime | None = None,
) -> ExtractSummary:
    """Extract every configured URL's latest raw copy and save records and quarantine.

    Records are held back if suspiciously many changed or vanished, unless accept_changes is set.
    """
    spec = extract_spec(config)
    extracted_at = now or datetime.now(UTC)
    summary = ExtractSummary(config.name, spec.max_quarantine_ratio)
    documents = latest_documents(config, RawIndex(data_dir, config.name), summary)
    items = _read_items(documents, LocalBlobStore(data_dir), spec, summary, extracted_at)
    unique = _resolve_duplicates(items, spec, summary, extracted_at)

    current = store.load_current(config.name)
    config_hash = spec.fingerprint()
    records = [_record(config.name, found, config_hash, extracted_at) for found in unique]
    versions = [next_version(record, current.get(record.identity)) for record in records]
    absent = find_absent(current, items.seen, {str(url) for url in config.urls})
    versions.extend(_prove_gone(absent, documents, items.unidentified, summary))

    summary.quarantined = len(items.quarantined)
    summary.changes.update(version.change.kind for version in versions)
    if not accept_changes:
        live_before = sum(not stored.gone for stored in current.values())
        summary.held = suspicious_changes(summary.changes, live_before, spec)
    if not summary.held:
        store.save_versions(versions)
    store.save_quarantined(items.quarantined)
    return summary


def _read_items(
    documents: list[RawDocument],
    blobs: BlobStore,
    spec: ExtractConfig,
    summary: ExtractSummary,
    extracted_at: datetime,
) -> _Items:
    """Parse and validate every page, noting which records were seen even if rejected."""
    items = _Items()
    for document in documents:
        summary.pages += 1
        checked = _check_document(document, blobs, spec, summary)
        if checked is None:
            continue
        page, check = checked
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
    return items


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


def why_absence_is_unproven(
    documents: list[RawDocument], summary: ExtractSummary, unidentified: int
) -> str | None:
    """Why a missing record might still be on the site, or None if we saw everything."""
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
