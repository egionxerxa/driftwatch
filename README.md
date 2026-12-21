# Driftwatch

A correctness-first web crawling and extraction engine. You describe a website in a YAML file, and Driftwatch fetches it politely, keeps the raw pages, and turns them into validated records in MongoDB.

**Core rule: silently wrong data is worse than a crash.** When something looks off (a block page, a robots.txt we can't read, a broken config, a price it can't read with certainty), Driftwatch stops, quarantines or reports it. It never quietly carries on.

## Status: Sprint 2 – extraction, validation and MongoDB

What works today:

- Source configs in YAML, validated at startup. A bad field fails with a message that names it.
- Polite fetching: robots.txt (including Crawl-delay), a fixed User-Agent, a minimum interval between requests to the same domain, and a global concurrency limit.
- Retries only for temporary failures (429, 5xx, network errors, timeouts), with exponential backoff, full jitter and support for `Retry-After`.
- Detection of block and CAPTCHA pages, even when they come back as `200 OK`. After 3 blocks from one domain, the rest of that domain is skipped.
- Conditional requests (`If-None-Match` / `If-Modified-Since`), so unchanged pages come back as `304` and aren't downloaded again.
- Content-addressed raw storage on local disk, plus an `index.jsonl` per source.
- Config-driven extraction with CSS selectors: an item selector, typed fields (`string`, `int`, `decimal`, `url`, `date`), a record key, and rules (`required`, `pattern`, `min`, `max`).
- Strict validation. An item with a missing, ambiguous or unreadable field goes to quarantine with every reason, never into the records.
- Drift detection: a page where the item selector matches nothing, or a required field is missing on most items, fails the run.
- Records, quarantine and fetch state in MongoDB, written as idempotent upserts.
- A CLI with `driftwatch sources`, `fetch`, `extract` and `run`.

What doesn't exist yet: versioning and change tracking, PDFs, LLM extraction and everything else in the roadmap below.

## Quick start

Requires Python 3.12, [uv](https://docs.astral.sh/uv/) and Docker (for MongoDB).

```bash
git clone https://github.com/egionxerxa/driftwatch.git
cd driftwatch
uv sync
docker compose up -d
uv run driftwatch sources
uv run driftwatch run books_toscrape
```

Example output:

```
Driftwatch fetch  source=books_toscrape
  urls 3 | ok 3 | not modified 0 | not found 0 | blocked 0 | robots disallowed 0
  stored 3 new raw documents (0 duplicate content skipped)
Driftwatch extract  source=books_toscrape
  pages 3 | records 60 (new 60, seen before 0) | quarantined 0 (0.0%)
```

Run it again and the pages come back as `not modified 3`, and the 60 records as `seen before`.

If something else already uses port 27017, start MongoDB on another port and point Driftwatch at it:

```bash
DRIFTWATCH_MONGO_PORT=27018 docker compose up -d
export DRIFTWATCH_MONGO_URI=mongodb://localhost:27018
```

### Commands

| Command | What it does |
|---|---|
| `driftwatch sources` | List configured sources |
| `driftwatch fetch <source>` | Fetch the URLs and store raw pages |
| `driftwatch extract <source>` | Extract records from the latest raw copy of each URL |
| `driftwatch run <source>` | `fetch`, then `extract` |

Options: `--limit N` fetches only the first N URLs (`fetch`, `run`). `--sources-dir PATH` reads configs from another folder.

Exit codes:

- `0`: every URL ended as ok, not modified or not found, and extraction had no failed pages, no drift and quarantine within the limit.
- `1`: anything was blocked, errored, skipped or disallowed by robots.txt, or extraction found drift, unreadable pages or too much quarantine.
- `2`: the config or setup is invalid, including a MongoDB that can't be reached.

### Settings

Driftwatch reads environment variables (see `.env.example`):

| Variable | Default | Meaning |
|---|---|---|
| `DRIFTWATCH_DATA_DIR` | `./data` | Where raw pages are written |
| `DRIFTWATCH_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `DRIFTWATCH_MONGO_URI` | `mongodb://localhost:27017` | MongoDB connection string |
| `DRIFTWATCH_MONGO_DB` | `driftwatch` | Database name |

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
extract:
  item_selector: article.product_pod   # one match per record
  key: [url]                  # fields that identify a record across runs
  max_quarantine_ratio: 0.05  # fail the run if more than 5% of items are rejected
  fields:
    url:
      selector: h3 a          # CSS, relative to the item; omit to read the item itself
      attr: href              # omit to read the text
      type: url               # string, int, decimal, url or date
    price:
      selector: p.price_color
      type: decimal
      min: 0                  # min / max only for int and decimal
      pattern: "£\\d+\\.\\d{2}"  # must match the whole raw text
    published:
      selector: time
      type: date
      date_format: "%d %B %Y" # ISO 8601 if omitted
      required: false         # fields are required by default
```

Unknown fields are rejected, so a typo can't be silently ignored. Selectors, patterns and date formats are checked when the config loads. See [Extraction and validation](docs/concepts/extraction-and-validation.md) for exactly what each rule accepts.

## Roadmap

- [x] **Sprint 1:** project setup, config validation, polite fetching, raw storage, CLI, tests, CI
- [x] **Sprint 2:** HTML parsing, config-driven extraction, validation and quarantine, MongoDB storage, first end-to-end run
- [ ] **Sprint 3:** versioning, change detection, deduplication, run reports with health checks
- [ ] **Sprint 4:** PDF extraction, real source packs (Hacker News jobs via API, an EU regulatory source)
- [ ] **Sprint 5:** LLM-assisted extraction with grounding checks, accuracy evaluation
- [ ] **Sprint 6:** Docker, GCP Cloud Run jobs, cloud blob storage, deploy pipeline

## Project layout

```
driftwatch/
  cli.py            typer app: `sources`, `fetch`, `extract`, `run`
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
  extract/
    spec.py         ExtractConfig + FieldSpec, checked at load time
    html.py         charset decoding, items and raw field values
    validate.py     type conversion, rules, quarantine reasons, drift
    runner.py       one extract run: latest raw pages -> records + quarantine
  store/
    blobs.py        BlobStore protocol, LocalBlobStore, raw index
    state.py        ETag / Last-Modified per URL, StateStore protocol
    records.py      Record, QuarantinedRecord, RecordStore protocol
    mongo.py        MongoStore: records, quarantine, fetch_state
sources/            one YAML file per website
tests/unit/         offline tests (httpx.MockTransport, fake clock, in-memory store)
tests/integration/  MongoStore against a real MongoDB
docs/concepts/      design notes
```

Data written at runtime (ignored by git):

```
data/raw/{source}/{sha256[:2]}/{sha256}.{ext}   raw response bodies
data/raw/{source}/index.jsonl                   one line per stored URL
```

MongoDB collections: `records`, `quarantine` and `fetch_state`. See [MongoDB storage](docs/concepts/mongodb-storage.md).

## Design notes

- [Polite crawling](docs/concepts/polite-crawling.md)
- [Retries and backoff](docs/concepts/retries-and-backoff.md)
- [Raw storage](docs/concepts/raw-storage.md)
- [Extraction and validation](docs/concepts/extraction-and-validation.md)
- [MongoDB storage](docs/concepts/mongodb-storage.md)

## Development

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
```

Unit tests run offline in about two seconds. The MongoDB integration tests are skipped unless `DRIFTWATCH_TEST_MONGO_URI` is set:

```bash
docker compose up -d
DRIFTWATCH_TEST_MONGO_URI=mongodb://localhost:27017 uv run pytest
```

CI runs the same four commands on every push and pull request, with a MongoDB service so the integration tests run too.

## License

MIT
