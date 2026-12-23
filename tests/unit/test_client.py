"""Tests for the HTTP fetcher: retries, Retry-After, robots, conditional requests, blocks."""

import random
from datetime import UTC, datetime

import httpx
import pytest

from driftwatch.config import SourceConfig
from driftwatch.fetch.client import (
    MAX_DELAY_SECONDS,
    MAX_RETRY_AFTER_SECONDS,
    HttpFetcher,
    backoff_delay,
    build_client,
    parse_retry_after,
)
from driftwatch.models import FetchOutcome
from driftwatch.store.state import Validators
from tests.fakes import FakeClock

USER_AGENT = "DriftwatchBot/0.1 (+https://github.com/egionxerxa/driftwatch)"
LOCAL = "http://localhost:8000"
HTML = {"Content-Type": "text/html"}
PAGE = "<html><body>jobs</body></html>"

Reply = httpx.Response | Exception


class FakeSite:
    """Serves scripted replies per URL and records every request it receives."""

    def __init__(self, routes: dict[str, list[Reply]]) -> None:
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        replies = self.routes.get(str(request.url), [httpx.Response(404)])
        reply = replies.pop(0) if len(replies) > 1 else replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply

    def requested_urls(self) -> list[str]:
        return [str(request.url) for request in self.requests]


def ok(text: str = PAGE, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(200, text=text, headers={**HTML, **(headers or {})})


def make_config(
    *urls: str, retries: int = 4, interval: float = 0.0, robots: bool = False
) -> SourceConfig:
    return SourceConfig.model_validate(
        {
            "name": "demo",
            "user_agent": USER_AGENT,
            "urls": list(urls),
            "fetch": {
                "min_interval_seconds": interval,
                "max_retries": retries,
                "respect_robots": robots,
            },
        }
    )


def make_fetcher(site: FakeSite, config: SourceConfig, clock: FakeClock) -> HttpFetcher:
    client = build_client(config, transport=httpx.MockTransport(site.handler))
    return HttpFetcher(config, client, clock=clock, sleep=clock.sleep, rng=random.Random(0))


async def test_ok_response_fills_the_result() -> None:
    url = f"{LOCAL}/jobs"
    headers = {"ETag": '"v1"', "Last-Modified": "Wed, 16 Dec 2026 10:00:00 GMT"}
    site = FakeSite({url: [ok(headers=headers)]})
    result = await make_fetcher(site, make_config(url), FakeClock()).fetch(url)
    assert result.outcome is FetchOutcome.OK
    assert result.status_code == 200
    assert result.body == PAGE.encode()
    assert result.etag == '"v1"'
    assert result.last_modified == "Wed, 16 Dec 2026 10:00:00 GMT"
    assert result.content_type == "text/html"
    assert result.attempt_count == 1


async def test_user_agent_is_sent() -> None:
    url = f"{LOCAL}/jobs"
    site = FakeSite({url: [ok()]})
    await make_fetcher(site, make_config(url), FakeClock()).fetch(url)
    assert site.requests[0].headers["User-Agent"] == USER_AGENT


async def test_redirect_is_followed_and_final_url_recorded() -> None:
    url, target = f"{LOCAL}/old", f"{LOCAL}/new"
    site = FakeSite({url: [httpx.Response(301, headers={"Location": target})], target: [ok()]})
    result = await make_fetcher(site, make_config(url), FakeClock()).fetch(url)
    assert result.outcome is FetchOutcome.OK
    assert result.final_url == target


async def test_server_errors_then_success_on_third_attempt() -> None:
    url = f"{LOCAL}/jobs"
    site = FakeSite({url: [httpx.Response(503), httpx.Response(503), ok()]})
    clock = FakeClock()
    result = await make_fetcher(site, make_config(url), clock).fetch(url)
    assert result.outcome is FetchOutcome.OK
    assert result.attempt_count == 3
    assert len(site.requests) == 3
    assert len(clock.sleeps) == 2
    assert 0 <= clock.sleeps[0] <= 1.0
    assert 0 <= clock.sleeps[1] <= 2.0


async def test_retries_stop_after_max_retries() -> None:
    url = f"{LOCAL}/jobs"
    site = FakeSite({url: [httpx.Response(500)]})
    result = await make_fetcher(site, make_config(url, retries=2), FakeClock()).fetch(url)
    assert result.outcome is FetchOutcome.SERVER_ERROR
    assert result.attempt_count == 3
    assert len(site.requests) == 3


async def test_429_with_retry_after_waits_exactly_that_long() -> None:
    url = f"{LOCAL}/jobs"
    site = FakeSite({url: [httpx.Response(429, headers={"Retry-After": "7"}), ok()]})
    clock = FakeClock()
    result = await make_fetcher(site, make_config(url), clock).fetch(url)
    assert result.outcome is FetchOutcome.OK
    assert clock.sleeps == [7.0]


async def test_429_pauses_other_urls_on_the_same_domain() -> None:
    first, second = f"{LOCAL}/a", f"{LOCAL}/b"
    site = FakeSite({first: [httpx.Response(429, headers={"Retry-After": "7"})], second: [ok()]})
    clock = FakeClock()
    fetcher = make_fetcher(site, make_config(first, second, retries=0), clock)
    assert (await fetcher.fetch(first)).outcome is FetchOutcome.RATE_LIMITED
    await fetcher.fetch(second)
    assert clock.sleeps == [7.0]


async def test_very_long_retry_after_pauses_domain_only_up_to_the_cap() -> None:
    first, second = f"{LOCAL}/a", f"{LOCAL}/b"
    site = FakeSite({first: [httpx.Response(429, headers={"Retry-After": "3600"})], second: [ok()]})
    clock = FakeClock()
    fetcher = make_fetcher(site, make_config(first, second), clock)
    await fetcher.fetch(first)
    await fetcher.fetch(second)
    assert clock.sleeps == [MAX_RETRY_AFTER_SECONDS]


async def test_503_with_retry_after_is_honored() -> None:
    url = f"{LOCAL}/jobs"
    site = FakeSite({url: [httpx.Response(503, headers={"Retry-After": "3"}), ok()]})
    clock = FakeClock()
    await make_fetcher(site, make_config(url), clock).fetch(url)
    assert clock.sleeps == [3.0]


async def test_retry_after_too_long_gives_up_without_waiting() -> None:
    url = f"{LOCAL}/jobs"
    site = FakeSite({url: [httpx.Response(429, headers={"Retry-After": "3600"})]})
    clock = FakeClock()
    result = await make_fetcher(site, make_config(url), clock).fetch(url)
    assert result.outcome is FetchOutcome.RATE_LIMITED
    assert result.retry_after_seconds == 3600
    assert clock.sleeps == []
    assert len(site.requests) == 1


@pytest.mark.parametrize(
    ("reply", "outcome"),
    [
        (httpx.Response(404), FetchOutcome.NOT_FOUND),
        (httpx.Response(410), FetchOutcome.NOT_FOUND),
        (httpx.Response(403), FetchOutcome.BLOCKED),
        (ok("<p>verify you are human</p>"), FetchOutcome.CAPTCHA),
        (httpx.Response(400), FetchOutcome.UNEXPECTED_STATUS),
    ],
)
async def test_permanent_failures_are_not_retried(
    reply: httpx.Response, outcome: FetchOutcome
) -> None:
    url = f"{LOCAL}/jobs"
    site = FakeSite({url: [reply]})
    clock = FakeClock()
    result = await make_fetcher(site, make_config(url), clock).fetch(url)
    assert result.outcome is outcome
    assert result.attempt_count == 1
    assert len(site.requests) == 1
    assert clock.sleeps == []
    assert result.body is None


@pytest.mark.parametrize(
    "error",
    [httpx.ConnectError("refused"), httpx.ReadTimeout("slow"), httpx.ConnectTimeout("slow")],
)
async def test_network_errors_and_timeouts_are_retried(error: Exception) -> None:
    url = f"{LOCAL}/jobs"
    site = FakeSite({url: [error, ok()]})
    result = await make_fetcher(site, make_config(url), FakeClock()).fetch(url)
    assert result.outcome is FetchOutcome.OK
    assert result.attempt_count == 2


async def test_network_error_after_all_retries() -> None:
    url = f"{LOCAL}/jobs"
    site = FakeSite({url: [httpx.ConnectError("refused")]})
    result = await make_fetcher(site, make_config(url, retries=1), FakeClock()).fetch(url)
    assert result.outcome is FetchOutcome.NETWORK_ERROR
    assert result.status_code is None
    assert result.attempt_count == 2


async def test_disallowed_url_is_never_requested() -> None:
    url = "https://example.com/private/page"
    robots = httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")
    site = FakeSite({"https://example.com/robots.txt": [robots], url: [ok()]})
    config = make_config(url, robots=True)
    result = await make_fetcher(site, config, FakeClock()).fetch(url)
    assert result.outcome is FetchOutcome.DISALLOWED_BY_ROBOTS
    assert result.attempt_count == 0
    assert site.requested_urls() == ["https://example.com/robots.txt"]


async def test_allowed_url_is_requested_after_robots() -> None:
    url = "https://example.com/jobs"
    site = FakeSite({"https://example.com/robots.txt": [httpx.Response(404)], url: [ok()]})
    result = await make_fetcher(site, make_config(url, robots=True), FakeClock()).fetch(url)
    assert result.outcome is FetchOutcome.OK
    assert site.requested_urls() == ["https://example.com/robots.txt", url]


async def test_robots_not_requested_when_disabled_for_localhost() -> None:
    url = f"{LOCAL}/jobs"
    site = FakeSite({url: [ok()]})
    await make_fetcher(site, make_config(url), FakeClock()).fetch(url)
    assert site.requested_urls() == [url]


async def test_stored_validators_are_sent_as_conditional_headers() -> None:
    url = f"{LOCAL}/jobs"
    site = FakeSite({url: [httpx.Response(304)]})
    validators = Validators(etag='"v1"', last_modified="Wed, 16 Dec 2026 10:00:00 GMT")
    result = await make_fetcher(site, make_config(url), FakeClock()).fetch(url, validators)
    assert site.requests[0].headers["If-None-Match"] == '"v1"'
    assert site.requests[0].headers["If-Modified-Since"] == "Wed, 16 Dec 2026 10:00:00 GMT"
    assert result.outcome is FetchOutcome.NOT_MODIFIED
    assert result.body is None


async def test_no_conditional_headers_without_validators() -> None:
    url = f"{LOCAL}/jobs"
    site = FakeSite({url: [ok()]})
    await make_fetcher(site, make_config(url), FakeClock()).fetch(url)
    assert "If-None-Match" not in site.requests[0].headers
    assert "If-Modified-Since" not in site.requests[0].headers


async def test_domain_is_skipped_after_three_blocks() -> None:
    urls = [f"{LOCAL}/{n}" for n in range(5)]
    other = "http://127.0.0.1:9000/fine"
    site = FakeSite({**{url: [httpx.Response(403)] for url in urls}, other: [ok()]})
    fetcher = make_fetcher(site, make_config(*urls, other), FakeClock())
    outcomes = [(await fetcher.fetch(url)).outcome for url in urls]
    assert outcomes == [FetchOutcome.BLOCKED] * 3 + [FetchOutcome.SKIPPED] * 2
    assert len(site.requests) == 3
    assert (await fetcher.fetch(other)).outcome is FetchOutcome.OK


async def test_captcha_pages_count_towards_the_block_limit() -> None:
    urls = [f"{LOCAL}/{n}" for n in range(4)]
    site = FakeSite({url: [ok("solve this captcha")] for url in urls})
    fetcher = make_fetcher(site, make_config(*urls), FakeClock())
    outcomes = [(await fetcher.fetch(url)).outcome for url in urls]
    assert outcomes[-1] is FetchOutcome.SKIPPED
    assert len(site.requests) == 3


async def test_requests_to_one_domain_respect_min_interval() -> None:
    first, second = f"{LOCAL}/a", f"{LOCAL}/b"
    site = FakeSite({first: [ok()], second: [ok()]})
    clock = FakeClock()
    fetcher = make_fetcher(site, make_config(first, second, interval=2.0), clock)
    await fetcher.fetch(first)
    await fetcher.fetch(second)
    assert clock.sleeps == [2.0]


def test_backoff_delay_grows_and_is_capped() -> None:
    rng = random.Random(0)
    for attempt, ceiling in [(1, 1.0), (2, 2.0), (3, 4.0), (10, MAX_DELAY_SECONDS)]:
        delays = [backoff_delay(attempt, rng) for _ in range(200)]
        assert all(0 <= delay <= ceiling for delay in delays)
        assert max(delays) > ceiling / 2


NOW = datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("120", 120.0),
        (" 5 ", 5.0),
        ("Sat, 19 Dec 2026 12:00:30 GMT", 30.0),
        ("Sat, 19 Dec 2026 11:00:00 GMT", 0.0),
        ("soon", None),
        ("-5", None),
        (None, None),
    ],
)
def test_parse_retry_after(value: str | None, expected: float | None) -> None:
    assert parse_retry_after(value, NOW) == expected


def redirect(target: str) -> httpx.Response:
    return httpx.Response(302, headers={"Location": target})


async def test_redirect_target_is_checked_against_robots() -> None:
    site = FakeSite(
        {
            "https://a.example/robots.txt": [httpx.Response(200, text="User-agent: *\nAllow: /")],
            "https://a.example/page": [redirect("https://b.example/private")],
            "https://b.example/robots.txt": [
                httpx.Response(200, text="User-agent: *\nDisallow: /private")
            ],
            "https://b.example/private": [ok()],
        }
    )
    config = make_config("https://a.example/page", robots=True)
    result = await make_fetcher(site, config, FakeClock()).fetch("https://a.example/page")
    assert result.outcome is FetchOutcome.DISALLOWED_BY_ROBOTS
    assert "https://b.example/private" not in site.requested_urls()


async def test_robots_off_for_localhost_does_not_cover_a_remote_redirect() -> None:
    site = FakeSite(
        {
            f"{LOCAL}/page": [redirect("https://b.example/private")],
            "https://b.example/robots.txt": [
                httpx.Response(200, text="User-agent: *\nDisallow: /")
            ],
        }
    )
    result = await make_fetcher(site, make_config(f"{LOCAL}/page"), FakeClock()).fetch(
        f"{LOCAL}/page"
    )
    assert result.outcome is FetchOutcome.DISALLOWED_BY_ROBOTS
    assert "https://b.example/private" not in site.requested_urls()


async def test_every_redirect_waits_for_the_rate_limit() -> None:
    site = FakeSite({f"{LOCAL}/a": [redirect("/b")], f"{LOCAL}/b": [ok()]})
    clock = FakeClock()
    fetcher = make_fetcher(site, make_config(f"{LOCAL}/a", interval=2.0), clock)
    result = await fetcher.fetch(f"{LOCAL}/a")
    assert (result.outcome, result.final_url) == (FetchOutcome.OK, f"{LOCAL}/b")
    assert clock.sleeps == [2.0]


async def test_redirect_loop_ends_as_a_network_error() -> None:
    site = FakeSite({f"{LOCAL}/a": [redirect("/a")]})
    config = make_config(f"{LOCAL}/a", retries=0)
    result = await make_fetcher(site, config, FakeClock()).fetch(f"{LOCAL}/a")
    assert result.outcome is FetchOutcome.NETWORK_ERROR
    assert len(site.requests) == 11
