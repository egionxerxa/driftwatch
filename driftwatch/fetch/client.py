"""The polite HTTP fetcher: robots, rate limits, retries and conditional requests."""

import asyncio
import logging
import random
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

from driftwatch.config import LOCAL_HOSTS, SourceConfig
from driftwatch.fetch.classify import classify, header_value
from driftwatch.fetch.ratelimit import Clock, DomainRateLimiter, Sleep, domain_key
from driftwatch.fetch.robots import RobotsPolicy
from driftwatch.log import kv
from driftwatch.models import FetchOutcome, FetchResult
from driftwatch.store.state import Validators

logger = logging.getLogger(__name__)

RETRYABLE = frozenset(
    {FetchOutcome.RATE_LIMITED, FetchOutcome.SERVER_ERROR, FetchOutcome.NETWORK_ERROR}
)
BLOCKING = frozenset({FetchOutcome.BLOCKED, FetchOutcome.CAPTCHA})
MAX_BLOCKS_PER_DOMAIN = 3
BASE_DELAY_SECONDS = 1.0
MAX_DELAY_SECONDS = 30.0
MAX_RETRY_AFTER_SECONDS = 60.0
MAX_REDIRECTS = 10


def build_client(
    config: SourceConfig, transport: httpx.AsyncBaseTransport | None = None
) -> httpx.AsyncClient:
    """An httpx client with our User-Agent and timeouts; HttpFetcher follows redirects itself."""
    timeout = config.fetch.timeout_seconds
    return httpx.AsyncClient(
        headers={"User-Agent": config.user_agent},
        timeout=httpx.Timeout(timeout, connect=min(10.0, timeout)),
        transport=transport,
    )


def backoff_delay(attempt: int, rng: random.Random) -> float:
    """Exponential backoff with full jitter: uniform(0, min(cap, base * 2^(attempt-1)))."""
    ceiling = min(MAX_DELAY_SECONDS, BASE_DELAY_SECONDS * 2 ** (attempt - 1))
    return rng.uniform(0, ceiling)


def parse_retry_after(value: str | None, now: datetime) -> float | None:
    """Seconds to wait from a Retry-After header (delta-seconds or HTTP date), or None."""
    if value is None:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        return None
    return max(0.0, (when - now).total_seconds())


def conditional_headers(validators: Validators | None) -> dict[str, str]:
    """If-None-Match / If-Modified-Since from what we stored last time."""
    headers: dict[str, str] = {}
    if validators is None:
        return headers
    if validators.etag:
        headers["If-None-Match"] = validators.etag
    if validators.last_modified:
        headers["If-Modified-Since"] = validators.last_modified
    return headers


class RedirectDisallowed(Exception):
    """A page redirected to a URL that robots.txt forbids."""


class HttpFetcher:
    """Fetches single URLs politely and reports exactly what happened."""

    def __init__(
        self,
        config: SourceConfig,
        client: httpx.AsyncClient,
        *,
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
        rng: random.Random | None = None,
    ) -> None:
        self._config = config
        self._client = client
        self._clock = clock
        self._sleep = sleep
        self._rng = rng or random.Random()
        self.limiter = DomainRateLimiter(config.fetch.min_interval_seconds, clock, sleep)
        self._robots = RobotsPolicy(client, config.user_agent, self.limiter)
        self._semaphore = asyncio.Semaphore(config.fetch.max_concurrency)
        self._block_counts: dict[str, int] = {}

    async def fetch(self, url: str, validators: Validators | None = None) -> FetchResult:
        """Fetch one URL: robots check, then rate-limited attempts with retries."""
        started = self._clock()
        async with self._semaphore:
            if not await self._is_allowed(url):
                result = self._result_without_response(
                    url, FetchOutcome.DISALLOWED_BY_ROBOTS, 0, started
                )
            else:
                result = await self._fetch_with_retries(url, validators, started)
        logger.info(
            kv(
                "fetch",
                url=url,
                outcome=result.outcome,
                status=result.status_code,
                attempts=result.attempt_count,
                elapsed_ms=result.elapsed_ms,
            )
        )
        return result

    async def _fetch_with_retries(
        self, url: str, validators: Validators | None, started: float
    ) -> FetchResult:
        """Retry only transient failures, waiting longer each time."""
        domain = domain_key(url)
        attempt = 0
        while True:
            if self._is_domain_stopped(domain):
                return self._result_without_response(url, FetchOutcome.SKIPPED, attempt, started)
            await self.limiter.wait(domain)
            if self._is_domain_stopped(domain):
                return self._result_without_response(url, FetchOutcome.SKIPPED, attempt, started)
            attempt += 1
            result = await self._attempt(url, validators, attempt, started)
            self._count_block(domain, result.outcome)
            self._pause_domain_if_rate_limited(domain, result)
            if result.outcome not in RETRYABLE or attempt > self._config.fetch.max_retries:
                return result
            delay = self._retry_delay(attempt, result)
            if delay is None:
                return result
            logger.info(kv("retry", url=url, outcome=result.outcome, attempt=attempt, delay=delay))
            await self._sleep(delay)

    def _pause_domain_if_rate_limited(self, domain: str, result: FetchResult) -> None:
        """A 429 with Retry-After applies to the whole domain, not just this URL."""
        if result.outcome is FetchOutcome.RATE_LIMITED and result.retry_after_seconds is not None:
            pause = min(result.retry_after_seconds, MAX_RETRY_AFTER_SECONDS)
            self.limiter.push_back(domain, pause)

    def _retry_delay(self, attempt: int, result: FetchResult) -> float | None:
        """Honor Retry-After if given; None means the server asked us to wait too long."""
        if result.retry_after_seconds is None:
            return backoff_delay(attempt, self._rng)
        if result.retry_after_seconds > MAX_RETRY_AFTER_SECONDS:
            logger.warning(
                kv("retry_after_too_long", url=result.url, seconds=result.retry_after_seconds)
            )
            return None
        return result.retry_after_seconds

    async def _attempt(
        self, url: str, validators: Validators | None, attempt: int, started: float
    ) -> FetchResult:
        """Send one request and turn the response, or the failure, into a FetchResult."""
        try:
            response = await self._get(url, conditional_headers(validators))
        except RedirectDisallowed as exc:
            logger.warning(kv("redirect_disallowed", url=url, target=exc))
            return self._result_without_response(
                url, FetchOutcome.DISALLOWED_BY_ROBOTS, attempt, started
            )
        except httpx.HTTPError as exc:
            logger.warning(kv("network_error", url=url, error=type(exc).__name__))
            return self._result_without_response(url, FetchOutcome.NETWORK_ERROR, attempt, started)
        outcome = classify(response.status_code, response.headers, response.text)
        return FetchResult(
            url=url,
            final_url=str(response.url),
            status_code=response.status_code,
            outcome=outcome,
            content_type=header_value(response.headers, "content-type"),
            etag=header_value(response.headers, "etag"),
            last_modified=header_value(response.headers, "last-modified"),
            retry_after_seconds=parse_retry_after(
                header_value(response.headers, "retry-after"), datetime.now(UTC)
            ),
            attempt_count=attempt,
            elapsed_ms=self._elapsed_ms(started),
            fetched_at=datetime.now(UTC),
            body=response.content if outcome is FetchOutcome.OK else None,
        )

    async def _get(self, url: str, headers: dict[str, str]) -> httpx.Response:
        """Send a GET and follow redirects, each checked and rate limited like any other URL."""
        response = await self._client.get(url, headers=headers, follow_redirects=False)
        for _ in range(MAX_REDIRECTS):
            if response.next_request is None:
                return response
            target = str(response.next_request.url)
            if not await self._is_allowed(target):
                raise RedirectDisallowed(target)
            await self.limiter.wait(domain_key(target))
            response = await self._client.send(response.next_request, follow_redirects=False)
        if response.next_request is None:
            return response
        raise httpx.TooManyRedirects("too many redirects", request=response.next_request)

    async def _is_allowed(self, url: str) -> bool:
        """Check robots.txt; the config can only switch that off for our own local servers."""
        if not self._config.fetch.respect_robots and domain_key(url) in LOCAL_HOSTS:
            return True
        return await self._robots.can_fetch(url)

    def _result_without_response(
        self, url: str, outcome: FetchOutcome, attempts: int, started: float
    ) -> FetchResult:
        """A result for a URL with no HTTP response to describe."""
        return FetchResult(
            url=url,
            final_url=url,
            outcome=outcome,
            attempt_count=attempts,
            elapsed_ms=self._elapsed_ms(started),
            fetched_at=datetime.now(UTC),
        )

    def _count_block(self, domain: str, outcome: FetchOutcome) -> None:
        """Count blocks per domain and log loudly when we give up on one."""
        if outcome not in BLOCKING:
            return
        self._block_counts[domain] = self._block_counts.get(domain, 0) + 1
        if self._block_counts[domain] == MAX_BLOCKS_PER_DOMAIN:
            logger.error(kv("domain_stopped", domain=domain, blocks=MAX_BLOCKS_PER_DOMAIN))

    def _is_domain_stopped(self, domain: str) -> bool:
        """True once a domain has blocked us MAX_BLOCKS_PER_DOMAIN times this run."""
        return self._block_counts.get(domain, 0) >= MAX_BLOCKS_PER_DOMAIN

    def _elapsed_ms(self, started: float) -> int:
        return max(0, round((self._clock() - started) * 1000))
