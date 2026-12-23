"""Test doubles shared by several test modules."""

import asyncio
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from types import TracebackType

from driftwatch.report import RunReport
from driftwatch.store.records import (
    HistoryEntry,
    Identity,
    PdfFacts,
    PdfText,
    QuarantinedRecord,
    Record,
    RecordVersion,
    StoredRecord,
)
from driftwatch.store.state import Validators
from driftwatch.track.diff import ChangeKind


class FakeClock:
    """A clock that only moves when the code under test sleeps."""

    def __init__(self, start: float = 100.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        """Advance time instantly, but still yield so other tasks get to run."""
        self.sleeps.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


class InMemoryStore:
    """Records, quarantine and fetch state in dicts, with the same keys MongoStore uses."""

    def __init__(self) -> None:
        self.records: dict[tuple[str, Identity], Record] = {}
        self.versions: dict[tuple[str, Identity], list[RecordVersion]] = {}
        self.history: list[HistoryEntry] = []
        self.reports: list[RunReport] = []
        self.quarantine: dict[tuple[str, str, str, int], QuarantinedRecord] = {}
        self.pdf_texts: dict[tuple[str, str], PdfText] = {}
        self.pdf_facts: dict[tuple[str, str], PdfFacts] = {}
        self.validators: dict[str, dict[str, Validators]] = {}
        self.closed = False

    def load_current(self, source: str) -> dict[Identity, StoredRecord]:
        return {
            identity: StoredRecord(
                self.records[(name, identity)],
                versions[-1].version,
                gone=versions[-1].change.kind is ChangeKind.GONE,
            )
            for (name, identity), versions in self.versions.items()
            if name == source
        }

    def save_versions(
        self, versions: Sequence[RecordVersion], run_id: str, recorded_at: datetime
    ) -> None:
        for version in versions:
            key = (version.record.source, version.record.identity)
            self.records[key] = version.record
            if version.change.kind is not ChangeKind.UNCHANGED:
                self.versions.setdefault(key, []).append(version)
                self.history.append(
                    HistoryEntry(
                        version.record.key, version.version, version.change, run_id, recorded_at
                    )
                )

    def load_history(self, source: str, limit: int) -> list[HistoryEntry]:
        return self.history[::-1][:limit]

    def save_report(self, report: RunReport) -> None:
        self.reports.append(report)

    def load_reports(self, source: str, limit: int) -> list[RunReport]:
        return self.reports[::-1][:limit]

    def save_quarantined(self, items: Sequence[QuarantinedRecord]) -> None:
        for item in items:
            self.quarantine[(item.source, item.url, item.raw_sha256, item.position)] = item

    def save_pdf_texts(self, texts: Sequence[PdfText]) -> None:
        for text in texts:
            self.pdf_texts[(text.source, text.sha256)] = text

    def load_pdf_texts(self, source: str) -> Iterable[PdfText]:
        return [text for (name, _), text in self.pdf_texts.items() if name == source]

    def load_pdf_facts(self, source: str, method: str) -> list[PdfFacts]:
        found = self.pdf_facts.values()
        return [facts for facts in found if (facts.source, facts.method) == (source, method)]

    def save_pdf_facts(self, facts: PdfFacts) -> None:
        self.pdf_facts[(facts.source, facts.sha256)] = facts

    def load_validators(self, source: str) -> dict[str, Validators]:
        return dict(self.validators.get(source, {}))

    def save_validators(self, source: str, validators: Mapping[str, Validators]) -> None:
        self.validators.setdefault(source, {}).update(validators)

    def __enter__(self) -> "InMemoryStore":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.closed = True
