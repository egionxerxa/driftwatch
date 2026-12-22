# Raw storage

Driftwatch saves the exact bytes of every successful response before anything tries to understand them. Parsing and extraction read from these stored copies, not from the network.

## Why raw first

- **Re-extract without re-fetching.** Extraction code will have bugs. With the raw pages on disk, we fix the bug and run extraction again over pages we already have. No load on the site, and no waiting on rate limits.
- **Debugging.** When a record looks wrong, we can open the exact page it came from, not today's version of it, which may have changed.
- **Audit trail.** For any record, we can show which bytes it came from and when they were fetched. That's what lets us say a record is correct, not just hope it is.

Every `ok` response is stored by `_Run.record()` in `driftwatch/fetch/runner.py`.

## Content addressing

A blob's name is the SHA-256 hash of its content (`blob_key()` in `driftwatch/store/blobs.py`):

```
raw/{source}/{sha256[:2]}/{sha256}.{ext}
```

This gives us three things:

1. **Duplicates are stored once.** Two URLs serving the same bytes, or the same page fetched on two runs, produce the same key. `LocalBlobStore.put()` sees the file exists and returns `False`, and the summary reports it as "duplicate content skipped".
2. **Blobs can't be silently replaced.** Different content always gets a different name, so nothing ever overwrites a file with other data.
3. **Integrity can be checked.** Hash the file again and compare it with its name.

The two-character folder (`sha256[:2]`) spreads files over 256 directories, as git does in `.git/objects`, because tools slow down when one folder holds tens of thousands of files. The extension comes from `Content-Type` (`extension_for()`).

## Writing safely

`put()` writes to a `.tmp` file and then calls `os.replace()`, which swaps the file into place in a single step on both Windows and Linux. A crash mid-write leaves a stray `.tmp`, never a half-written blob that `exists()` would trust.

`BlobStore` is a `Protocol` with `put`, `get` and `exists`. Sprint 6 can add a cloud store with the same three methods, and nothing that calls it changes.

## Finding what was fetched

Blob names don't say which URL they came from, so `RawIndex` appends one JSON line per downloaded or confirmed URL to `data/raw/{source}/index.jsonl` (URL, final URL after redirects, hash, blob key, size, content type, fetch time, run ID). A `304` adds a line for the copy we already have, with the new fetch time, so "confirmed unchanged today" is recorded. A crash can damage at most the last line. Extraction uses the newest line for each URL.

## Conditional requests

The `fetch_state` collection in MongoDB (see [MongoDB storage](mongodb-storage.md)) remembers each URL's `ETag`, `Last-Modified` and blob key. On the next run, these are sent as `If-None-Match` and `If-Modified-Since`, and an unchanged page comes back as `304` with no body. They're only sent if they describe the newest indexed copy and its blob still exists (`stored_copy()`). Otherwise a deleted `data/raw` would give us 304s forever with no copy on disk.

## Trade-offs

- Old versions are never deleted, so disk use only grows. That's on purpose: every entry in `record_versions` names the raw page it came from, and deleting that page would delete the proof.
- `index.jsonl` is still a local file outside `BlobStore`. Fetch state moved to MongoDB in Sprint 2; the index follows when blobs move to cloud storage in Sprint 6.
- The index grows by one line per URL per run, even when nothing changed. That is the price of knowing when each page was last confirmed.

## Interview questions

**Why store raw HTML instead of just the extracted data?**
So we can re-run extraction after fixing a bug without fetching again, debug from the exact bytes we got, and prove where every record came from.

**What does content addressing give you?**
Free deduplication, files that can never be silently overwritten with different data, and a built-in integrity check, since the name is the hash.

**How do you avoid half-written files after a crash?**
Write to a temporary file, then rename it over the target with os.replace, which happens in one step. Readers see either the old state or the complete new file, never a partial one.
