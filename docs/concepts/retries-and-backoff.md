# Retries and backoff

Most network failures are temporary, but retrying the wrong thing wastes time and can look like an attack. Driftwatch retries only what is likely to succeed next time.

## What gets retried

`classify()` in `driftwatch/fetch/classify.py` turns every response into a `FetchOutcome`. `HttpFetcher` in `fetch/client.py` then decides using the `RETRYABLE` set:

| Outcome | Retried? | Why |
|---|---|---|
| `rate_limited` (429) | Yes | The server wants us to slow down, not stop |
| `server_error` (5xx) | Yes | Usually overload or a deploy in progress |
| `network_error` (incl. timeouts) | Yes | A dropped connection says nothing about the page |
| `not_found` (404/410) | No | The page isn't there; asking again won't change that |
| `blocked` (403), `captcha` | No | See below |
| `unexpected_status` | No | Something we don't understand; a human should look |
| `disallowed_by_robots`, `skipped` | Never requested | |

`max_retries: 4` means up to four retries after the first attempt, five requests in total.

## Exponential backoff with full jitter

`backoff_delay()` waits a random time between 0 and `min(30s, 1s × 2^(attempt-1))`. The ceiling doubles with each attempt (1s, 2s, 4s, 8s...), so a struggling server gets quickly growing breathing room. The 30-second cap stops waits from growing without limit.

The randomness ("full jitter") matters when many clients fail together: if they all wait exactly 1, 2, 4 seconds, they return in waves and knock the server over again. Tests pass a seeded `random.Random` so results are repeatable.

## Retry-After

When a 429 or 503 includes `Retry-After`, the server has told us when to come back, so we use that instead of guessing. `parse_retry_after()` handles seconds (`"120"`) and HTTP dates.

- A 429 with Retry-After pauses the whole domain (`limiter.push_back()`), since rate limits are usually per client, not per URL.
- If the server asks for more than 60 seconds, we don't sleep. The URL is recorded as `rate_limited` with `retry_after_seconds` set. A visible failure beats a run that silently stalls for an hour.

## Why blocks are never retried

A 403, or a 200 page saying "verify you are human", is a decision by the site, not an accident. Retrying sends more traffic to a site that asked us to stop, and anti-bot systems turn repeated attempts into longer bans.

After `MAX_BLOCKS_PER_DOMAIN` (3) blocked or CAPTCHA responses in one run, `_is_domain_stopped()` makes the rest of that domain's URLs come back as `skipped`, never requested, and `event=domain_stopped` is logged.

Block pages returned with status 200 are detected by phrases in `BLOCK_MARKERS`. A real article about CAPTCHAs would be a false positive. We accept that: a false alarm costs a human a minute, while a block page stored as real data breaks the core rule.

## Interview questions

**Why add jitter to exponential backoff?**
Without it, clients that failed together retry together, in waves that hit the server at the same moments. Random waits spread the load out. Full jitter, a random wait between zero and the ceiling, spreads it the most.

**Why not retry a 403?**
It's an answer, not a glitch. Asking again adds load to a site that refused us and can turn a soft block into a ban. We record it and stop after three per domain.

**What do you do with Retry-After: 3600?**
We honour it by not requesting again before then. But we don't make the whole run wait an hour: the URL is reported as rate_limited with the wait recorded, the domain is paused for up to 60 seconds, and the exit code shows the run wasn't clean.
