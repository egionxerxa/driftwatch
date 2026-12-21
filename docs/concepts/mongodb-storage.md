# MongoDB storage

Records, quarantined items and fetch state live in one MongoDB database (`DRIFTWATCH_MONGO_DB`, default `driftwatch`). Raw pages stay on disk, see [Raw storage](raw-storage.md).

## Collections

| Collection | One document per | Unique on |
|---|---|---|
| `records` | valid item | `source`, `key` |
| `quarantine` | rejected item | `source`, `url`, `raw_sha256`, `position` |
| `fetch_state` | fetched URL | `source`, `url` |

A record looks like this:

```json
{
  "source": "books_toscrape",
  "key": {"url": "https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html"},
  "url": "https://books.toscrape.com/catalogue/page-1.html",
  "values": {"title": "A Light in the Attic", "price": {"$numberDecimal": "51.77"}},
  "raw_sha256": "…",
  "first_seen_at": "…",
  "fetched_at": "…",
  "extracted_at": "…"
}
```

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

The fetcher needs a `StateStore` (`load_validators`, `save_validators`) and the extractor needs a `RecordStore` (`save_records`, `save_quarantined`). `MongoStore` implements both; tests use `InMemoryStore` from `tests/fakes.py`, which has the same uniqueness rules. The integration tests in `tests/integration/` run the real `MongoStore` when `DRIFTWATCH_TEST_MONGO_URI` is set, as CI does.

## Failure handling

`connect()` pings the server with a 5 second timeout. Any pymongo error, on connect or on a write, becomes a `StorageError`, and the CLI exits with code `2`. The error message never includes the connection URI, which often contains a password.

## Interview questions

**How do you make a pipeline safe to re-run?**
Give every stored thing a natural identity, enforce it with a unique index, and only ever upsert against that identity. Then running twice is the same as running once.

**Why not store the key as an array?**
MongoDB indexes each array element separately, so a unique index on an array would treat two different keys that share an element as duplicates.

**Why sync pymongo when the fetcher is async?**
Extraction is CPU-bound parsing, and the database is touched once at the start and once at the end of a run. An async driver would add complexity without making anything faster.
