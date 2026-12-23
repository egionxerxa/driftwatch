"""Tests for robots.txt handling."""

import asyncio
from collections.abc import Callable

import httpx
import pytest

from driftwatch.fetch.ratelimit import DomainRateLimiter
from driftwatch.fetch.robots import RobotsPolicy, robots_url
from tests.fakes import FakeClock

USER_AGENT = "DriftwatchBot/0.1 (+https://github.com/egionxerxa/driftwatch)"

ROBOTS_TXT = """\
User-agent: *
Disallow: /private/

User-agent: OtherBot
Disallow: /
Crawl-delay: 60
"""

Handler = Callable[[httpx.Request], httpx.Response]


class Setup:
    """A RobotsPolicy wired to a mock transport that records every request."""

    def __init__(self, handler: Handler) -> None:
        self.requests: list[httpx.Request] = []
        self.clock = FakeClock()
        self.limiter = DomainRateLimiter(1.0, clock=self.clock, sleep=self.clock.sleep)

        def recording_handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return handler(request)

        self.client = httpx.AsyncClient(transport=httpx.MockTransport(recording_handler))
        self.policy = RobotsPolicy(self.client, USER_AGENT, self.limiter)


def respond(status: int, text: str = "") -> Handler:
    return lambda request: httpx.Response(status, text=text)


async def test_disallowed_path_is_refused_and_allowed_path_is_accepted() -> None:
    setup = Setup(respond(200, ROBOTS_TXT))
    assert await setup.policy.can_fetch("https://example.com/private/page") is False
    assert await setup.policy.can_fetch("https://example.com/jobs") is True


async def test_robots_is_downloaded_once_per_site() -> None:
    setup = Setup(respond(200, ROBOTS_TXT))
    for path in ("/a", "/b", "/private/c"):
        await setup.policy.can_fetch(f"https://example.com{path}")
    assert [str(r.url) for r in setup.requests] == ["https://example.com/robots.txt"]


async def test_concurrent_checks_download_robots_once() -> None:
    setup = Setup(respond(200, ROBOTS_TXT))
    urls = [f"https://example.com/{n}" for n in range(5)]
    await asyncio.gather(*(setup.policy.can_fetch(url) for url in urls))
    assert len(setup.requests) == 1


async def test_each_site_gets_its_own_robots() -> None:
    setup = Setup(respond(200, ROBOTS_TXT))
    await setup.policy.can_fetch("https://a.example/x")
    await setup.policy.can_fetch("https://b.example/x")
    assert len(setup.requests) == 2


async def test_robots_request_sends_user_agent() -> None:
    setup = Setup(respond(200, ROBOTS_TXT))
    await setup.policy.can_fetch("https://example.com/")
    assert setup.requests[0].headers["User-Agent"] == USER_AGENT


@pytest.mark.parametrize("status", [404, 410])
async def test_missing_robots_allows_everything(status: int) -> None:
    setup = Setup(respond(status))
    assert await setup.policy.can_fetch("https://example.com/private/page") is True


@pytest.mark.parametrize("status", [202, 500, 503, 401, 403, 429])
async def test_unreadable_or_forbidden_robots_disallows_everything(
    status: int, caplog: pytest.LogCaptureFixture
) -> None:
    setup = Setup(respond(status))
    assert await setup.policy.can_fetch("https://example.com/") is False
    assert "robots_unavailable" in caplog.text
    assert f"status {status}" in caplog.text


async def test_network_error_disallows_everything(caplog: pytest.LogCaptureFixture) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    setup = Setup(fail)
    assert await setup.policy.can_fetch("https://example.com/") is False
    assert "ConnectError" in caplog.text


async def test_empty_robots_allows_everything() -> None:
    setup = Setup(respond(200, ""))
    assert await setup.policy.can_fetch("https://example.com/anything") is True


async def test_crawl_delay_for_our_agent_raises_interval() -> None:
    setup = Setup(respond(200, "User-agent: DriftwatchBot\nCrawl-delay: 5\nDisallow:\n"))
    await setup.policy.can_fetch("https://example.com/")
    assert setup.limiter.interval_for("example.com") == 5.0


async def test_crawl_delay_for_other_agent_is_ignored() -> None:
    setup = Setup(respond(200, ROBOTS_TXT))
    await setup.policy.can_fetch("https://example.com/")
    assert setup.limiter.interval_for("example.com") == 1.0


async def test_rules_for_other_agent_do_not_apply_to_us() -> None:
    setup = Setup(respond(200, ROBOTS_TXT))
    assert await setup.policy.can_fetch("https://example.com/jobs") is True


async def test_robots_request_goes_through_rate_limiter() -> None:
    setup = Setup(respond(200, ROBOTS_TXT))
    await setup.policy.can_fetch("https://example.com/")
    await setup.limiter.wait("example.com")
    assert setup.clock.sleeps == [1.0]


def test_robots_url_keeps_scheme_host_and_port() -> None:
    assert robots_url("http://localhost:8000/a/b?q=1#x") == "http://localhost:8000/robots.txt"
