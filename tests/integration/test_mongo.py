"""MongoStore against a real MongoDB; skipped unless DRIFTWATCH_TEST_MONGO_URI is set."""

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from bson.decimal128 import Decimal128

from driftwatch.errors import StorageError
from driftwatch.extract.validate import FieldProblem, Problem
from driftwatch.store.mongo import MongoStore
from driftwatch.store.records import QuarantinedRecord, Record
from driftwatch.store.state import Validators

MONGO_URI = os.environ.get("DRIFTWATCH_TEST_MONGO_URI")

pytestmark = pytest.mark.skipif(MONGO_URI is None, reason="DRIFTWATCH_TEST_MONGO_URI not set")

T1 = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
T2 = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
SHA = "a" * 64


@pytest.fixture
def store() -> Iterator[MongoStore]:
    assert MONGO_URI is not None
    db_name = f"driftwatch_test_{uuid.uuid4().hex[:12]}"
    with MongoStore.connect(MONGO_URI, db_name) as mongo:
        yield mongo
        mongo.collection("records").database.client.drop_database(db_name)


def record(price: str, at: datetime = T1) -> Record:
    return Record(
        source="demo",
        key={"url": "https://shop.example/a"},
        url="https://shop.example/",
        values={"price": Decimal(price), "published": date(2026, 1, 2), "stock": None},
        raw_sha256=SHA,
        fetched_at=at,
        extracted_at=at,
    )


def test_records_are_upserted_by_source_and_key(store: MongoStore) -> None:
    assert store.save_records([record("51.77")]).new == 1
    counts = store.save_records([record("49.99", at=T2)])
    assert (counts.new, counts.seen_before) == (0, 1)
    [doc] = store.collection("records").find()
    assert doc["values"]["price"] == Decimal128("49.99")
    assert doc["first_seen_at"] == T1
    assert doc["fetched_at"] == T2


def test_values_keep_exact_decimals_and_dates(store: MongoStore) -> None:
    store.save_records([record("0.10")])
    [doc] = store.collection("records").find()
    assert doc["values"]["price"].to_decimal() == Decimal("0.10")
    assert str(doc["values"]["price"]) == "0.10"
    assert doc["values"]["published"] == datetime(2026, 1, 2, tzinfo=UTC)
    assert doc["values"]["stock"] is None


def test_quarantine_is_idempotent(store: MongoStore) -> None:
    item = QuarantinedRecord(
        source="demo",
        url="https://shop.example/",
        position=2,
        raw={"price": ["£50.10", "£45.00"]},
        problems=(FieldProblem("price", Problem.AMBIGUOUS, "2 values found"),),
        raw_sha256=SHA,
        quarantined_at=T1,
    )
    store.save_quarantined([item])
    store.save_quarantined([item])
    [doc] = store.collection("quarantine").find()
    assert doc["problems"] == [
        {"field": "price", "problem": "ambiguous", "detail": "2 values found"}
    ]


def test_validators_round_trip_per_source(store: MongoStore) -> None:
    v1 = Validators(etag='"v1"', blob_key="raw/demo/aa/x.html")
    store.save_validators("demo", {"https://a.com/": v1})
    store.save_validators("other", {"https://a.com/": Validators(etag='"x"')})
    store.save_validators("demo", {"https://a.com/": v1.model_copy(update={"etag": '"v2"'})})
    loaded = store.load_validators("demo")
    assert loaded == {"https://a.com/": v1.model_copy(update={"etag": '"v2"'})}


def test_empty_writes_are_fine(store: MongoStore) -> None:
    assert store.save_records([]).new == 0
    store.save_quarantined([])
    store.save_validators("demo", {})


def test_unreachable_server_is_a_storage_error() -> None:
    with pytest.raises(StorageError, match="could not connect to MongoDB"):
        MongoStore.connect("mongodb://127.0.0.1:1/?serverSelectionTimeoutMS=200", "x")
