"""Extracted records and quarantined items, and the store that keeps them."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from driftwatch.extract.html import RawItem
from driftwatch.extract.validate import FieldProblem, Value


@dataclass(frozen=True)
class Record:
    """One valid item, identified within its source by the config's key fields.

    fetched_at is when the page was downloaded, extracted_at when it was processed.
    """

    source: str
    key: dict[str, str]
    url: str
    values: dict[str, Value | None]
    raw_sha256: str
    fetched_at: datetime
    extracted_at: datetime


@dataclass(frozen=True)
class QuarantinedRecord:
    """One rejected item, kept with its raw values so the problem can be inspected."""

    source: str
    url: str
    position: int
    raw: RawItem
    problems: tuple[FieldProblem, ...]
    raw_sha256: str
    quarantined_at: datetime


@dataclass(frozen=True)
class SaveCounts:
    """How many saved records were new and how many had been seen before."""

    new: int = 0
    seen_before: int = 0


class RecordStore(Protocol):
    """Where records and quarantined items are written."""

    def save_records(self, records: Sequence[Record]) -> SaveCounts:
        """Insert or update records by source and key."""
        ...

    def save_quarantined(self, items: Sequence[QuarantinedRecord]) -> None:
        """Insert or update quarantined items by source, page content and position."""
        ...
