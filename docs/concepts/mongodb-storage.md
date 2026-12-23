# MongoDB storage

Records, quarantined items and fetch state live in one MongoDB database (`DRIFTWATCH_MONGO_DB`, default `driftwatch`). Raw pages stay on disk, see [Raw storage](raw-storage.md).

## Collections

| Collection | One document per | Unique on |
|---|---|---|
| `records` | valid item, current values | `source`, `key` |
| `record_versions` | difference in a record | `source`, `key`, `version` |
| `quarantine` | rejected item | `source`, `url`, `raw_sha256`, `position` |
| `pdf_texts` | PDF content, with its pages or the reason it can't be read | `source`, `sha256` |
| `pdf_facts` | PDF content, with its checked facts, their quotes and the rejected ones | `source`, `sha256` |
| `fetch_state` | fetched URL | `source`, `url` |
| `runs` | `fetch`, `extract`, `run` or `facts` command | `run_id` |

A record looks like this:

```json
{
  "source": "books_toscrape",
  "key": {"url": "https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html"},
  "url": "https://books.toscrape.com/catalogue/page-1.html",
  "values": {"title": "A Light in the Attic", "price": {"$numberDecimal": "51.77"}},
  "version": 2,
  "config_hash": "…",
  "raw_sha256": "…",
  "first_seen_at": "…",
  "fetched_at": "…",
  "extracted_at": "…"
}
```

## Versions

`records` holds the current values. `record_versions` keeps one document for the first sighting and one for every difference after it, with the full values, the raw page they came from, a `kind` (such as `new`, `changed` or `gone`, see [Change tracking](change-tracking.md)) and the old and new value of each field that differs. An unchanged record only gets fresh timestamps in `records`.

`next_version()` (`driftwatch/track/versions.py`) picks the number. History is written before the current record. There is no transaction, because MongoDB only supports those on a replica set. If a run dies between the two writes, the record still has its old version, so the next run finds the same difference and writes the same version number again.

One gap remains: if the site changes back before that next run, the history keeps an entry one above the record's own version, until the next difference replaces it.

Records saved before 0.3.0 have no version. They become version 1 on the next extraction, are counted as new once, and keep their `first_seen_at`.

## Run reports

Every `fetch`, `extract` and `run` saves a `RunReport` (`driftwatch/report.py`) with its times, both summaries and whether it succeeded, also when the run failed its checks or was held back. `driftwatch report <source>` prints it again exactly as the run did.

One `run_id` ties everything together: it's on the report, on the raw index lines the run fetched and on the history entries it wrote. `driftwatch changes <source>` lists those entries, newest first.

A command that stops with exit code `2`, for example because MongoDB went away, saves no report.

## Every write is an upsert

`MongoStore.connect()` creates the unique indexes, and every write is an `UpdateOne(..., upsert=True)` against one of them, sent as a single `bulk_write`. Running `extract` twice leaves the database exactly as running it once did. That's what makes re-extraction after a bug fix safe.

The key is stored as a sub-document like `{"url": "…"}`, not as a list. A unique index on an array checks each element on its own, so two different keys that share one value would collide.

A quarantined item is identified by the page content it came from (`raw_sha256`) and its position on that page, so the same bad item on an unchanged page isn't stored twice.

## Timestamps

- `first_seen_at` is set once with `$setOnInsert`, from the fetch time of the first page the record appeared on.
- `fetched_at` is when the page this version came from was downloaded.
- `extracted_at` is when Driftwatch processed it.

Keeping download time and processing time apart means re-extracting yesterday's page never makes its data look like today's.

## Exact values

- `Decimal` is stored as `Decimal128`, so `0.10` comes back as `0.10`.
- BSON has no date-only type, so dates are stored as midnight UTC. Local midnight would move the date in other timezones.

## Fetch state

`fetch_state` holds the `ETag`, `Last-Modified` and blob key of each URL. `FetchState` (`driftwatch/store/state.py`) tracks which validators changed during a run, and only those are written. A run where every page is `304` writes nothing.

## Protocols

The fetcher needs a `StateStore` (`load_validators`, `save_validators`) and the extractor needs a `RecordStore` (`load_current`, `save_versions`, `save_quarantined`). `MongoStore` implements both; tests use `InMemoryStore` from `tests/fakes.py`, which has the same uniqueness rules. The integration tests in `tests/integration/` run the real `MongoStore` when `DRIFTWATCH_TEST_MONGO_URI` is set, as CI does.

## Failure handling

`connect()` pings the server with a 5 second timeout. Any pymongo error, on connect or on a write, becomes a `StorageError`, and the CLI exits with code `2`. The error message never includes the connection URI, which often contains a password.

## Interview questions

**How do you make a pipeline safe to re-run?**
Give every stored thing a natural identity, enforce it with a unique index, and only ever upsert against that identity. Then running twice is the same as running once.

**Why not store the key as an array?**
MongoDB indexes each array element separately, so a unique index on an array would treat two different keys that share an element as duplicates.

**Why sync pymongo when the fetcher is async?**
Extraction is CPU-bound parsing, and the database is touched once at the start and once at the end of a run. An async driver would add complexity without making anything faster.
