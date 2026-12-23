"""Deciding which version each record gets, and which stored records have vanished."""

from collections.abc import Iterable, Mapping, Set
from datetime import datetime

from driftwatch.store.records import Identity, Record, RecordVersion, StoredRecord
from driftwatch.track.diff import Change, ChangeKind, detect_change


def next_version(record: Record, stored: StoredRecord | None) -> RecordVersion:
    """Version 1 for a new record, one higher for any difference, otherwise the same number."""
    change = detect_change(stored.record.snapshot if stored else None, record.snapshot)
    if stored is not None and stored.gone:
        change = Change(ChangeKind.RETURNED, change.fields)
    current = stored.version if stored else 0
    version = current if change.kind is ChangeKind.UNCHANGED else current + 1
    return RecordVersion(record, version, change)


def find_absent(
    current: Mapping[Identity, StoredRecord], seen: Set[Identity], urls: Set[str] | None
) -> list[StoredRecord]:
    """Live records not seen in this run, only from the given pages unless urls is None."""
    return [
        stored
        for identity, stored in current.items()
        if not stored.gone and identity not in seen and (urls is None or stored.record.url in urls)
    ]


def gone_versions(absent: Iterable[StoredRecord], gone_at: datetime) -> list[RecordVersion]:
    """A closing version for each vanished record, keeping its last known values."""
    return [
        RecordVersion(stored.record, stored.version + 1, Change(ChangeKind.GONE), gone_at)
        for stored in absent
    ]
