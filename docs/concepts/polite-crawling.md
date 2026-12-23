# Polite crawling

A crawler uses someone else's server. Being polite means following the site's rules, saying who you are, and never sending more load than a careful human would.

## robots.txt

Before requesting any page, `RobotsPolicy.can_fetch()` in `driftwatch/fetch/robots.py` checks the site's `/robots.txt`. It's downloaded once per site (scheme, host and port) per run and cached. A lock per site makes sure that four concurrent requests to a new site cause one robots.txt download, not four.

What the response means:

| robots.txt response | Policy |
|---|---|
| 200 | Parse and follow the rules |
| 404, 410, other 4xx | No rules, everything allowed |
| 401, 403 | Disallow everything (the site restricts bots) |
| 429 | Disallow everything for this run (we are asked to slow down, so we stop) |
| 5xx, network error, anything else such as 202 | Disallow everything for this run, and log why |

For 5xx: if we can't read the rules, we don't know what's allowed, and the server is already struggling. Losing one run is cheap; ignoring a site's rules is not.

A disallowed URL gets the outcome `disallowed_by_robots` and is never requested.

A `202` is not an answer: some sites send it with a bot check instead of the file. Reading that as "no rules" would allow everything.

### Redirects

A page can redirect to a URL that robots.txt forbids. `HttpFetcher` therefore follows redirects itself (`_get()` in `client.py`), at most 10 per request. Every target is checked against the robots.txt of its own site and waits for that site's rate limit. A forbidden target gives `disallowed_by_robots`.

`respect_robots: false` only ever covers localhost. If a local page redirects to another site, that site's robots.txt still counts.

### Matching rules

`driftwatch/fetch/robots_rules.py` follows RFC 9309, the robots.txt standard:

- The groups that name our bot apply. Only if there are none, the `*` groups do.
- `*` matches any text and a final `$` marks the end of the URL.
- The longest matching pattern decides, whatever the order of the lines. If an `Allow` and a `Disallow` are equally long, `Allow` wins.
- Paths are brought to one spelling first, so `/café` and `/caf%C3%A9` match the same rule.

Python's `urllib.robotparser` isn't used, because the version in Python 3.12 reads `*` in a path as a plain character. That fails in both directions: it refused the Hacker News API (`Allow: /*.json$`, `Disallow: /`) and allowed pages that `Disallow: /*/media/oembed` forbids.

## Following links

A source with a `follow` block fetches its `urls` first, treats them as lists, and then fetches the pages they link to (`collect_links()` in `driftwatch/extract/links.py`):

- **One level deep.** Links on the followed pages are never followed, so a crawl can't spread.
- **A hard limit.** `max_pages` has no default: every source has to say how many pages it may fetch. Links beyond it are counted in the summary.
- **Same host only.** Links to other hosts are counted and skipped. The rule is about links: a page that redirects to another host is still fetched if robots.txt there allows it.
- **No silent stop.** A list that can't be fetched or read, or has no usable links, fails the run. An empty crawl would otherwise look like a success.

PDFs follow the same rules: only from valid records, only from the page's own host, and at most `pdf.max_files` per run. `--limit` caps lists, pages and PDFs together.

IDs that go into a URL template are percent-encoded, so an ID like `../admin` can't lead to another path.

`extract` works the links out again from the stored list instead of saving them separately. It needs no network, and it always uses the pages that belong to the newest list.

## User-Agent

Every request, including robots.txt, sends the `user_agent` from the source config (`build_client()` in `client.py`). The format `DriftwatchBot/0.1 (+https://github.com/...)` tells site owners what we are and where to complain. robots.txt rules are matched against the part before the `/`.

## Rate limiting

`DomainRateLimiter` in `fetch/ratelimit.py` guarantees a minimum interval between requests to the same host. Each host has its own `asyncio.Lock`. Inside the lock, `wait()` sleeps until the host's next allowed time, then books the next slot as `now + interval`. Because the check and the booking happen under the same lock, two tasks can never both see a free slot. Other hosts use other locks, so they never block each other.

It uses `time.monotonic()`, which only moves forward. Wall-clock time can jump when the system clock is adjusted. The clock and the sleep function can be swapped, so tests check exact waits without really sleeping.

On top of that, an `asyncio.Semaphore` in `HttpFetcher` caps how many requests are in flight overall (`max_concurrency`).

## Crawl-delay

If robots.txt sets a `Crawl-delay` for our bot (or for `*`), `_apply_crawl_delay()` calls `limiter.set_min_interval()`. That can only raise the interval, never lower it. A site asking for 5 seconds gets 5 seconds, even though our config says 1.

## Trade-offs

- Treating robots.txt 5xx as "disallow" can lose a run's data when a site has a short outage. We accept that.
- Rate limits are per host, so `a.example.com` and `b.example.com` are limited separately even if they share a server.

## Interview questions

**Why disallow everything when robots.txt returns 500?**
We can't know the rules, and the server is already having trouble. Treating "couldn't check" as "allowed" would make us impolite exactly when the site is weakest. Missing one run is the cheaper mistake.

**How does your rate limiter stay correct with concurrent tasks?**
Each domain has an asyncio lock. Checking the next free slot and booking it both happen inside the lock, so no two tasks can take the same slot. asyncio locks are first-come, first-served, so waiting tasks go in order.

**Why time.monotonic instead of time.time?**
Wall-clock time can jump backwards or forwards when the system clock is corrected, which would create a huge wait or none at all. Monotonic time only moves forward, so intervals are always measured correctly.
