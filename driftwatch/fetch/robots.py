"""robots.txt fetching, caching and rule checks."""

import asyncio
import logging

import httpx

from driftwatch.fetch.ratelimit import DomainRateLimiter, domain_key
from driftwatch.fetch.robots_rules import RobotsRules, Rule, parse_robots
from driftwatch.log import kv

logger = logging.getLogger(__name__)


def robots_url(url: str) -> str:
    """The robots.txt location for the scheme, host and port of a URL."""
    return str(httpx.URL(url).copy_with(path="/robots.txt", query=None, fragment=None))


class RobotsPolicy:
    """Downloads robots.txt once per site per run and answers 'may we fetch this URL?'."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        user_agent: str,
        limiter: DomainRateLimiter,
    ) -> None:
        self._client = client
        self._user_agent = user_agent
        self._limiter = limiter
        self._rules: dict[str, RobotsRules] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def can_fetch(self, url: str) -> bool:
        """True if robots.txt allows our user agent to request this URL."""
        rules = await self._rules_for(url)
        return rules.allows(url)

    async def _rules_for(self, url: str) -> RobotsRules:
        """Return the cached rules for this URL's site, downloading them on first use."""
        location = robots_url(url)
        lock = self._locks.setdefault(location, asyncio.Lock())
        async with lock:
            if location not in self._rules:
                rules = await self._download(location)
                self._apply_crawl_delay(location, rules)
                self._rules[location] = rules
            return self._rules[location]

    async def _download(self, location: str) -> RobotsRules:
        """Fetch robots.txt and turn the response into rules."""
        await self._limiter.wait(domain_key(location))
        try:
            response = await self._client.get(
                location,
                headers={"User-Agent": self._user_agent},
                follow_redirects=True,
            )
        except httpx.HTTPError as exc:
            return self._disallow_all(location, f"network error: {type(exc).__name__}")
        return self._rules_from_response(location, response)

    def _rules_from_response(self, location: str, response: httpx.Response) -> RobotsRules:
        """Apply the status rules: 200 parse, 401/403/429 deny, other 4xx allow, else deny."""
        status = response.status_code
        if status == 200:
            text = response.content.decode("utf-8", errors="replace")
            return parse_robots(text, self._user_agent)
        if status in (401, 403, 429):
            return self._disallow_all(location, f"status {status}")
        if 400 <= status < 500:
            logger.info(kv("robots_missing", url=location, status=status, policy="allow_all"))
            return RobotsRules()
        return self._disallow_all(location, f"status {status}")

    def _disallow_all(self, location: str, reason: str) -> RobotsRules:
        """Be conservative: if we cannot read the rules, we do not crawl the site this run."""
        logger.warning(kv("robots_unavailable", url=location, reason=reason, policy="disallow_all"))
        return RobotsRules([Rule(allow=False, pattern="/")])

    def _apply_crawl_delay(self, location: str, rules: RobotsRules) -> None:
        """Raise the site's rate limit interval if robots.txt sets a Crawl-delay for us."""
        if rules.crawl_delay is None:
            return
        domain = domain_key(location)
        self._limiter.set_min_interval(domain, rules.crawl_delay)
        logger.info(kv("crawl_delay", domain=domain, seconds=self._limiter.interval_for(domain)))
