# Driftwatch

A correctness-first web crawling and extraction engine. You describe a website in a YAML file, and Driftwatch fetches it politely, keeps the raw pages, turns them into validated records in MongoDB, and tracks how those records change.

**Core rule: silently wrong data is worse than a crash.** When something looks off (a block page, a robots.txt we can't read, a broken config, a price it can't read with certainty), Driftwatch stops, quarantines or reports it. It never quietly carries on.

## Status: Sprint 5 – facts from PDFs, each one proven

What works today:

- Source configs in YAML, validated at startup. A bad field fails with a message that names it.
- Polite fetching: robots.txt (including wildcards and Crawl-delay), a fixed User-Agent, a minimum interval between requests to the same domain, and a global concurrency limit.
- Retries only for temporary failures (429, 5xx, network errors, timeouts), with exponential backoff, full jitter and support for `Retry-After`.
- Detection of block and CAPTCHA pages, even when they come back as `200 OK`. After 3 blocks from one domain, the rest of that domain is skipped.
- Conditional requests (`If-None-Match` / `If-Modified-Since`), so unchanged pages come back as `304` and aren't downloaded again.
- Content-addressed raw storage on local disk, plus an `index.jsonl` per source.
- Config-driven extraction with CSS selectors: an item selector, typed fields (`string`, `int`, `decimal`, `url`, `date`), a record key, and rules (`required`, `pattern`, `min`, `max`).
- JSON pages and APIs, read with simple paths such as `$.jobs[*]` and checked by the same rules.
- Links followed from a list to its detail pages: one level, same host only, with a hard page limit.
- PDFs linked from a record: downloaded, read page by page and stored. Scanned, encrypted, damaged and garbled ones are reported with a reason.
- Fixed words turned into values (`star-rating Three` into `3`) and numbers in English or European format (`1,234.56` or `1.234,56`).
- Facts from PDF text, such as who asked for a document. Each one needs a quote that is really on the page, or it's rejected. Fixed rules find them; a free model on your own computer can be asked about the rest.
- Accuracy measured on 20 hand-checked documents.
- Strict validation. An item with a missing, ambiguous or unreadable field goes to quarantine with every reason, never into the records.
- Drift detection: a page where the item selector matches nothing, or a required field is missing on most items, fails the run.
- Records, quarantine and fetch state in MongoDB, written as idempotent upserts.
- Version history: every difference in a record is kept with its old and new values.
- Vanished records are marked as gone, but only when a complete fetch run proves it.
- Runs where suspiciously many records changed or vanished are held back until you accept them.
- A saved report for every run.
- A CLI with `driftwatch sources`, `fetch`, `extract`, `run`, `facts`, `evaluate`, `report` and `changes`.

What doesn't exist yet: OCR for scanned PDFs and everything else in the roadmap below.

## Quick start

Requires Python 3.12, [uv](https://docs.astral.sh/uv/) and Docker (for MongoDB).

```bash
git clone https://github.com/egionxerxa/driftwatch.git
cd driftwatch
uv sync
docker compose up -d
uv run driftwatch sources
uv run driftwatch run books_toscrape
uv run driftwatch run hackernews_jobs
uv run driftwatch run edpb_documents
uv run driftwatch facts edpb_documents
```

Example output:

```
Driftwatch fetch  source=books_toscrape
  urls 3 | ok 3 | not modified 0 | not found 0 | blocked 0 | robots disallowed 0
  stored 3 new raw documents (0 duplicate content skipped)
Driftwatch extract  source=books_toscrape
  pages 3 | records 60 (new 60, changed 0, unchanged 0) | quarantined 0 (0.0%)
```

Run it again and the pages come back as `not modified 3`, and the 60 records as `unchanged`.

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
| `driftwatch facts <source>` | Read the facts of every stored PDF text that wasn't read yet |
| `driftwatch evaluate <source>` | Score the facts on hand-checked documents (`--group tune` or `test`) |
| `driftwatch report <source>` | Show the last run's report (`--last N` for more) |
| `driftwatch changes <source>` | Show the latest record changes (`--limit N`, default 20) |

Options: `--limit N` fetches only the first N URLs, lists and PDFs included (`fetch`, `run`). `--accept-changes` saves a run that would be held back (`extract`, `run`). `--use-model` asks a local model what the rules can't find (`facts`, `evaluate`). `--sources-dir PATH` reads configs from another folder.

Exit codes:

- `0`: every URL ended as ok, not modified or not found, and extraction had no failed pages, no drift, nothing held back and quarantine within the limit.
- `1`: anything was blocked, a list had no readable links, errored, skipped or disallowed by robots.txt, or extraction found drift, unreadable pages, too much quarantine, too many unreadable PDFs or suspiciously many changes. For `facts`: one fact was rejected in most documents. For `evaluate`: a document couldn't be scored.
- `2`: the config or setup is invalid, including a MongoDB or Ollama that can't be reached.

### Settings

Driftwatch reads environment variables (see `.env.example`):

| Variable | Default | Meaning |
|---|---|---|
| `DRIFTWATCH_DATA_DIR` | `./data` | Where raw pages are written |
| `DRIFTWATCH_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `DRIFTWATCH_MONGO_URI` | `mongodb://localhost:27017` | MongoDB connection string |
| `DRIFTWATCH_MONGO_DB` | `driftwatch` | Database name |
| `DRIFTWATCH_OLLAMA_URL` | `http://localhost:11434` | Local Ollama, only used with `--use-model` |
| `DRIFTWATCH_OLLAMA_MODEL` | `qwen3:1.7b` | An installed local model; cloud models are refused |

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
  max_changed_ratio: 0.5      # hold the run back if more than half the records changed
  max_gone_ratio: 0.5         # or if more than half of them vanished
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
      number_format: "1,234.56"  # the default; use "1.234,56" for European numbers
    rating:
      selector: p.star-rating
      attr: class
      type: int
      map:                    # every accepted text and its value; string, int or decimal
        star-rating One: 1
        star-rating Two: 2
    published:
      selector: time
      type: date
      date_format: "%d %B %Y" # ISO 8601 if omitted
      required: false         # fields are required by default
```

For JSON, use `item_path` and `path` instead of `item_selector`, `selector` and `attr`:

```yaml
extract:
  item_path: $.jobs[*]        # $ is the whole page, [*] every element of a list
  key: [id]
  fields:
    id:
      path: id                # relative to the item; dots go deeper, e.g. company.name
      type: int
    posted:
      path: time
      type: date
      date_format: unix       # seconds since 1970
```

To go from a list to its detail pages, add a `follow` block. `urls` are then the lists, and `extract` reads the pages they link to:

```yaml
follow:
  selector: a.document        # for HTML lists; the link is read from href
  max_pages: 10               # required: at most this many pages per run
```

JSON lists use `path`, and `url` builds the address if the list only has IDs. See `sources/hackernews_jobs.yaml`. If a list only shows the newest items, set `track_gone: false` under `extract`, so older ones aren't marked as gone.

To also read the PDF a record links to, name its field under `extract`:

```yaml
extract:
  pdf:
    field: pdf_url            # a field of type url
    max_files: 10             # required: at most this many PDFs per run
    max_unreadable_ratio: 0.5 # fail the run if more than this share can't be read
```

The record gets a `pdf_sha256` value, and the text is stored in the `pdf_texts` collection under that hash. See [PDF text](docs/concepts/pdf-text.md) and `sources/edpb_documents.yaml`.

`facts` lists what to read from the text of those PDFs:

```yaml
facts:
  adopted:
    question: On which date was this document itself adopted?   # for the model
    rule: 'Adopted on (\d{1,2} [A-Z][a-z]+ \d{4})'   # finds it without a model; the group is the value
    evidence: Adopted on {value}   # text the quote must contain
    type: date                # string or date
    date_format: "%d %B %Y"
    last_page: 1              # only look at the first page
    required: true
```

See [Fact checking](docs/concepts/fact-checking.md).

Unknown and repeated fields are rejected, so a typo can't be silently ignored. Selectors, paths, patterns and date formats are checked when the config loads. See [Extraction and validation](docs/concepts/extraction-and-validation.md) for exactly what each rule accepts.

## Roadmap

- [x] **Sprint 1:** project setup, config validation, polite fetching, raw storage, CLI, tests, CI
- [x] **Sprint 2:** HTML parsing, config-driven extraction, validation and quarantine, MongoDB storage, first end-to-end run
- [x] **Sprint 3:** versioning, change detection, deduplication, run reports with health checks
- [x] **Sprint 4:** JSON extraction, following links, PDF text, real sources (Hacker News jobs via API, EDPB documents)
- [x] **Sprint 5:** facts from PDF text with proof checks, an optional local model, accuracy evaluation
- [ ] **Sprint 6:** Docker image and scheduled runs, using free tools only

## Project layout

```
driftwatch/
  cli.py            typer app with all commands
  report.py         RunReport and the text the CLI prints
  config.py         SourceConfig + Settings (pydantic), YAML loading
  models.py         FetchOutcome, FetchResult, RawDocument
  errors.py         exception classes
  log.py            key=value logging
  fetch/
    robots.py       robots.txt download, cache and Crawl-delay
    robots_rules.py robots.txt parsing and URL matching
    ratelimit.py    per-domain minimum interval
    classify.py     HTTP response -> FetchOutcome
    client.py       HttpFetcher: retries, backoff, conditional requests
    runner.py       one fetch run: fetch, store, count
    summary.py      FetchSummary
  extract/
    spec.py         ExtractConfig + FieldSpec, checked at load time
    page.py         ParsedPage and strict charset decoding
    html.py         items and raw field values from HTML
    json_page.py    items and raw field values from JSON
    json_path.py    the paths used for JSON
    links.py        FollowConfig, links from a list to its pages
    reader.py       one stored page -> checked items, HTML or JSON
    attachments.py  which PDFs to download, and their stored text
    pdf.py          PDF text page by page, refusing scans and damaged files
    validate.py     type conversion, rules, quarantine reasons, drift
    runner.py       one extract run: latest raw pages -> records + quarantine
    summary.py      ExtractSummary
  facts/
    spec.py         FactSpec: question, rule and what counts as proof
    grounding.py    is the quote on the page, and the value in the quote?
    rules.py        answers from fixed rules
    ollama.py       answers from a local model; refuses cloud models
    reading.py      rules first, then the model for the gaps
    runner.py       one facts run over the stored PDF texts
    answers.py      the hand-checked answers
    scoring.py      right, wrong, missed or rejected
    evaluate.py     scores one group of hand-checked documents
    summary.py      FactsSummary
  track/
    diff.py         old values vs new values -> kind of change
    versions.py     version numbers, vanished records
    health.py       limits on how much may change in one run
  store/
    blobs.py        BlobStore protocol, LocalBlobStore, raw index
    state.py        ETag / Last-Modified per URL, StateStore protocol
    records.py      Record, RecordVersion, QuarantinedRecord, RecordStore protocol
    documents.py    objects <-> MongoDB documents
    mongo.py        MongoStore: every read and write
sources/            one YAML file per website
evals/              hand-checked answers per source
tests/unit/         offline tests (httpx.MockTransport, fake clock, in-memory store)
tests/integration/  MongoStore against a real MongoDB
docs/concepts/      design notes
```

Data written at runtime (ignored by git):

```
data/raw/{source}/{sha256[:2]}/{sha256}.{ext}   raw response bodies
data/raw/{source}/index.jsonl                   one line per downloaded or confirmed URL
```

MongoDB collections: `records`, `record_versions`, `quarantine`, `pdf_texts`, `pdf_facts`, `fetch_state` and `runs`. See [MongoDB storage](docs/concepts/mongodb-storage.md).

## Design notes

- [Polite crawling](docs/concepts/polite-crawling.md)
- [Retries and backoff](docs/concepts/retries-and-backoff.md)
- [Raw storage](docs/concepts/raw-storage.md)
- [Extraction and validation](docs/concepts/extraction-and-validation.md)
- [PDF text](docs/concepts/pdf-text.md)
- [Fact checking](docs/concepts/fact-checking.md)
- [Change tracking](docs/concepts/change-tracking.md)
- [MongoDB storage](docs/concepts/mongodb-storage.md)

## Development

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
```

Unit tests run offline in a few seconds. The MongoDB integration tests are skipped unless `DRIFTWATCH_TEST_MONGO_URI` is set:

```bash
docker compose up -d
DRIFTWATCH_TEST_MONGO_URI=mongodb://localhost:27017 uv run pytest
```

CI runs the same four commands on every push and pull request, with a MongoDB service so the integration tests run too.

## License

MIT
