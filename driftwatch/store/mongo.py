"""MongoDB implementation of the record and state stores."""

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from types import TracebackType
from typing import Any, Self, cast

from bson.decimal128 import Decimal128
from pymongo import ASCENDING, MongoClient, UpdateOne
from pymongo.collection import Collection
from pymongo.database import Database
from pymongo.errors import PyMongoError
from pymongo.results import BulkWriteResult

from driftwatch.errors import StorageError
from driftwatch.extract.validate import Value
from driftwatch.store.records import (
    Identity,
    QuarantinedRecord,
    Record,
    RecordVersion,
    StoredRecord,
)
from driftwatch.store.state import Validators
from driftwatch.track.diff import Change, ChangeKind

Document = dict[str, Any]

CONNECT_TIMEOUT_MS = 5000
INDEXES = {
    "records": ("source", "key"),
    "record_versions": ("source", "key", "version"),
    "quarantine": ("source", "url", "raw_sha256", "position"),
    "fetch_state": ("source", "url"),
}


class MongoStore:
    """Records, versions, quarantine and fetch state in one MongoDB database."""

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
                record=_to_record(doc),
                version=doc["version"],
                gone=doc.get("gone_at") is not None,
            )
            for doc in documents
        }

    def save_versions(self, versions: Sequence[RecordVersion]) -> None:
        """History goes first: after a crash in between, the next run writes the same version."""
        history = [
            UpdateOne(
                {"source": v.record.source, "key": v.record.key, "version": v.version},
                {"$set": {**_version_fields(v), **_change_fields(v.change)}},
                upsert=True,
            )
            for v in versions
            if v.change.kind is not ChangeKind.UNCHANGED
        ]
        current = [
            UpdateOne(
                {"source": v.record.source, "key": v.record.key},
                {
                    "$set": {**_version_fields(v), "version": v.version},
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
                        "problems": [
                            {"field": p.field, "problem": str(p.problem), "detail": p.detail}
                            for p in item.problems
                        ],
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


def _version_fields(version: RecordVersion) -> Document:
    """The fields a current record and a history entry have in common."""
    record = version.record
    return {
        "url": record.url,
        "values": {name: to_bson(value) for name, value in record.values.items()},
        "config_hash": record.config_hash,
        "raw_sha256": record.raw_sha256,
        "fetched_at": record.fetched_at,
        "extracted_at": record.extracted_at,
        "gone_at": version.gone_at,
    }


def _to_record(doc: Document) -> Record:
    """Rebuild a record from its document in the records collection."""
    return Record(
        source=doc["source"],
        key=doc["key"],
        url=doc["url"],
        values={name: from_bson(value) for name, value in doc["values"].items()},
        config_hash=doc["config_hash"],
        raw_sha256=doc["raw_sha256"],
        fetched_at=doc["fetched_at"],
        extracted_at=doc["extracted_at"],
    )


def _change_fields(change: Change) -> Document:
    """Why a history entry exists, with old and new values per field."""
    return {
        "kind": str(change.kind),
        "changes": [
            {"field": c.field, "old": to_bson(c.old), "new": to_bson(c.new)} for c in change.fields
        ],
    }


def to_bson(value: Value | None) -> Any:
    """Decimals keep their exact digits as Decimal128; dates become midnight UTC."""
    if isinstance(value, Decimal):
        return Decimal128(value)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    return value


def from_bson(value: Any) -> Value | None:
    """The reverse of to_bson, so stored and extracted values compare equal."""
    if isinstance(value, Decimal128):
        return value.to_decimal()
    if isinstance(value, datetime):
        return value.date()
    return cast(Value | None, value)
