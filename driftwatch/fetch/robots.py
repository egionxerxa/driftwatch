"""robots.txt fetching, caching and rule checks."""

import asyncio
import logging
from urllib.robotparser import RobotFileParser

import httpx

from driftwatch.fetch.ratelimit import DomainRateLimiter, domain_key
from driftwatch.log import kv

logger = logging.getLogger(__name__)

DISALLOW_ALL = ["User-agent: *", "Disallow: /"]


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
        self._parsers: dict[str, RobotFileParser] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def can_fetch(self, url: str) -> bool:
        """True if robots.txt allows our user agent to request this URL."""
        parser = await self._parser_for(url)
        return parser.can_fetch(self._user_agent, url)

    async def _parser_for(self, url: str) -> RobotFileParser:
        """Return the cached parser for this URL's site, downloading it on first use."""
        location = robots_url(url)
        lock = self._locks.setdefault(location, asyncio.Lock())
        async with lock:
            if location not in self._parsers:
                parser = await self._download(location)
                self._apply_crawl_delay(location, parser)
                self._parsers[location] = parser
            return self._parsers[location]

    async def _download(self, location: str) -> RobotFileParser:
        """Fetch robots.txt and turn the response into a parser."""
        await self._limiter.wait(domain_key(location))
        try:
            response = await self._client.get(
                location,
                headers={"User-Agent": self._user_agent},
                follow_redirects=True,
            )
        except httpx.HTTPError as exc:
            return self._disallow_all(location, f"network error: {type(exc).__name__}")
        return self._parser_from_response(location, response)

    def _parser_from_response(self, location: str, response: httpx.Response) -> RobotFileParser:
        """Apply the status rules: 2xx parse, 401/403 deny, other 4xx allow, else deny."""
        status = response.status_code
        if 200 <= status < 300:
            return _parse(response.content.decode("utf-8", errors="replace").splitlines())
        if status in (401, 403):
            return self._disallow_all(location, f"status {status}")
        if 400 <= status < 500:
            logger.info(kv("robots_missing", url=location, status=status, policy="allow_all"))
            return _parse([])
        return self._disallow_all(location, f"status {status}")

    def _disallow_all(self, location: str, reason: str) -> RobotFileParser:
        """Be conservative: if we cannot read the rules, we do not crawl the site this run."""
        logger.warning(kv("robots_unavailable", url=location, reason=reason, policy="disallow_all"))
        return _parse(DISALLOW_ALL)

    def _apply_crawl_delay(self, location: str, parser: RobotFileParser) -> None:
        """Raise the site's rate limit interval if robots.txt sets a Crawl-delay for us."""
        delay = parser.crawl_delay(self._user_agent)
        if delay is None:
            return
        domain = domain_key(location)
        self._limiter.set_min_interval(domain, float(delay))
        logger.info(kv("crawl_delay", domain=domain, seconds=self._limiter.interval_for(domain)))


def _parse(lines: list[str]) -> RobotFileParser:
    """Build a parser from robots.txt lines without letting it do its own HTTP."""
    parser = RobotFileParser()
    parser.parse(lines)
    return parser
