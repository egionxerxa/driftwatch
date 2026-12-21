"""MongoDB implementation of the record and state stores."""

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from types import TracebackType
from typing import Any, Self

from bson.decimal128 import Decimal128
from pymongo import ASCENDING, MongoClient, UpdateOne
from pymongo.collection import Collection
from pymongo.database import Database
from pymongo.errors import PyMongoError
from pymongo.results import BulkWriteResult

from driftwatch.errors import StorageError
from driftwatch.extract.validate import Value
from driftwatch.store.records import QuarantinedRecord, Record, SaveCounts
from driftwatch.store.state import Validators

Document = dict[str, Any]

CONNECT_TIMEOUT_MS = 5000
INDEXES = {
    "records": ("source", "key"),
    "quarantine": ("source", "url", "raw_sha256", "position"),
    "fetch_state": ("source", "url"),
}


class MongoStore:
    """Records, quarantine and fetch state in one MongoDB database."""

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

    def save_records(self, records: Sequence[Record]) -> SaveCounts:
        operations = [
            UpdateOne(
                {"source": record.source, "key": record.key},
                {
                    "$set": {
                        "url": record.url,
                        "values": {k: to_bson(v) for k, v in record.values.items()},
                        "raw_sha256": record.raw_sha256,
                        "fetched_at": record.fetched_at,
                        "extracted_at": record.extracted_at,
                    },
                    "$setOnInsert": {"first_seen_at": record.fetched_at},
                },
                upsert=True,
            )
            for record in records
        ]
        if not operations:
            return SaveCounts()
        result = self._write("records", operations)
        return SaveCounts(new=result.upserted_count, seen_before=result.matched_count)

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


def to_bson(value: Value | None) -> Any:
    """Decimals keep their exact digits as Decimal128; dates become midnight UTC."""
    if isinstance(value, Decimal):
        return Decimal128(value)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    return value
