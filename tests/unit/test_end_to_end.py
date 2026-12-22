"""Fetch and extract the books_toscrape source against a saved copy of its first page."""

import random
from decimal import Decimal
from pathlib import Path

import httpx

from driftwatch.config import SourceConfig, load_source
from driftwatch.extract.runner import run_extract
from driftwatch.fetch.runner import run_fetch
from driftwatch.track.diff import ChangeKind
from tests.fakes import FakeClock, InMemoryStore

REPO = Path(__file__).parents[2]
PAGE = (REPO / "tests" / "fixtures" / "html" / "books_page1.html").read_bytes()
URL = "http://localhost:8000/catalogue/page-1.html"


def local_books_config() -> SourceConfig:
    """The real source's extract block, pointed at a local URL."""
    data = load_source("books_toscrape", REPO / "sources").model_dump(mode="json")
    data["urls"] = [URL]
    data["fetch"]["respect_robots"] = False
    return SourceConfig.model_validate(data)


async def test_books_page_end_to_end(tmp_path: Path) -> None:
    config = local_books_config()
    store = InMemoryStore()
    clock = FakeClock()
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, content=PAGE, headers={"Content-Type": "text/html"})
    )

    fetched = await run_fetch(
        config,
        tmp_path,
        store,
        transport=transport,
        clock=clock,
        sleep=clock.sleep,
        rng=random.Random(0),
    )
    extracted = run_extract(config, tmp_path, store)

    assert fetched.succeeded and extracted.succeeded
    assert (extracted.changes[ChangeKind.NEW], extracted.quarantined) == (20, 0)
    first = store.records[
        (
            "books_toscrape",
            (("url", "http://localhost:8000/catalogue/a-light-in-the-attic_1000/index.html"),),
        )
    ]
    assert first.values == {
        "url": "http://localhost:8000/catalogue/a-light-in-the-attic_1000/index.html",
        "title": "A Light in the Attic",
        "price": Decimal("51.77"),
        "rating": "star-rating Three",
        "in_stock": "In stock",
    }
