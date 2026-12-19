# Changelog

## [0.1.0] - 2026-12-19 - Sprint 1: foundation and polite fetching

### Added

- Project setup with uv, ruff, mypy (strict) and pytest; GitHub Actions CI.
- YAML source configs validated with pydantic. Unknown fields, bad values and duplicate URLs are rejected with messages naming the field. `respect_robots: false` is only accepted for localhost and 127.0.0.1.
- Settings from `DRIFTWATCH_DATA_DIR` and `DRIFTWATCH_LOG_LEVEL`.
- robots.txt support: downloaded once per site per run, Crawl-delay raises the domain's interval, and an unreadable robots.txt (5xx, network error, 401/403) disallows the site for the run.
- Per-domain rate limiter and a global concurrency limit.
- Response classification, including block and CAPTCHA pages returned with status 200.
- HTTP fetcher with retries for 429, 5xx and network errors, exponential backoff with full jitter, `Retry-After` support (capped at 60 seconds), and a stop after 3 blocks per domain.
- Conditional requests using stored ETag / Last-Modified values.
- Content-addressed raw storage on local disk, with a `index.jsonl` per source.
- CLI: `driftwatch sources` and `driftwatch fetch <source> [--limit N]`, with a run summary and exit codes.
- Concept docs on polite crawling, retries and backoff, and raw storage.
