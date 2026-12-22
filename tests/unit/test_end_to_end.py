"""Fetch and extract the books_toscrape source against a saved copy of its first page."""

import random
import re
from decimal import Decimal
from pathlib import Path

import httpx

from driftwatch.config import SourceConfig, load_source
from driftwatch.extract.runner import run_extract
from driftwatch.extract.summary import ExtractSummary
from driftwatch.fetch.runner import run_fetch
from driftwatch.track.diff import ChangeKind, FieldChange
from tests.fakes import FakeClock, InMemoryStore

REPO = Path(__file__).parents[2]
PAGE = (REPO / "tests" / "fixtures" / "html" / "books_page1.html").read_bytes()
URL = "http://localhost:8000/catalogue/page-1.html"
ATTIC = "http://localhost:8000/catalogue/a-light-in-the-attic_1000/index.html"


def local_books_config() -> SourceConfig:
    """The real source's extract block, pointed at a local URL."""
    data = load_source("books_toscrape", REPO / "sources").model_dump(mode="json")
    data["urls"] = [URL]
    data["fetch"]["respect_robots"] = False
    return SourceConfig.model_validate(data)


async def crawl(data_dir: Path, store: InMemoryStore, body: bytes) -> ExtractSummary:
    """Serve one page body, then fetch and extract it."""
    config = local_books_config()
    clock = FakeClock()
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, content=body, headers={"Content-Type": "text/html"})
    )
    fetched = await run_fetch(
        config,
        data_dir,
        store,
        transport=transport,
        clock=clock,
        sleep=clock.sleep,
        rng=random.Random(0),
    )
    assert fetched.succeeded
    return run_extract(config, data_dir, store)


async def test_books_page_end_to_end(tmp_path: Path) -> None:
    store = InMemoryStore()
    extracted = await crawl(tmp_path, store, PAGE)

    assert extracted.succeeded
    assert (extracted.changes[ChangeKind.NEW], extracted.quarantined) == (20, 0)
    first = store.records[("books_toscrape", (("url", ATTIC),))]
    assert first.values == {
        "url": ATTIC,
        "title": "A Light in the Attic",
        "price": Decimal("51.77"),
        "rating": "star-rating Three",
        "in_stock": "In stock",
    }


async def test_edited_page_shows_a_new_price_and_a_vanished_book(tmp_path: Path) -> None:
    store = InMemoryStore()
    await crawl(tmp_path, store, PAGE)
    before, second_book, after = re.split(
        rb"(<article class=\"product_pod\">(?:(?!</article>).)*tipping-the-velvet.*?</article>)",
        PAGE,
        flags=re.DOTALL,
    )
    edited = (before + after).replace("£51.77".encode(), "£49.99".encode())
    extracted = await crawl(tmp_path, store, edited)

    assert b"Tipping the Velvet" in second_book
    assert extracted.succeeded
    assert extracted.changes == {
        ChangeKind.CHANGED: 1,
        ChangeKind.UNCHANGED: 18,
        ChangeKind.GONE: 1,
    }
    changed, gone = store.load_history("books_toscrape", 2)[::-1]
    assert changed.key == {"url": ATTIC}
    assert changed.change.fields == (FieldChange("price", Decimal("51.77"), Decimal("49.99")),)
    assert "tipping-the-velvet" in gone.key["url"]


async def test_every_price_changing_at_once_is_held_back(tmp_path: Path) -> None:
    store = InMemoryStore()
    await crawl(tmp_path, store, PAGE)
    extracted = await crawl(tmp_path, store, re.sub("£\\d+".encode(), "£1".encode(), PAGE))

    assert extracted.succeeded is False
    assert extracted.held == ["20 of 20 records changed (100.0%), above the limit of 50.0%"]
    price = store.records[("books_toscrape", (("url", ATTIC),))].values["price"]
    assert price == Decimal("51.77")
