"""MongoDB implementation of the record, report and state stores."""

from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime
from types import TracebackType
from typing import Self

from pymongo import ASCENDING, DESCENDING, MongoClient, UpdateOne
from pymongo.collection import Collection
from pymongo.database import Database
from pymongo.errors import PyMongoError
from pymongo.results import BulkWriteResult

from driftwatch.errors import StorageError
from driftwatch.report import RunReport
from driftwatch.store.documents import (
    Document,
    change_fields,
    pdf_facts_fields,
    problem_fields,
    report_fields,
    to_history_entry,
    to_pdf_facts,
    to_pdf_text,
    to_record,
    to_report,
    version_fields,
)
from driftwatch.store.records import (
    HistoryEntry,
    Identity,
    PdfFacts,
    PdfText,
    QuarantinedRecord,
    RecordVersion,
    StoredRecord,
)
from driftwatch.store.state import Validators
from driftwatch.track.diff import ChangeKind

CONNECT_TIMEOUT_MS = 5000
INDEXES = {
    "records": ("source", "key"),
    "record_versions": ("source", "key", "version"),
    "quarantine": ("source", "url", "raw_sha256", "position"),
    "pdf_texts": ("source", "sha256"),
    "pdf_facts": ("source", "sha256"),
    "fetch_state": ("source", "url"),
    "runs": ("run_id",),
}


class MongoStore:
    """Records, history, quarantine, PDF texts, facts, fetch state and reports in one database."""

    def __init__(self, client: MongoClient[Document], db_name: str) -> None:
        self._client = client
        self._db: Database[Document] = client[db_name]

    @classmethod
    def connect(cls, uri: str, db_name: str) -> Self:
        """Connect, check the server answers and make sure the indexes exist."""
        client: MongoClient[Document] = MongoClient(
            uri, serverSelectionTimeoutMS=CONNECT_TIMEOUT_MS, tz_aware=True
        )
        store = cls(client, db_name)
        try:
            client.admin.command("ping")
            store.ensure_indexes()
        except PyMongoError as exc:
            client.close()
            raise StorageError(f"could not connect to MongoDB: {exc}") from exc
        return store

    def ensure_indexes(self) -> None:
        """Unique indexes are what make every write an idempotent upsert."""
        for name, fields in INDEXES.items():
            self._db[name].create_index([(field, ASCENDING) for field in fields], unique=True)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def load_current(self, source: str) -> dict[Identity, StoredRecord]:
        """Records saved before versioning have no version and are treated as not stored."""
        query = {"source": source, "version": {"$exists": True}}
        try:
            documents = list(self._db["records"].find(query))
        except PyMongoError as exc:
            raise StorageError(f"could not read records for {source}: {exc}") from exc
        return {
            tuple(doc["key"].items()): StoredRecord(
                record=to_record(doc),
                version=doc["version"],
                gone=doc.get("gone_at") is not None,
            )
            for doc in documents
        }

    def save_versions(
        self, versions: Sequence[RecordVersion], run_id: str, recorded_at: datetime
    ) -> None:
        """History goes first: after a crash in between, the next run writes the same version."""
        noticed = {"run_id": run_id, "recorded_at": recorded_at}
        history = [
            UpdateOne(
                {"source": v.record.source, "key": v.record.key, "version": v.version},
                {"$set": {**version_fields(v), **change_fields(v.change), **noticed}},
                upsert=True,
            )
            for v in versions
            if v.change.kind is not ChangeKind.UNCHANGED
        ]
        current = [
            UpdateOne(
                {"source": v.record.source, "key": v.record.key},
                {
                    "$set": {**version_fields(v), "version": v.version},
                    "$setOnInsert": {"first_seen_at": v.record.fetched_at},
                },
                upsert=True,
            )
            for v in versions
        ]
        if history:
            self._write("record_versions", history)
        if current:
            self._write("records", current)

    def load_history(self, source: str, limit: int) -> list[HistoryEntry]:
        """The most recent history entries of a source, newest first."""
        order = [("recorded_at", DESCENDING), ("key", ASCENDING), ("version", DESCENDING)]
        try:
            cursor = self._db["record_versions"].find({"source": source}).sort(order).limit(limit)
            return [to_history_entry(doc) for doc in cursor]
        except PyMongoError as exc:
            raise StorageError(f"could not read history for {source}: {exc}") from exc

    def save_report(self, report: RunReport) -> None:
        update = {"$set": report_fields(report)}
        self._write("runs", [UpdateOne({"run_id": report.run_id}, update, upsert=True)])

    def load_reports(self, source: str, limit: int) -> list[RunReport]:
        """The most recent run reports of a source, newest first."""
        try:
            cursor = self._db["runs"].find({"source": source})
            return [to_report(doc) for doc in cursor.sort("started_at", DESCENDING).limit(limit)]
        except PyMongoError as exc:
            raise StorageError(f"could not read run reports for {source}: {exc}") from exc

    def save_quarantined(self, items: Sequence[QuarantinedRecord]) -> None:
        operations = [
            UpdateOne(
                {
                    "source": item.source,
                    "url": item.url,
                    "raw_sha256": item.raw_sha256,
                    "position": item.position,
                },
                {
                    "$set": {
                        "raw": item.raw,
                        "problems": problem_fields(item.problems),
                        "last_seen_at": item.quarantined_at,
                    },
                    "$setOnInsert": {"first_seen_at": item.quarantined_at},
                },
                upsert=True,
            )
            for item in items
        ]
        if operations:
            self._write("quarantine", operations)

    def save_pdf_texts(self, texts: Sequence[PdfText]) -> None:
        operations = [
            UpdateOne(
                {"source": text.source, "sha256": text.sha256},
                {
                    "$set": {
                        "url": text.url,
                        "pages": text.pages,
                        "error": text.error,
                        "extracted_at": text.extracted_at,
                    }
                },
                upsert=True,
            )
            for text in texts
        ]
        if operations:
            self._write("pdf_texts", operations)

    def load_pdf_texts(self, source: str) -> Iterator[PdfText]:
        """One at a time, since all texts together can be large."""
        hashes = {"source": 1, "sha256": 1, "_id": 0}
        try:
            keys = list(self._db["pdf_texts"].find({"source": source}, hashes).sort("sha256", 1))
            for key in keys:
                doc = self._db["pdf_texts"].find_one(key)
                if doc is not None:
                    yield to_pdf_text(doc)
        except PyMongoError as exc:
            raise StorageError(f"could not read PDF texts for {source}: {exc}") from exc

    def load_pdf_facts(self, source: str, method: str) -> list[PdfFacts]:
        try:
            cursor = self._db["pdf_facts"].find({"source": source, "method": method})
            return [to_pdf_facts(doc) for doc in cursor]
        except PyMongoError as exc:
            raise StorageError(f"could not read facts for {source}: {exc}") from exc

    def save_pdf_facts(self, facts: PdfFacts) -> None:
        key = {"source": facts.source, "sha256": facts.sha256}
        update = {"$set": pdf_facts_fields(facts)}
        self._write("pdf_facts", [UpdateOne(key, update, upsert=True)])

    def load_validators(self, source: str) -> dict[str, Validators]:
        try:
            documents = list(self._db["fetch_state"].find({"source": source}))
        except PyMongoError as exc:
            raise StorageError(f"could not read fetch state for {source}: {exc}") from exc
        return {
            doc["url"]: Validators(
                etag=doc.get("etag"),
                last_modified=doc.get("last_modified"),
                blob_key=doc.get("blob_key"),
            )
            for doc in documents
        }

    def save_validators(self, source: str, validators: Mapping[str, Validators]) -> None:
        operations = [
            UpdateOne(
                {"source": source, "url": url},
                {"$set": entry.model_dump()},
                upsert=True,
            )
            for url, entry in validators.items()
        ]
        if operations:
            self._write("fetch_state", operations)

    def collection(self, name: str) -> Collection[Document]:
        """Direct access for inspection and tests."""
        return self._db[name]

    def _write(self, collection: str, operations: list[UpdateOne]) -> BulkWriteResult:
        """One ordered bulk write; any failure is a StorageError naming the collection."""
        try:
            return self._db[collection].bulk_write(operations)
        except PyMongoError as exc:
            raise StorageError(f"could not write to {collection}: {exc}") from exc
