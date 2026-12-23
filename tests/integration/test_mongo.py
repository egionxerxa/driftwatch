"""MongoStore against a real MongoDB; skipped unless DRIFTWATCH_TEST_MONGO_URI is set."""

import os
import uuid
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from bson.decimal128 import Decimal128

from driftwatch.errors import StorageError
from driftwatch.extract.summary import ExtractSummary
from driftwatch.extract.validate import FieldProblem, Problem
from driftwatch.facts.grounding import Fact
from driftwatch.facts.summary import FactsSummary
from driftwatch.fetch.summary import FetchSummary
from driftwatch.models import FetchOutcome
from driftwatch.report import RunReport
from driftwatch.store.mongo import MongoStore
from driftwatch.store.records import PdfFacts, PdfText, QuarantinedRecord, Record, RecordVersion
from driftwatch.store.state import Validators
from driftwatch.track.diff import Change, ChangeKind, FieldChange
from driftwatch.track.versions import gone_versions, next_version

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
        config_hash="config-1",
        raw_sha256=SHA,
        fetched_at=at,
        extracted_at=at,
    )


def save(store: MongoStore, new: Record) -> RecordVersion:
    version = next_version(new, store.load_current(new.source).get(new.identity))
    store.save_versions([version], f"run-{version.version}", new.extracted_at)
    return version


def test_a_change_updates_the_record_and_adds_history(store: MongoStore) -> None:
    save(store, record("51.77"))
    save(store, record("49.99", at=T2))
    [current] = store.collection("records").find()
    assert current["values"]["price"] == Decimal128("49.99")
    assert current["version"] == 2
    assert (current["first_seen_at"], current["fetched_at"]) == (T1, T2)

    first, second = store.collection("record_versions").find().sort("version")
    assert (first["version"], first["kind"], first["changes"]) == (1, "new", [])
    assert (second["version"], second["kind"]) == (2, "changed")
    assert second["changes"] == [
        {"field": "price", "old": Decimal128("51.77"), "new": Decimal128("49.99")}
    ]


def test_an_unchanged_record_is_refreshed_without_history(store: MongoStore) -> None:
    save(store, record("51.77"))
    assert save(store, record("51.77", at=T2)).change.kind is ChangeKind.UNCHANGED
    [current] = store.collection("records").find()
    assert (current["version"], current["fetched_at"]) == (1, T2)
    assert store.collection("record_versions").count_documents({}) == 1


def test_values_survive_a_round_trip(store: MongoStore) -> None:
    save(store, record("0.10"))
    [doc] = store.collection("records").find()
    assert str(doc["values"]["price"]) == "0.10"
    assert doc["values"]["published"] == datetime(2026, 1, 2, tzinfo=UTC)
    [stored] = store.load_current("demo").values()
    assert (stored.record, stored.gone) == (record("0.10"), False)
    assert store.load_current("other") == {}


def test_gone_records_are_kept_and_can_return(store: MongoStore) -> None:
    save(store, record("51.77"))
    store.save_versions(gone_versions(store.load_current("demo").values(), T2), "run-2", T2)
    [current] = store.collection("records").find()
    assert (current["version"], current["gone_at"], current["fetched_at"]) == (2, T2, T1)

    assert save(store, record("51.77", at=T2)).change.kind is ChangeKind.RETURNED
    [current] = store.collection("records").find()
    assert (current["version"], current["gone_at"]) == (3, None)
    kinds = [doc["kind"] for doc in store.collection("record_versions").find().sort("version")]
    assert kinds == ["new", "gone", "returned"]


def test_history_is_loaded_newest_first(store: MongoStore) -> None:
    save(store, record("51.77"))
    save(store, record("49.99", at=T2))
    newest, oldest = store.load_history("demo", 10)
    assert (newest.version, newest.run_id, newest.recorded_at) == (2, "run-2", T2)
    assert newest.change == Change(
        ChangeKind.CHANGED, (FieldChange("price", Decimal("51.77"), Decimal("49.99")),)
    )
    assert oldest.change == Change(ChangeKind.NEW)
    assert store.load_history("demo", 1) == [newest]
    assert store.load_history("other", 10) == []


def test_reports_are_saved_and_loaded_newest_first(store: MongoStore) -> None:
    fetched = FetchSummary("demo", Counter({FetchOutcome.OK: 1}), stored_new=1)
    extracted = ExtractSummary("demo", 0.1, pages=1, changes=Counter({ChangeKind.NEW: 3}))
    first = RunReport("run-1", "demo", "fetch", T1, T1, fetched)
    second = RunReport("run-2", "demo", "run", T2, T2, fetched, extracted)
    for report in (first, second):
        store.save_report(report)
    assert store.load_reports("demo", 10) == [second, first]
    assert store.load_reports("demo", 1) == [second]


def test_history_written_before_a_crash_is_reused(store: MongoStore) -> None:
    save(store, record("51.77"))
    before_crash = store.collection("records").find_one({})
    assert before_crash is not None
    save(store, record("49.99", at=T2))
    store.collection("records").replace_one({}, before_crash)

    assert save(store, record("49.99", at=T2)).version == 2
    assert store.collection("record_versions").count_documents({}) == 2


def test_records_from_before_versioning_become_version_1(store: MongoStore) -> None:
    store.collection("records").insert_one(
        {"source": "demo", "key": record("1").key, "values": {}, "first_seen_at": T1}
    )
    assert save(store, record("51.77", at=T2)).version == 1
    [current] = store.collection("records").find()
    assert (current["version"], current["first_seen_at"]) == (1, T1)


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
    store.save_versions([], "run-1", T1)
    store.save_quarantined([])
    store.save_validators("demo", {})


def test_unreachable_server_is_a_storage_error() -> None:
    with pytest.raises(StorageError, match="could not connect to MongoDB"):
        MongoStore.connect("mongodb://127.0.0.1:1/?serverSelectionTimeoutMS=200", "x")


def test_pdf_text_is_stored_once_per_content(store: MongoStore) -> None:
    broken = PdfText("demo", SHA, "https://shop.example/a.pdf", [], "PDF is encrypted", T1)
    fixed = PdfText("demo", SHA, "https://shop.example/a.pdf", ["one", ""], None, T2)
    store.save_pdf_texts([broken])
    store.save_pdf_texts([fixed])
    [doc] = store.collection("pdf_texts").find()
    assert (doc["pages"], doc["error"], doc["extracted_at"]) == (["one", ""], None, T2)


def test_pdf_texts_and_facts_round_trip(store: MongoStore) -> None:
    texts = [
        PdfText("demo", "b" * 64, "https://x/b", ["one", "two"], None, T1),
        PdfText("demo", "a" * 64, "https://x/a", [], "scan", T1),
        PdfText("other", "c" * 64, "https://x/c", ["x"], None, T1),
    ]
    store.save_pdf_texts(texts)
    assert list(store.load_pdf_texts("demo")) == [texts[1], texts[0]]

    facts = PdfFacts(
        source="demo",
        sha256="b" * 64,
        url="https://x/b",
        facts={"adopted": Fact(date(2026, 11, 10), "Adopted on", 1), "group": Fact(None)},
        problems=(FieldProblem("number", Problem.QUOTE_NOT_FOUND, "why"),),
        asked=("group", "number"),
        model="m",
        method="one",
        read_at=T1,
    )
    store.save_pdf_facts(facts)
    store.save_pdf_facts(facts)
    assert store.load_pdf_facts("demo", "one") == [facts]
    assert store.load_pdf_facts("demo", "two") == []


def test_facts_report_round_trips_and_older_reports_still_load(store: MongoStore) -> None:
    summary = FactsSummary("demo", "m", 2, 1, 1, 3, 0, [("https://x", "number", "why")])
    store.save_report(RunReport("r1", "demo", "facts", T1, T2, facts=summary))
    assert store.load_reports("demo", 1)[0].facts == summary
    store.collection("runs").update_one({"run_id": "r1"}, {"$unset": {"facts": ""}})
    assert store.load_reports("demo", 1)[0].facts is None
