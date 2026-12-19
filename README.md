# Driftwatch

A correctness-first web crawling and extraction engine. You describe a website in a YAML file, and Driftwatch fetches it politely and keeps the raw pages so they can be processed later.

**Core rule: silently wrong data is worse than a crash.** When something looks off (a block page, a robots.txt we can't read, a broken config), Driftwatch stops or reports it. It never quietly carries on.

## Status: Sprint 1 – foundation and polite fetching

What works today:

- Source configs in YAML, validated at startup. A bad field fails with a message that names it.
- Polite fetching: robots.txt (including Crawl-delay), a fixed User-Agent, a minimum interval between requests to the same domain, and a global concurrency limit.
- Retries only for temporary failures (429, 5xx, network errors, timeouts), with exponential backoff, full jitter and support for `Retry-After`.
- Detection of block and CAPTCHA pages, even when they come back as `200 OK`. After 3 blocks from one domain, the rest of that domain is skipped.
- Conditional requests (`If-None-Match` / `If-Modified-Since`), so unchanged pages come back as `304` and aren't downloaded again.
- Content-addressed raw storage on local disk, plus an `index.jsonl` per source.
- A CLI with `driftwatch sources` and `driftwatch fetch`.

What doesn't exist yet: HTML parsing, extraction, validation, MongoDB, change tracking and everything else in the roadmap below.

## Quick start

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/egionxerxa/driftwatch.git
cd driftwatch
uv sync
uv run driftwatch sources
uv run driftwatch fetch example_site
```

Example output:

```
Driftwatch fetch  source=example_site
  urls 1 | ok 1 | not modified 0 | not found 0 | blocked 0 | robots disallowed 0
  stored 1 new raw documents (0 duplicate content skipped)
```

Run it again and the page comes back as `not modified 1`, because the server answered our conditional request with `304`.

Options: `--limit N` fetches only the first N URLs. `--sources-dir PATH` reads configs from another folder.

Exit codes: `0` if every URL ended as ok, not modified or not found; `1` if anything was blocked, errored, skipped or disallowed by robots.txt; `2` if the config or setup is invalid.

### Settings

Driftwatch reads environment variables (see `.env.example`):

| Variable | Default | Meaning |
|---|---|---|
| `DRIFTWATCH_DATA_DIR` | `./data` | Where raw pages and fetch state are written |
| `DRIFTWATCH_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |

A `.env` file is not loaded automatically. Use `uv run --env-file .env driftwatch ...` if you want one.

### Writing a source

```yaml
name: example_site            # must match the file name: sources/example_site.yaml
description: Small example source used for development
user_agent: "DriftwatchBot/0.1 (+https://github.com/egionxerxa/driftwatch)"
urls:
  - https://example.com/
fetch:
  min_interval_seconds: 1.0   # per domain
  max_concurrency: 4
  timeout_seconds: 20
  max_retries: 4              # retries after the first attempt
  respect_robots: true        # false is only accepted for localhost / 127.0.0.1
```

Unknown fields are rejected, so a typo can't be silently ignored.

## Roadmap

- [x] **Sprint 1:** project setup, config validation, polite fetching, raw storage, CLI, tests, CI
- [ ] **Sprint 2:** HTML parsing, config-driven extraction, validation and quarantine, MongoDB storage, first end-to-end run
- [ ] **Sprint 3:** versioning, change detection, deduplication, run reports with health checks
- [ ] **Sprint 4:** PDF extraction, real source packs (Hacker News jobs via API, an EU regulatory source)
- [ ] **Sprint 5:** LLM-assisted extraction with grounding checks, accuracy evaluation
- [ ] **Sprint 6:** Docker, GCP Cloud Run jobs, cloud blob storage, deploy pipeline

## Project layout

```
driftwatch/
  cli.py            typer app: `sources`, `fetch`
  config.py         SourceConfig + Settings (pydantic), YAML loading
  models.py         FetchOutcome, FetchResult, RawDocument
  errors.py         exception classes
  log.py            key=value logging
  fetch/
    robots.py       robots.txt download, cache and Crawl-delay
    ratelimit.py    per-domain minimum interval
    classify.py     HTTP response -> FetchOutcome
    client.py       HttpFetcher: retries, backoff, conditional requests
    runner.py       one fetch run: fetch, store, count
  store/
    blobs.py        BlobStore protocol, LocalBlobStore, raw index
    state.py        ETag / Last-Modified per URL
sources/            one YAML file per website
tests/unit/         offline tests (httpx.MockTransport, fake clock)
docs/concepts/      design notes
```

Data written at runtime (ignored by git):

```
data/raw/{source}/{sha256[:2]}/{sha256}.{ext}   raw response bodies
data/raw/{source}/index.jsonl                   one line per stored URL
data/state/{source}.json                        validators for conditional requests
```

## Design notes

- [Polite crawling](docs/concepts/polite-crawling.md)
- [Retries and backoff](docs/concepts/retries-and-backoff.md)
- [Raw storage](docs/concepts/raw-storage.md)

## Development

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
```

All tests run offline in about a second. CI runs the same four commands on every push and pull request.

## License

MIT
