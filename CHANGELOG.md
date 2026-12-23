# Changelog

## [0.5.0] - 2026-12-23 - Sprint 5: facts from PDFs, each one proven

### Added

- `facts` in a source lists what to read from the text of its PDFs. An answer is only accepted if its quote is on the stated page and contains the value. A rejected answer is stored with the reason.
- `driftwatch facts` reads every PDF text once and saves the result in `pdf_facts`. Documents are read again when the questions, rules or model change.
- `rule` finds a fact with a regular expression, without a model.
- `--use-model` asks a free model on your own computer, through Ollama, about what the rules can't find. Cloud models are refused, because they can cost money. It's off by default, because it added more wrong values than right ones.
- `driftwatch evaluate` scores the facts on hand-checked documents. `evals/edpb_documents.yaml` has 20 of them.
- `edpb_documents` reads the number, adoption date, authority and company of each document.

## [0.4.0] - 2026-12-23 - Sprint 4: real sources, JSON and PDFs

### Added

- `edpb_documents` source: the newest documents of the European Data Protection Board, with the text of their PDFs.
- `pdf` in the `extract:` block downloads the PDF a record links to and stores its text page by page in `pdf_texts`. Scanned, encrypted, damaged and garbled PDFs are stored with the reason instead. The record keeps `pdf_sha256`, so a replaced PDF shows up as a change.
- `follow` goes from a list to the pages it links to: one level deep, same host only, with a required `max_pages`.
- `hackernews_jobs` source, using the official API.
- `track_gone: false` for lists that only show the newest items.
- JSON extraction with `item_path` and `path`, using the same types, rules, quarantine and drift checks as HTML.
- `date_format: unix` for dates given in seconds since 1970.
- `map` turns fixed words into values, such as `star-rating Three` into `3`. Text that isn't listed is quarantined as `unmapped`.
- `number_format: "1.234,56"` reads numbers with a decimal comma. The default is still `"1,234.56"`.

### Changed

- `books_toscrape` stores `rating` as a number from 1 to 5. The first extraction reports existing records as changed by the config, not by the site.
- A key that appears twice in a source file is an error. Before, the last one silently won.

### Fixed

- Redirect targets are checked against robots.txt and rate limited. Before, only the first URL was.
- A robots.txt request answered with `429` now disallows the site for the run instead of allowing everything.
- `0,123` is now rejected. Before, it was read as `123`.
- robots.txt rules with `*` and `$` are now understood, and the longest matching rule wins. Before, such rules were ignored, so some forbidden pages could be fetched and some allowed ones were refused.
- A robots.txt request answered with a 2xx status other than `200` now disallows the site instead of allowing everything.
- `Crawl-delay` accepts fractions such as `0.5`.

## [0.3.0] - 2026-12-22 - Sprint 3: versions, change tracking and run reports

### Added

- Version history: the first sighting of a record and every difference after it is kept in `record_versions`, with old and new values.
- Change detection with the kinds `new`, `changed`, `config` (the extract block was edited), `gone` and `returned`.
- Records that vanish from the site are marked with `gone_at`, but only when one complete fetch run proves it. They are never deleted.
- Runs where too many records changed or vanished are held back: nothing is written to `records`, and the command exits `1`. Limits are `max_changed_ratio` and `max_gone_ratio` (default 0.5), and `--accept-changes` overrides them.
- A report for every run in the `runs` collection.
- `driftwatch report` and `driftwatch changes` commands.
- Concept doc on change tracking.

### Changed

- The same item listed twice with identical values is merged into one record. Copies that disagree are still quarantined.
- A `304` response adds a raw index line, so records from unchanged pages get a fresh `fetched_at`.
- Raw index lines and history entries carry the `run_id` of their run.
- The extract summary shows `new`, `changed` and `unchanged` instead of `new` and `seen before`.

### Upgrading

- Records saved by 0.2.0 have no version. The first extraction makes them version 1 and counts them as `new` once.
- Raw index lines from 0.2.0 have no `run_id`, so nothing can be marked `gone` until every URL has been fetched again.

## [0.2.0] - 2026-12-21 - Sprint 2: extraction, validation and MongoDB

### Added

- `extract:` block in source configs: item selector, record key, typed fields (`string`, `int`, `decimal`, `url`, `date`) with `required`, `pattern`, `min`, `max` and `date_format`. Selectors, patterns and date formats are checked when the config loads.
- Strict HTML decoding (BOM, header, meta tag, utf-8) that fails instead of producing mojibake; `iso-8859-1` is read as `windows-1252`.
- Validation with quarantine reasons `missing`, `ambiguous`, `pattern_mismatch`, `invalid`, `out_of_range` and `duplicate_key`. Every problem of an item is reported.
- Drift detection: no items matched, or a required field missing on more than half of a page's items.
- MongoDB storage for records, quarantine and fetch state, with unique indexes and idempotent upserts.
- `driftwatch extract` and `driftwatch run` commands, with a quarantine limit per source (`max_quarantine_ratio`).
- `books_toscrape` source and `compose.yaml` for a local MongoDB.
- MongoDB integration tests, run in CI against a service container.
- Concept docs on extraction and validation, and on MongoDB storage.

### Changed

- Fetch state moved from `data/state/{source}.json` to the `fetch_state` collection. Old state files are ignored, so the first fetch after upgrading downloads every page again.
- `driftwatch fetch` now needs MongoDB and exits with code `2` if it can't connect.
- Raw index lines record the final URL after redirects; links are resolved against it.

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
