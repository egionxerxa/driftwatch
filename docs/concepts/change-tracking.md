# Change tracking

Every extraction is compared with what is already stored. The hard part isn't finding differences. It's knowing which of them really happened on the site.

## What a run can find

| Kind | Meaning |
|---|---|
| `new` | first time we see this key |
| `unchanged` | same values as the stored version |
| `changed` | at least one value differs |
| `config` | values differ, but the `extract:` block was edited since the last version |
| `gone` | the record is no longer on the site |
| `returned` | a `gone` record is back |

Everything except `unchanged` adds an entry to `record_versions` (see [MongoDB storage](mongodb-storage.md)). `detect_change()` in `driftwatch/track/diff.py` compares typed values, so `50.0` and `50.00` are the same price.

A `config` difference is recognised by `ExtractConfig.fingerprint()`, a hash of the settings that affect values. It can't see changes to Driftwatch's own code, so a parser fix shows up as `changed`.

## When a record counts as gone

Not finding a record proves nothing on its own: the page may have been blocked, or the item may have moved to a page we didn't refetch. `why_absence_is_unproven()` in `driftwatch/extract/runner.py` only accepts an absence when:

- every configured URL has a raw copy from the same fetch run,
- every page was readable, without drift, and
- every quarantined item could still be identified by its key.

Sources that follow links need the same proof for the list and every page it links to. If the list has more links than `follow.max_pages`, nothing can be proven.

Some lists only show the newest items, so leaving the list doesn't mean the item was removed. For those, set `track_gone: false` in the `extract:` block. Records then stay as they were last seen, and nothing is marked `gone`.

A quarantined item with a readable key counts as seen. If the absence isn't proven, the summary says how many records weren't found and why they weren't marked. A `404` page has no copy from the current run, so its records aren't marked either.

A gone record is never deleted. It keeps its last values and gets a `gone_at` time. Records from a URL that was removed from the config are left alone, because we stopped looking.

## Holding back suspicious runs

If a selector starts reading the wrong element, every value can still be valid: the old price is a perfectly good price. Validation can't catch that, but the amount of change can. `suspicious_changes()` in `driftwatch/track/health.py` checks two limits from the `extract:` block:

| Setting | Default | Share of |
|---|---|---|
| `max_changed_ratio` | 0.5 | records that were compared |
| `max_gone_ratio` | 0.5 | records that were live before the run |

Above either limit, no records or versions are written and the command exits `1`. Quarantined items are still saved. The next run compares with the same old data and is held back again, so the problem can't fade away unnoticed. After checking the site, `--accept-changes` saves the run.

## Trade-offs

- An item that moves between pages while we crawl can be missed on both and marked `gone`. The next run marks it `returned`.
- With very few records, one change can exceed the limit. Raise the limits for such sources.
- `config` differences don't count towards the changed limit, so check the summary after editing a selector.
- Editing `key` or `item_selector` can make old records look gone. If that is most of them, the run is held back.

## Interview questions

**How do you know a missing record was really removed?**
Only from a complete picture: every page fetched in the same run, all of them readable, and every item identified. Otherwise the record stays as it is and the summary says why.

**Validation passed, so why hold a run back?**
Validation looks at one value at a time, and a wrong selector can return valid values. Half the catalogue changing at once is a signal only the whole run can show.

**Why not save the run and just send a warning?**
Anyone reading `records` would get the suspicious data before a person sees the warning. Holding it back leaves the last trusted data in place.
