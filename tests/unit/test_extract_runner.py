"""Tests for a full extraction run: raw pages in, records and quarantine out."""

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from driftwatch.config import SourceConfig
from driftwatch.errors import ConfigError
from driftwatch.extract.runner import run_extract
from driftwatch.extract.validate import Problem
from driftwatch.store.blobs import LocalBlobStore, RawIndex, save_raw
from driftwatch.track.diff import ChangeKind, FieldChange
from tests.fakes import InMemoryStore

PRODUCTS = (Path(__file__).parents[1] / "fixtures" / "html" / "products.html").read_bytes()
SHOP = "https://shop.example"
FETCHED = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)

FIELDS = {
    "url": {"selector": "h3 a", "attr": "href", "type": "url"},
    "title": {"selector": "h3 a", "attr": "title"},
    "price": {"selector": ".price", "type": "decimal", "min": 0},
}


def make_config(*urls: str, extract: dict[str, Any] | None = None) -> SourceConfig:
    return SourceConfig.model_validate(
        {
            "name": "demo",
            "user_agent": "TestBot/1.0",
            "urls": list(urls),
            "extract": {
                "item_selector": "article.product",
                "key": ["url"],
                "fields": FIELDS,
                "max_quarantine_ratio": 0.5,
                **(extract or {}),
            },
        }
    )


def store_page(
    data_dir: Path,
    url: str,
    body: bytes = PRODUCTS,
    content_type: str = "text/html",
    final_url: str | None = None,
    fetched_at: datetime = FETCHED,
) -> None:
    document, _ = save_raw(
        LocalBlobStore(data_dir), "demo", url, body, content_type, fetched_at, final_url=final_url
    )
    RawIndex(data_dir, "demo").append(document)


@pytest.fixture
def store() -> InMemoryStore:
    return InMemoryStore()


def test_fixture_page_gives_records_and_quarantine(tmp_path: Path, store: InMemoryStore) -> None:
    url = f"{SHOP}/catalogue/index.html"
    store_page(tmp_path, url)
    summary = run_extract(make_config(url), tmp_path, store, now=NOW)

    assert (summary.pages, summary.changes[ChangeKind.NEW], summary.quarantined) == (1, 2, 1)
    assert summary.succeeded is True
    record = next(r for r in store.records.values() if r.values["title"] == "A Light in the Attic")
    assert record.key == {"url": f"{SHOP}/catalogue/a-light-in-the-attic_1000/index.html"}
    assert record.values["price"] == Decimal("51.77")
    assert (record.fetched_at, record.extracted_at) == (FETCHED, NOW)
    [quarantined] = store.quarantine.values()
    assert quarantined.position == 2
    assert quarantined.problems[0].problem is Problem.AMBIGUOUS


def test_quarantine_above_the_limit_fails_the_run(tmp_path: Path, store: InMemoryStore) -> None:
    url = f"{SHOP}/catalogue/index.html"
    store_page(tmp_path, url)
    summary = run_extract(make_config(url, extract={"max_quarantine_ratio": 0.1}), tmp_path, store)
    assert summary.quarantine_ratio == pytest.approx(1 / 3)
    assert summary.over_quarantine_limit is True
    assert summary.succeeded is False


def test_second_run_sees_the_same_records_again(tmp_path: Path, store: InMemoryStore) -> None:
    url = f"{SHOP}/catalogue/index.html"
    store_page(tmp_path, url)
    run_extract(make_config(url), tmp_path, store)
    summary = run_extract(make_config(url), tmp_path, store)
    assert summary.changes == {ChangeKind.UNCHANGED: 2}
    assert len(store.records) == 2
    assert len(store.quarantine) == 1


def test_latest_raw_copy_is_used(tmp_path: Path, store: InMemoryStore) -> None:
    url = f"{SHOP}/catalogue/index.html"
    store_page(tmp_path, url)
    newer = PRODUCTS.replace(b"\xc2\xa351.77", b"\xc2\xa349.99")
    store_page(tmp_path, url, body=newer, fetched_at=NOW)
    run_extract(make_config(url), tmp_path, store)
    prices = {r.values["price"] for r in store.records.values()}
    assert prices == {Decimal("49.99"), Decimal("53.74")}


def test_links_resolve_against_the_final_url(tmp_path: Path, store: InMemoryStore) -> None:
    body = PRODUCTS.replace(b'<base href="/catalogue/">', b"")
    store_page(tmp_path, f"{SHOP}/old", body=body, final_url=f"{SHOP}/new/list.html")
    run_extract(make_config(f"{SHOP}/old"), tmp_path, store)
    keys = sorted(r.key["url"] for r in store.records.values())
    assert keys[0] == f"{SHOP}/new/a-light-in-the-attic_1000/index.html"


def test_url_without_raw_copy_is_counted_but_not_a_failure(
    tmp_path: Path, store: InMemoryStore
) -> None:
    url = f"{SHOP}/catalogue/index.html"
    store_page(tmp_path, url)
    summary = run_extract(make_config(url, f"{SHOP}/never-fetched"), tmp_path, store)
    assert (summary.pages, summary.missing_raw) == (1, 1)
    assert summary.succeeded is True


def test_identical_duplicates_are_merged_into_the_newest_copy(
    tmp_path: Path, store: InMemoryStore
) -> None:
    first, second = f"{SHOP}/catalogue/page-1.html", f"{SHOP}/catalogue/page-2.html"
    store_page(tmp_path, first)
    store_page(tmp_path, second, fetched_at=NOW)
    summary = run_extract(make_config(first, second), tmp_path, store)
    assert (summary.records, summary.duplicates_merged) == (2, 2)
    assert {(r.url, r.fetched_at) for r in store.records.values()} == {(second, NOW)}
    problems = [item.problems[0].problem for item in store.quarantine.values()]
    assert problems == [Problem.AMBIGUOUS, Problem.AMBIGUOUS]


def test_duplicates_that_disagree_are_all_quarantined(tmp_path: Path, store: InMemoryStore) -> None:
    first, second = f"{SHOP}/catalogue/page-1.html", f"{SHOP}/catalogue/page-2.html"
    store_page(tmp_path, first)
    store_page(tmp_path, second, body=PRODUCTS.replace(b"51.77", b"49.99"))
    summary = run_extract(make_config(first, second), tmp_path, store)
    assert (summary.records, summary.duplicates_merged, summary.quarantined) == (1, 1, 4)
    conflicts = [
        item.problems[0]
        for item in store.quarantine.values()
        if item.problems[0].problem is Problem.DUPLICATE_KEY
    ]
    assert len(conflicts) == 2
    assert "appears 2 times with different values" in conflicts[0].detail


def test_non_html_page_fails(tmp_path: Path, store: InMemoryStore) -> None:
    url = f"{SHOP}/feed.json"
    store_page(tmp_path, url, body=b"{}", content_type="application/json")
    summary = run_extract(make_config(url), tmp_path, store)
    assert summary.failed_pages == [(url, "content type 'application/json' is not HTML")]
    assert summary.succeeded is False


JOBS = b"""{"jobs": [
  {"id": 1, "title": "Engineer", "company": {"name": "Acme"}, "time": 1797595271},
  {"id": 2, "title": "Designer", "company": "Acme", "time": 1797595271}
]}"""
JSON_EXTRACT = {
    "item_selector": None,
    "item_path": "$.jobs[*]",
    "key": ["id"],
    "fields": {
        "id": {"path": "id", "type": "int"},
        "title": {"path": "title"},
        "company": {"path": "company.name", "required": False},
        "posted": {"path": "time", "type": "date", "date_format": "unix"},
    },
}


@pytest.mark.parametrize("content_type", ["application/json; charset=utf-8", "application/ld+json"])
def test_json_page_gives_records_and_quarantine(
    tmp_path: Path, store: InMemoryStore, content_type: str
) -> None:
    url = f"{SHOP}/jobs.json"
    store_page(tmp_path, url, body=JOBS, content_type=content_type)
    summary = run_extract(make_config(url, extract=JSON_EXTRACT), tmp_path, store)

    assert summary.succeeded
    [record] = store.records.values()
    assert record.key == {"id": "1"}
    assert record.values == {
        "id": 1,
        "title": "Engineer",
        "company": "Acme",
        "posted": date(2026, 12, 18),
    }
    [quarantined] = store.quarantine.values()
    [problem] = quarantined.problems
    assert (problem.field, problem.problem) == ("company", Problem.INVALID)
    assert problem.detail == "expected an object with 'name', found text or a number"


def test_html_page_fails_for_a_json_source(tmp_path: Path, store: InMemoryStore) -> None:
    url = f"{SHOP}/jobs.json"
    store_page(tmp_path, url)
    summary = run_extract(make_config(url, extract=JSON_EXTRACT), tmp_path, store)
    assert summary.failed_pages == [(url, "content type 'text/html' is not JSON")]


def test_empty_json_list_is_drift(tmp_path: Path, store: InMemoryStore) -> None:
    url = f"{SHOP}/jobs.json"
    store_page(tmp_path, url, body=b'{"jobs": []}', content_type="application/json")
    summary = run_extract(make_config(url, extract=JSON_EXTRACT), tmp_path, store)
    assert summary.drift == [(url, "item_path '$.jobs[*]' matched nothing")]


def test_undecodable_page_fails_without_stopping_the_run(
    tmp_path: Path, store: InMemoryStore
) -> None:
    bad, good = f"{SHOP}/bad", f"{SHOP}/catalogue/index.html"
    store_page(tmp_path, bad, body="café".encode("cp1252"), content_type="text/html")
    store_page(tmp_path, good)
    summary = run_extract(make_config(bad, good), tmp_path, store)
    [(url, reason)] = summary.failed_pages
    assert url == bad
    assert "not valid utf-8" in reason
    assert summary.changes[ChangeKind.NEW] == 2


def test_drift_fails_the_run(tmp_path: Path, store: InMemoryStore) -> None:
    url = f"{SHOP}/catalogue/index.html"
    store_page(tmp_path, url)
    summary = run_extract(make_config(url, extract={"item_selector": "div.card"}), tmp_path, store)
    assert summary.drift == [(url, "item_selector 'div.card' matched nothing")]
    assert summary.succeeded is False


def test_source_without_extract_block_is_a_config_error(
    tmp_path: Path, store: InMemoryStore
) -> None:
    config = SourceConfig.model_validate(
        {"name": "demo", "user_agent": "TestBot/1.0", "urls": [f"{SHOP}/"]}
    )
    with pytest.raises(ConfigError, match="no extract block"):
        run_extract(config, tmp_path, store)


def test_a_changed_price_adds_a_version(tmp_path: Path, store: InMemoryStore) -> None:
    url = f"{SHOP}/catalogue/index.html"
    store_page(tmp_path, url)
    run_extract(make_config(url), tmp_path, store)
    store_page(tmp_path, url, body=PRODUCTS.replace(b"51.77", b"49.99"), fetched_at=NOW)
    summary = run_extract(make_config(url), tmp_path, store)

    assert summary.changes == {ChangeKind.CHANGED: 1, ChangeKind.UNCHANGED: 1}
    [first, second] = next(v for v in store.versions.values() if len(v) == 2)
    assert (first.version, second.version) == (1, 2)
    assert second.change.fields == (FieldChange("price", Decimal("51.77"), Decimal("49.99")),)


def test_reading_another_field_is_a_config_change(tmp_path: Path, store: InMemoryStore) -> None:
    url = f"{SHOP}/catalogue/index.html"
    store_page(tmp_path, url)
    run_extract(make_config(url), tmp_path, store)
    fields = {**FIELDS, "sku": {"attr": "data-sku"}}
    summary = run_extract(make_config(url, extract={"fields": fields}), tmp_path, store)
    assert summary.changes == {ChangeKind.CONFIG: 2}
