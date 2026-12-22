"""Tests for vanished records, returning records and held-back runs."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from driftwatch.config import SourceConfig
from driftwatch.extract.runner import run_extract
from driftwatch.extract.summary import ExtractSummary
from driftwatch.store.blobs import LocalBlobStore, RawIndex, save_raw
from driftwatch.track.diff import ChangeKind
from tests.fakes import InMemoryStore

PAGE_1, PAGE_2 = "https://shop.example/1", "https://shop.example/2"
START = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)
STOCK = {"a": "1", "b": "2", "c": "3", "d": "4"}


def make_config(*urls: str, **extract: Any) -> SourceConfig:
    return SourceConfig.model_validate(
        {
            "name": "demo",
            "user_agent": "TestBot/1.0",
            "urls": list(urls),
            "extract": {
                "item_selector": "li",
                "key": ["name"],
                "max_quarantine_ratio": 1,
                "fields": {
                    "name": {"selector": "b"},
                    "price": {"selector": "i", "type": "int"},
                },
                **extract,
            },
        }
    )


def page(items: dict[str, str]) -> bytes:
    rows = "".join(f"<li><b>{name}</b><i>{price}</i></li>" for name, price in items.items())
    return f"<ul>{rows}</ul>".encode()


class Shop:
    """Stores pages as fetch runs would, then extracts them."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.store = InMemoryStore()
        self.runs = 0

    def fetch(self, **pages: dict[str, str]) -> None:
        self.runs += 1
        for name, items in pages.items():
            document, _ = save_raw(
                LocalBlobStore(self.data_dir),
                "demo",
                {"one": PAGE_1, "two": PAGE_2}[name],
                page(items),
                "text/html",
                self.time,
                run_id=f"run-{self.runs}",
            )
            RawIndex(self.data_dir, "demo").append(document)

    @property
    def time(self) -> datetime:
        return START + timedelta(days=self.runs)

    def extract(self, config: SourceConfig, accept_changes: bool = False) -> ExtractSummary:
        return run_extract(config, self.data_dir, self.store, accept_changes=accept_changes)

    def history(self, name: str) -> list[ChangeKind]:
        versions = self.store.versions[("demo", (("name", name),))]
        return [version.change.kind for version in versions]


@pytest.fixture
def shop(tmp_path: Path) -> Shop:
    return Shop(tmp_path)


def without(name: str) -> dict[str, str]:
    return {key: value for key, value in STOCK.items() if key != name}


def test_vanished_record_is_gone_once_and_can_return(shop: Shop) -> None:
    config = make_config(PAGE_1)
    shop.fetch(one=STOCK)
    shop.extract(config)
    shop.fetch(one=without("d"))
    summary = shop.extract(config)
    assert summary.succeeded is True
    assert (summary.changes[ChangeKind.GONE], summary.records) == (1, 3)
    assert shop.store.versions[("demo", (("name", "d"),))][-1].gone_at == shop.time
    assert shop.extract(config).changes == {ChangeKind.UNCHANGED: 3}

    shop.fetch(one=STOCK)
    assert shop.extract(config).changes[ChangeKind.RETURNED] == 1
    assert shop.history("d") == [ChangeKind.NEW, ChangeKind.GONE, ChangeKind.RETURNED]


def test_moving_to_a_page_that_was_not_refetched_is_not_gone(shop: Shop) -> None:
    config = make_config(PAGE_1, PAGE_2)
    shop.fetch(one=STOCK, two={"e": "5"})
    shop.extract(config)
    shop.fetch(one=without("d"))
    summary = shop.extract(config)
    assert summary.changes[ChangeKind.GONE] == 0
    assert summary.unproven_absent == 1
    assert summary.unproven_reason == "the pages don't all come from one fetch run"


def test_quarantined_record_is_not_gone(shop: Shop) -> None:
    config = make_config(PAGE_1)
    shop.fetch(one=STOCK)
    shop.extract(config)
    shop.fetch(one={**STOCK, "d": "sold out"})
    summary = shop.extract(config)
    assert (summary.quarantined, summary.changes[ChangeKind.GONE]) == (1, 0)
    assert summary.unproven_absent == 0


def test_nothing_is_gone_while_an_item_cannot_be_identified(shop: Shop) -> None:
    config = make_config(PAGE_1)
    shop.fetch(one=STOCK)
    shop.extract(config)
    shop.fetch(one={**without("d"), "": "4"})
    summary = shop.extract(config)
    assert summary.unproven_absent == 1
    assert summary.unproven_reason == "1 quarantined items could not be identified"


def test_nothing_is_gone_when_a_page_drifts(shop: Shop) -> None:
    config = make_config(PAGE_1, PAGE_2)
    shop.fetch(one=STOCK, two={"e": "5"})
    shop.extract(config)
    shop.fetch(one=STOCK, two={})
    summary = shop.extract(config)
    assert summary.unproven_reason == "some pages could not be read properly"


def test_records_from_a_page_removed_from_the_config_are_left_alone(shop: Shop) -> None:
    shop.fetch(one=STOCK, two={"e": "5"})
    shop.extract(make_config(PAGE_1, PAGE_2))
    summary = shop.extract(make_config(PAGE_1))
    assert summary.changes == {ChangeKind.UNCHANGED: 4}
    assert summary.unproven_absent == 0


def test_mass_change_is_held_back_until_accepted(shop: Shop) -> None:
    config = make_config(PAGE_1)
    shop.fetch(one=STOCK)
    shop.extract(config)
    shop.fetch(one=dict.fromkeys(STOCK, "9"))
    for _ in range(2):
        summary = shop.extract(config)
        assert summary.held == ["4 of 4 records changed (100.0%), above the limit of 50.0%"]
        assert summary.succeeded is False
        assert shop.history("a") == [ChangeKind.NEW]

    summary = shop.extract(config, accept_changes=True)
    assert summary.succeeded is True
    assert shop.history("a") == [ChangeKind.NEW, ChangeKind.CHANGED]


def test_mass_disappearance_is_held_back(shop: Shop) -> None:
    config = make_config(PAGE_1)
    shop.fetch(one=STOCK)
    shop.extract(config)
    shop.fetch(one={"a": "1"})
    summary = shop.extract(config)
    assert summary.held == ["3 of 4 records vanished (75.0%), above the limit of 50.0%"]
    assert shop.history("d") == [ChangeKind.NEW]
