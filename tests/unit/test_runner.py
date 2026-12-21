"""Tests for a full fetch run: storage, index, state and summary counts."""

import random
from pathlib import Path

import httpx
import pytest

from driftwatch.config import SourceConfig
from driftwatch.fetch.runner import FetchSummary, run_fetch
from driftwatch.models import FetchOutcome
from driftwatch.store.blobs import RawIndex
from tests.fakes import FakeClock, InMemoryStore

LOCAL = "http://localhost:8000"
HTML = {"Content-Type": "text/html"}


def make_config(*urls: str) -> SourceConfig:
    return SourceConfig.model_validate(
        {
            "name": "demo",
            "user_agent": "TestBot/1.0",
            "urls": list(urls),
            "fetch": {"min_interval_seconds": 0, "respect_robots": False},
        }
    )


class Site:
    """Fixed replies per URL; records the requests it sees."""

    def __init__(self, routes: dict[str, httpx.Response]) -> None:
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.routes.get(str(request.url), httpx.Response(404))


@pytest.fixture
def store() -> InMemoryStore:
    return InMemoryStore()


async def run(
    site: Site,
    config: SourceConfig,
    data_dir: Path,
    store: InMemoryStore,
    limit: int | None = None,
) -> FetchSummary:
    clock = FakeClock()
    return await run_fetch(
        config,
        data_dir,
        store,
        limit=limit,
        transport=httpx.MockTransport(site.handler),
        clock=clock,
        sleep=clock.sleep,
        rng=random.Random(0),
    )


async def test_ok_responses_are_stored_indexed_and_remembered(
    tmp_path: Path, store: InMemoryStore
) -> None:
    url = f"{LOCAL}/jobs"
    page = httpx.Response(200, text="<p>jobs</p>", headers={**HTML, "ETag": '"v1"'})
    summary = await run(Site({url: page}), make_config(url), tmp_path, store)
    assert summary.counts[FetchOutcome.OK] == 1
    assert summary.stored_new == 1
    [document] = RawIndex(tmp_path, "demo").read()
    assert (tmp_path / document.blob_key).read_bytes() == b"<p>jobs</p>"
    validators = store.validators["demo"][url]
    assert validators.etag == '"v1"'
    assert validators.blob_key == document.blob_key


async def test_duplicate_content_is_stored_once_but_indexed_per_url(
    tmp_path: Path, store: InMemoryStore
) -> None:
    first, second = f"{LOCAL}/a", f"{LOCAL}/b"
    same = httpx.Response(200, text="same", headers=HTML)
    summary = await run(
        Site({first: same, second: same}), make_config(first, second), tmp_path, store
    )
    assert (summary.stored_new, summary.duplicates) == (1, 1)
    assert sorted(d.url for d in RawIndex(tmp_path, "demo").read()) == [first, second]


async def test_second_run_sends_etag_and_stores_nothing_on_304(
    tmp_path: Path, store: InMemoryStore
) -> None:
    url = f"{LOCAL}/jobs"
    page = httpx.Response(200, text="<p>jobs</p>", headers={**HTML, "ETag": '"v1"'})
    await run(Site({url: page}), make_config(url), tmp_path, store)

    second_site = Site({url: httpx.Response(304)})
    summary = await run(second_site, make_config(url), tmp_path, store)
    assert second_site.requests[0].headers["If-None-Match"] == '"v1"'
    assert summary.counts[FetchOutcome.NOT_MODIFIED] == 1
    assert summary.stored_new == 0
    assert len(RawIndex(tmp_path, "demo").read()) == 1


async def test_no_conditional_request_when_raw_copy_is_gone(
    tmp_path: Path, store: InMemoryStore
) -> None:
    url = f"{LOCAL}/jobs"
    page = httpx.Response(200, text="<p>jobs</p>", headers={**HTML, "ETag": '"v1"'})
    await run(Site({url: page}), make_config(url), tmp_path, store)
    [document] = RawIndex(tmp_path, "demo").read()
    (tmp_path / document.blob_key).unlink()

    second_site = Site({url: page})
    summary = await run(second_site, make_config(url), tmp_path, store)
    assert "If-None-Match" not in second_site.requests[0].headers
    assert summary.stored_new == 1


async def test_limit_fetches_only_the_first_urls(tmp_path: Path, store: InMemoryStore) -> None:
    urls = [f"{LOCAL}/{n}" for n in range(5)]
    site = Site({url: httpx.Response(200, text=url, headers=HTML) for url in urls})
    summary = await run(site, make_config(*urls), tmp_path, store, limit=2)
    assert summary.total == 2
    assert sorted(str(r.url) for r in site.requests) == urls[:2]


async def test_failures_are_counted_and_not_stored(tmp_path: Path, store: InMemoryStore) -> None:
    ok_url, missing, blocked = f"{LOCAL}/ok", f"{LOCAL}/gone", f"{LOCAL}/blocked"
    site = Site(
        {
            ok_url: httpx.Response(200, text="fine", headers=HTML),
            missing: httpx.Response(404),
            blocked: httpx.Response(403),
        }
    )
    summary = await run(site, make_config(ok_url, missing, blocked), tmp_path, store)
    assert summary.counts[FetchOutcome.OK] == 1
    assert summary.counts[FetchOutcome.NOT_FOUND] == 1
    assert summary.counts[FetchOutcome.BLOCKED] == 1
    assert summary.stored_new == 1
    assert summary.succeeded is False


def test_summary_succeeds_only_with_ok_not_modified_or_not_found() -> None:
    summary = FetchSummary("demo")
    summary.counts.update([FetchOutcome.OK, FetchOutcome.NOT_MODIFIED, FetchOutcome.NOT_FOUND])
    assert summary.succeeded is True
    summary.counts[FetchOutcome.DISALLOWED_BY_ROBOTS] += 1
    assert summary.succeeded is False
