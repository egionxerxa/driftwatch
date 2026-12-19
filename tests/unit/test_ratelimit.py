"""Tests for the per-domain rate limiter."""

import asyncio

from driftwatch.fetch.ratelimit import DomainRateLimiter, domain_key
from tests.fakes import FakeClock


def make_limiter(clock: FakeClock, interval: float = 1.0) -> DomainRateLimiter:
    return DomainRateLimiter(interval, clock=clock, sleep=clock.sleep)


async def test_first_request_does_not_wait() -> None:
    clock = FakeClock()
    await make_limiter(clock).wait("example.com")
    assert clock.sleeps == []


async def test_two_requests_to_one_domain_are_spaced() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock)
    await limiter.wait("example.com")
    await limiter.wait("example.com")
    assert clock.sleeps == [1.0]


async def test_no_wait_when_interval_already_passed() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock)
    await limiter.wait("example.com")
    clock.now += 5
    await limiter.wait("example.com")
    assert clock.sleeps == []


async def test_concurrent_requests_are_spaced_in_turn() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock)
    start_times: list[float] = []

    async def request() -> None:
        await limiter.wait("example.com")
        start_times.append(clock.now)

    await asyncio.gather(request(), request(), request())
    assert start_times == [100.0, 101.0, 102.0]


async def test_different_domains_do_not_block_each_other() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock)
    await asyncio.gather(limiter.wait("a.com"), limiter.wait("b.com"), limiter.wait("c.com"))
    assert clock.sleeps == []


async def test_set_min_interval_only_raises() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock)
    limiter.set_min_interval("example.com", 5.0)
    limiter.set_min_interval("example.com", 0.5)
    assert limiter.interval_for("example.com") == 5.0
    assert limiter.interval_for("other.com") == 1.0


async def test_raised_interval_is_enforced() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock)
    limiter.set_min_interval("example.com", 5.0)
    await limiter.wait("example.com")
    await limiter.wait("example.com")
    assert clock.sleeps == [5.0]


async def test_push_back_delays_the_next_request() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock)
    await limiter.wait("example.com")
    limiter.push_back("example.com", 30.0)
    await limiter.wait("example.com")
    assert clock.sleeps == [30.0]


async def test_push_back_never_shortens_an_existing_wait() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock)
    limiter.push_back("example.com", 30.0)
    limiter.push_back("example.com", 2.0)
    await limiter.wait("example.com")
    assert clock.sleeps == [30.0]


def test_domain_key_uses_lowercase_host() -> None:
    assert domain_key("https://Example.COM:8443/path?q=1") == "example.com"
