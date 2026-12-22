"""Deciding which version number an extracted record gets."""

from driftwatch.store.records import Record, RecordVersion, StoredRecord
from driftwatch.track.diff import ChangeKind, detect_change


def next_version(record: Record, stored: StoredRecord | None) -> RecordVersion:
    """Version 1 for a new record, one higher for any difference, otherwise the same number."""
    change = detect_change(stored.snapshot if stored else None, record.snapshot)
    current = stored.version if stored else 0
    version = current if change.kind is ChangeKind.UNCHANGED else current + 1
    return RecordVersion(record, version, change)
