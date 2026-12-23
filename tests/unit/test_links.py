"""Tests for following links from a list page to its detail pages."""

import json
import random
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from driftwatch.config import SourceConfig, load_source
from driftwatch.extract.links import FollowConfig, Links, collect_links
from driftwatch.extract.runner import run_extract
from driftwatch.extract.summary import ExtractSummary
from driftwatch.fetch.runner import run_fetch
from driftwatch.fetch.summary import FetchSummary
from driftwatch.models import FetchOutcome
from driftwatch.store.blobs import LocalBlobStore, save_raw
from driftwatch.track.diff import ChangeKind
from tests.fakes import FakeClock, InMemoryStore

SITE = "http://localhost:8000"
LIST = f"{SITE}/jobs.json"
SOURCES = Path(__file__).parents[2] / "sources"
IDS = {"path": "$[*]", "url": f"{SITE}/item/{{}}.json", "max_pages": 30}
ANCHORS = {"selector": "a.doc", "max_pages": 30}


def links(data_dir: Path, body: str, follow: dict[str, Any], url: str = LIST) -> Links:
    """Collect the links of a single list page."""
    config = FollowConfig.model_validate(follow)
    content_type = "application/json" if config.is_json else "text/html"
    blobs = LocalBlobStore(data_dir)
    now = datetime(2026, 12, 23, tzinfo=UTC)
    document, _ = save_raw(blobs, "demo", url, body.encode(), content_type, now)
    return collect_links([document], blobs, config)


def test_ids_are_put_into_the_template_in_order_and_once(tmp_path: Path) -> None:
    found = links(tmp_path, "[3, 1, 3]", IDS)
    assert found == Links(urls=[f"{SITE}/item/3.json", f"{SITE}/item/1.json"])


def test_html_links_are_resolved_without_fragments(tmp_path: Path) -> None:
    body = '<a class=doc href="/a#top">A</a><a class=doc href="b">B</a><a href="/nav">N</a>'
    found = links(tmp_path, body, ANCHORS, url=f"{SITE}/docs/list")
    assert found.urls == [f"{SITE}/a", f"{SITE}/docs/b"]


def test_max_pages_is_a_hard_limit_and_the_rest_is_counted(tmp_path: Path) -> None:
    found = links(tmp_path, json.dumps(list(range(50))), {**IDS, "max_pages": 2})
    assert found.urls == [f"{SITE}/item/0.json", f"{SITE}/item/1.json"]
    assert found.over_limit == 48


def test_other_sites_and_the_list_itself_are_not_followed(tmp_path: Path) -> None:
    body = (
        '<a class=doc href="https://other.example/x">X</a>'
        '<a class=doc href="?">self</a><a class=doc href="/a">A</a>'
    )
    found = links(tmp_path, body, ANCHORS, url=f"{SITE}/list")
    assert found.urls[-1] == f"{SITE}/a"
    assert all(url.startswith(SITE) for url in found.urls)
    assert found.offsite == 1


@pytest.mark.parametrize("value", ["../admin", "a/b", "1?x=2", "1#x"])
def test_an_id_cannot_change_the_path(tmp_path: Path, value: str) -> None:
    [url] = links(tmp_path, json.dumps([value]), IDS).urls
    parts = httpx.URL(url)
    assert parts.raw_path.startswith(b"/item/")
    assert parts.raw_path.count(b"/") == 2
    assert not parts.query


@pytest.mark.parametrize(
    ("body", "follow", "reason"),
    [
        ("[]", IDS, "no links to follow"),
        ("{}", IDS, "expected a list"),
        ("[", IDS, "not valid JSON"),
        ("[1, {}]", IDS, "found an object"),
        ("[1, null]", IDS, "found null"),
        ('["", 1]', IDS, "is not a link"),
        ("<p>redesigned</p>", ANCHORS, "no links to follow"),
        ("<a class=doc>no href</a>", ANCHORS, "found null"),
        ('<a class=doc href="javascript:x()">J</a>', ANCHORS, "not an http"),
        ('<a class=doc href="https://other.example/">O</a>', ANCHORS, "no links to follow"),
    ],
)
def test_lists_that_do_not_fit_are_reported(
    tmp_path: Path, body: str, follow: dict[str, Any], reason: str
) -> None:
    found = links(tmp_path, body, follow)
    assert any(reason in problem for _, problem in found.problems)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"selector": "a"}, "either selector"),
        ({"path": None}, "either selector"),
        ({"path": "ids"}, "must start with"),
        ({"attr": "href"}, "only for HTML"),
        ({"url": f"{SITE}/item"}, "exactly once"),
        ({"url": f"{SITE}/{{}}/{{}}"}, "exactly once"),
        ({"url": "https://{}.example/x"}, "after the host"),
        ({"url": "/item/{}"}, "full http"),
        ({"max_pages": 0}, "max_pages"),
        ({"max_pages": 1001}, "max_pages"),
    ],
)
def test_bad_follow_configs_are_rejected(change: dict[str, Any], reason: str) -> None:
    with pytest.raises(ValidationError, match=reason):
        FollowConfig.model_validate({**IDS, **change})


def test_max_pages_must_be_chosen() -> None:
    with pytest.raises(ValidationError, match="max_pages"):
        FollowConfig.model_validate({"selector": "a"})


def test_hacker_news_source_loads() -> None:
    config = load_source("hackernews_jobs", SOURCES)
    assert config.follow is not None
    assert config.extract is not None
    assert config.extract.track_gone is False


class Api:
    """A job API whose list and items can change between runs."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.store = InMemoryStore()
        self.jobs: dict[int, Any] = {n: {"id": n, "title": f"Job {n}"} for n in (1, 2, 3)}
        self.listed: list[int] = [1, 2, 3]
        self.requested: list[str] = []
        self.list_status = 200

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requested.append(path)
        if path == "/jobs.json":
            return httpx.Response(self.list_status, json=self.listed)
        job_id = int(path.removeprefix("/item/").removesuffix(".json"))
        if job_id not in self.jobs:
            return httpx.Response(404)
        body = json.dumps(self.jobs[job_id])
        return httpx.Response(200, text=body, headers={"Content-Type": "application/json"})

    def config(self, max_pages: int = 30, **extract: Any) -> SourceConfig:
        return SourceConfig.model_validate(
            {
                "name": "demo",
                "user_agent": "TestBot/1.0",
                "urls": [LIST],
                "fetch": {"min_interval_seconds": 0, "max_retries": 0, "respect_robots": False},
                "follow": {**IDS, "max_pages": max_pages},
                "extract": {
                    "item_path": "$",
                    "key": ["id"],
                    "max_quarantine_ratio": 0.5,
                    "fields": {"id": {"path": "id", "type": "int"}, "title": {"path": "title"}},
                    **extract,
                },
            }
        )

    async def fetch(self, config: SourceConfig, limit: int | None = None) -> FetchSummary:
        clock = FakeClock()
        self.requested.clear()
        return await run_fetch(
            config,
            self.data_dir,
            self.store,
            limit=limit,
            transport=httpx.MockTransport(self.handler),
            clock=clock,
            sleep=clock.sleep,
            rng=random.Random(0),
        )

    async def run(self, config: SourceConfig) -> ExtractSummary:
        await self.fetch(config)
        return run_extract(config, self.data_dir, self.store)


@pytest.fixture
def api(tmp_path: Path) -> Api:
    return Api(tmp_path)


async def test_list_is_followed_and_every_job_extracted(api: Api) -> None:
    fetched = await api.fetch(api.config())
    assert (fetched.total, fetched.succeeded) == (4, True)
    extracted = run_extract(api.config(), api.data_dir, api.store)
    assert extracted.succeeded
    assert (extracted.pages, extracted.changes) == (3, {ChangeKind.NEW: 3})


async def test_limit_counts_the_list_too(api: Api) -> None:
    assert (await api.fetch(api.config(), limit=2)).total == 2
    assert api.requested == ["/jobs.json", "/item/1.json"]
    assert (await api.fetch(api.config(), limit=1)).total == 1


async def test_max_pages_limits_the_requests(api: Api) -> None:
    fetched = await api.fetch(api.config(max_pages=2))
    assert (fetched.total, fetched.links_over_limit) == (3, 1)


@pytest.mark.parametrize("status", [404, 500])
async def test_unavailable_list_fails_the_run_and_follows_nothing(api: Api, status: int) -> None:
    await api.fetch(api.config())
    api.list_status = status
    fetched = await api.fetch(api.config())
    assert fetched.succeeded is False
    assert fetched.link_problems == [(LIST, "the list could not be fetched")]
    assert api.requested == ["/jobs.json"]


async def test_job_that_leaves_a_complete_list_is_gone(api: Api) -> None:
    await api.run(api.config())
    api.listed = [1, 2]
    assert (await api.run(api.config())).changes == {ChangeKind.UNCHANGED: 2, ChangeKind.GONE: 1}


async def test_job_that_leaves_a_cut_off_list_is_not_gone(api: Api) -> None:
    await api.run(api.config(max_pages=2))
    api.listed = [3, 1, 2]
    summary = await api.run(api.config(max_pages=2))
    assert summary.changes[ChangeKind.GONE] == 0
    assert summary.unproven_absent == 1
    assert "max_pages" in str(summary.unproven_reason)


async def test_track_gone_can_be_switched_off(api: Api) -> None:
    config = api.config(track_gone=False)
    await api.run(config)
    api.listed = [1]
    summary = await api.run(config)
    assert summary.changes == {ChangeKind.UNCHANGED: 1}
    assert summary.unproven_absent == 0


async def test_one_odd_page_is_quarantined_but_many_are_drift(api: Api) -> None:
    api.jobs[2] = None
    summary = await api.run(api.config())
    assert (summary.quarantined, summary.drift, summary.succeeded) == (1, [], True)

    api.jobs[3] = {"id": 3, "headline": "renamed"}
    summary = await api.run(api.config())
    assert summary.drift == [(LIST, "required field 'title' missing on 2 of 3 items")]
    assert summary.succeeded is False


async def test_missing_detail_page_is_counted(api: Api) -> None:
    del api.jobs[2]
    fetched = await api.fetch(api.config())
    assert fetched.counts[FetchOutcome.NOT_FOUND] == 1
    assert run_extract(api.config(), api.data_dir, api.store).missing_raw == 1
