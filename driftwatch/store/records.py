"""Records, their versions and quarantined items, and the store that keeps them."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from driftwatch.extract.page import RawItem
from driftwatch.extract.validate import FieldProblem, Value
from driftwatch.facts.grounding import Fact
from driftwatch.track.diff import Change, Snapshot

Identity = tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Record:
    """One valid item, identified within its source by the config's key fields.

    fetched_at is when the page was downloaded, extracted_at when it was processed.
    """

    source: str
    key: dict[str, str]
    url: str
    values: dict[str, Value | None]
    config_hash: str
    raw_sha256: str
    fetched_at: datetime
    extracted_at: datetime

    @property
    def identity(self) -> Identity:
        """The key in a hashable form."""
        return tuple(self.key.items())

    @property
    def snapshot(self) -> Snapshot:
        """The part of the record that is compared between runs."""
        return Snapshot(self.values, self.config_hash)


@dataclass(frozen=True)
class StoredRecord:
    """What the store currently holds for one record; gone means it vanished from the site."""

    record: Record
    version: int
    gone: bool = False


@dataclass(frozen=True)
class RecordVersion:
    """A record with its version number and how it differs from the version before.

    gone_at is when a complete fetch first showed the record had vanished.
    """

    record: Record
    version: int
    change: Change
    gone_at: datetime | None = None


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
class PdfText:
    """The text of one PDF, identified by its content; error says why there is none."""

    source: str
    sha256: str
    url: str
    pages: list[str]
    error: str | None
    extracted_at: datetime


@dataclass(frozen=True)
class PdfFacts:
    """The checked facts of one PDF; asked lists the ones a model answered.

    method identifies the rules, prompt and model, so changed ones are read again.
    """

    source: str
    sha256: str
    url: str
    facts: dict[str, Fact]
    problems: tuple[FieldProblem, ...]
    asked: tuple[str, ...]
    model: str | None
    method: str
    read_at: datetime


@dataclass(frozen=True)
class HistoryEntry:
    """One entry of a record's history: what changed, and which run noticed."""

    key: dict[str, str]
    version: int
    change: Change
    run_id: str
    recorded_at: datetime


class RecordStore(Protocol):
    """Where records and quarantined items are written."""

    def load_current(self, source: str) -> Mapping[Identity, StoredRecord]:
        """The current version of every record of the source."""
        ...

    def save_versions(
        self, versions: Sequence[RecordVersion], run_id: str, recorded_at: datetime
    ) -> None:
        """Add a history entry for each difference and make every record current."""
        ...

    def save_quarantined(self, items: Sequence[QuarantinedRecord]) -> None:
        """Insert or update quarantined items by source, page content and position."""
        ...

    def save_pdf_texts(self, texts: Sequence[PdfText]) -> None:
        """Insert or update PDF texts by source and content."""
        ...


class FactStore(Protocol):
    """Where PDF texts are read from and their facts are written."""

    def load_pdf_texts(self, source: str) -> Iterable[PdfText]:
        """Every PDF text of the source, one at a time."""
        ...

    def load_pdf_facts(self, source: str, method: str) -> list[PdfFacts]:
        """The facts of the source that were read with this method."""
        ...

    def save_pdf_facts(self, facts: PdfFacts) -> None:
        """Insert or replace the facts of one PDF."""
        ...
