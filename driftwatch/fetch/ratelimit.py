"""Per-domain rate limiting with an injectable clock."""

import asyncio
import time
from collections.abc import Awaitable, Callable

import httpx

Clock = Callable[[], float]
Sleep = Callable[[float], Awaitable[None]]


def domain_key(url: str) -> str:
    """The host a URL belongs to; rate limits and block counts are kept per host."""
    return httpx.URL(url).host.lower()


class DomainRateLimiter:
    """Guarantees a minimum interval between requests to the same domain.

    Each domain has its own lock, so waiting on one domain never delays another.
    """

    def __init__(
        self,
        min_interval_seconds: float,
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._default_interval = min_interval_seconds
        self._clock = clock
        self._sleep = sleep
        self._intervals: dict[str, float] = {}
        self._next_allowed: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def interval_for(self, domain: str) -> float:
        """The minimum interval currently enforced for a domain."""
        return self._intervals.get(domain, self._default_interval)

    def set_min_interval(self, domain: str, seconds: float) -> None:
        """Raise a domain's interval (e.g. for Crawl-delay); it is never lowered."""
        self._intervals[domain] = max(self.interval_for(domain), seconds)

    def push_back(self, domain: str, seconds: float) -> None:
        """Hold off every request to a domain for a while, e.g. after a 429."""
        until = self._clock() + seconds
        self._next_allowed[domain] = max(self._next_allowed.get(domain, until), until)

    async def wait(self, domain: str) -> None:
        """Return once a request to this domain is allowed, and reserve that slot."""
        lock = self._locks.setdefault(domain, asyncio.Lock())
        async with lock:
            while (delay := self._next_allowed.get(domain, 0.0) - self._clock()) > 0:
                await self._sleep(delay)
            self._next_allowed[domain] = self._clock() + self.interval_for(domain)
