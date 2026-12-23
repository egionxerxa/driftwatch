# Extraction and validation

Extraction turns a stored raw page into records. It runs in three stages, each in its own module, and each stage only does one job:

1. **Read** (`driftwatch/extract/html.py` or `json_page.py`): decode the bytes, find the items, collect every raw string each field's selector or path matches.
2. **Judge** (`driftwatch/extract/validate.py`): turn those strings into typed values and decide whether each item is valid.
3. **Decide for the run** (`driftwatch/extract/runner.py`): merge or reject duplicate keys, save records and quarantine, and decide whether the run passed.

The rule from the README applies at every stage: when something is unclear, the item is quarantined or the run fails. Nothing is guessed.

## The config

```yaml
extract:
  item_selector: article.product_pod
  key: [url]
  max_quarantine_ratio: 0.05
  fields:
    url:   { selector: h3 a, attr: href, type: url }
    price: { selector: p.price_color, type: decimal, min: 0, pattern: "£\\d+\\.\\d{2}" }
```

`ExtractConfig` and `FieldSpec` (`driftwatch/extract/spec.py`) check everything they can before any page is fetched:

- **Selectors are compiled when the config loads.** A typo like `a[` would match nothing, which looks exactly like the site changing its layout. Rejecting it up front means "zero matches" later can only mean real drift.
- **`date_format` is round-tripped.** `strptime` accepts `%Y` and quietly turns every date into January 1st. The validator formats 2001-02-03, parses it back and rejects the format if the day doesn't survive.
- **Options must match the type.** `min` on a string or `date_format` on an int is rejected, like any unknown field.
- **Keys can't repeat.** PyYAML keeps the last of two equal keys without a word. In a `map`, one copy-pasted line would then give every matching item the wrong value.
- **Key fields must exist and be required.** The key identifies a record across runs, so it can't be missing.

## Reading: every match is kept

A field comes back as a list of strings: `[]`, `["£51.77"]`, or `["£50.10", "£45.00"]`. Taking the first match would silently mix up an old price and a sale price, so the reader keeps all of them and validation rejects the ambiguity.

Two details:

- Field selectors only look **inside** the item. lexbor lets `item.css()` match the item itself, so that node is excluded. Leaving `selector` out is the explicit way to read the item's own attributes.
- Relative links resolve against `<base href>` if present, otherwise against the URL the fetch ended on after redirects (`RawDocument.page_url`).

### Charset

Decoding is strict, in this order: byte order mark, `charset` in the `Content-Type` header, a `<meta>` charset in the first 4 KB, then utf-8. A page that doesn't decode fails with a message naming where the charset came from, instead of storing `cafÃ©`.

Pages labelled `iso-8859-1` or `ascii` are decoded as `windows-1252`. Browsers do the same, because servers mislabel cp1252 pages so often that the web standard made the labels equivalent. Without this, curly quotes become invisible control characters.

## Reading JSON

A source with `item_path` instead of `item_selector` reads JSON. Everything after reading is shared with HTML: types, `map`, quarantine, drift and versions.

```yaml
extract:
  item_path: $.jobs[*]
  key: [id]
  fields:
    id:      { path: id, type: int }
    company: { path: company.name, required: false }
    posted:  { path: time, type: date, date_format: unix }
```

`item_path` starts at `$`, the whole page. `$` alone means the page is one item. A field's `path` starts at the item, and without `path` the field reads the item itself, for lists like `[1, 2, 3]`. Paths only know names, dots and `[*]` (every element). There is no `[0]`, because taking the first element is a guess. Names that contain dots, spaces or brackets can't be written.

JSON has structure that HTML lacks, so more can be checked:

- **A missing name or `null` is a missing value.** Anything else that doesn't fit the path, such as text where `company` should be an object, makes the field `invalid`, even if it's optional. So does a path that ends at an object or a list.
- **Numbers keep the digits they were sent with**, so `0.10` never passes through a float. Exponents like `1e3` are rejected as unclear.
- **`number_format: "1.234,56"` is refused for JSON numbers.** They always use a point, so `1.234` would become 1234. It still works for numbers sent as text.
- **`true` and `false`** are read as those words. Use `map` to give them a meaning, with the words in quotes.
- **A page fails** if it isn't valid JSON, contains `NaN`, or repeats a name inside one object, because parsers disagree about which copy counts.
- **The content type must fit**: `application/json`, `text/json` or anything ending in `+json`. A block page sent as HTML is never parsed as data.

HTML inside a JSON string is kept as it is.

## Judging: one value, clearly written

`check_field()` applies the rules in this order and stops at the first failure for that field. Every field is checked, so an item reports all of its problems at once.

| Problem | When |
|---|---|
| `missing` | a required field matched nothing |
| `ambiguous` | a field matched more than one value |
| `pattern_mismatch` | the raw text doesn't fully match `pattern` |
| `unmapped` | the raw text isn't listed in `map` |
| `invalid` | the text can't be converted to the field's type |
| `out_of_range` | a number is outside `min` / `max` |
| `duplicate_key` | another item in the same run has the same key but different values |

`pattern` is checked against the raw text, before conversion, with `re.fullmatch`. It guards the shape of what's on the page.

### Fixed sets of words

Some values are words that stand for something else, like the class `star-rating Three`. `map` lists every accepted text and the value it stands for:

```yaml
rating:
  selector: p.star-rating
  attr: class
  type: int
  map:
    star-rating One: 1
    star-rating Two: 2
```

- The whole raw text must be listed, exactly as written. Anything else is `unmapped`, so a new word on the site is quarantined instead of guessed.
- The value on the right is final. It isn't parsed like page text, so it must already have the field's type: `Two: two` on an `int` field fails when the config loads.
- `map` works for `string`, `int` and `decimal`. It can't be combined with `pattern`, `min`, `max` or `number_format`, because the list already decides what is accepted.
- Quote words that YAML reads as something else: `"yes"`, `"no"`, `"on"`, `"off"` and plain numbers.

### Numbers

`parse_decimal()` accepts exactly one clearly written number and rejects everything else:

| Text | Result | Why |
|---|---|---|
| `£1,234.50` | `1234.50` | |
| `-3.5 °C` | `-3.5` | |
| `12.99 (was 15.99)` | rejected | two numbers; we won't pick one |
| `1,5` / `1.234,56` | rejected | commas only count in groups of three |
| `0,123` | rejected | a grouped number never starts with 0, so this must be a decimal comma |
| `.5`, `5.`, `1.2.3` | rejected | a separator touching the number means we misread it |
| `- £5` | rejected | a minus sign not attached to the number would otherwise flip it to +5 |

`int` fields also reject `3.0`: a decimal point in a count usually means the selector reads the wrong element. Values are `Decimal`, never `float`, so `0.10` stays `0.10`.

By default numbers are read the English way. For sites that write them the other way round, set `number_format` on the field. The setting is an example of the format:

| `number_format` | `1.234,56` | `1,234.56` | `1.234` | `1,234` |
|---|---|---|---|---|
| `"1,234.56"` (default) | rejected | 1234.56 | 1.234 | 1234 |
| `"1.234,56"` | 1234.56 | rejected | 1234 | 1.234 |

The last two columns are why this can't be detected automatically: both readings are valid numbers. Most texts in the wrong format are rejected, but one like `1.234` is not, so check the format when writing a source. It is set per field, because pages often show `1.234,56 €` and carry `1234.56` in an attribute.

### URLs and dates

URLs are resolved against the page and must be absolute `http` or `https`. `javascript:`, `mailto:` and `ftp:` links are invalid. Dates are ISO 8601 unless the field sets `date_format`. `date_format: unix` reads seconds since 1970 and gives the date in UTC. Milliseconds are rejected.

## Drift

Quarantine is about one item. Drift is about the whole page no longer fitting the config (`find_drift()`):

- `item_selector` or `item_path` matched nothing, or
- a required field is missing on more than half of the page's items.

Pages reached through `follow` usually hold one item each, where one missing field would already be "more than half". For these sources, missing fields are counted over all followed pages together.

An optional field that's empty everywhere is not drift: "no sale price today" is normal. Valid items on a drifting page are still saved, but the run fails.

## Deciding for the run

- **Duplicate keys.** The same item can be listed on two pages. If every copy has identical values, `merge_duplicates()` keeps the most recently fetched one and the summary counts the rest as merged. If the copies disagree, all of them are quarantined, because keeping either one would be a guess.
- **Quarantine ratio.** `max_quarantine_ratio` (default 0.1) is the share of items allowed in quarantine before the run fails. Two bad items out of a thousand is noise; two out of three is a broken config.
- **Failed pages.** A page in the wrong format or that doesn't decode is listed with its reason. The other pages are still processed, but the run fails.

`driftwatch extract` exits `0` only with no failed pages, no drift and quarantine within the limit.

## Interview questions

**Why not just take the first element a selector matches?**
Because when a page shows two prices, the first one is a guess. Keeping all matches and rejecting ambiguity means a layout change shows up as quarantined items instead of quietly wrong data.

**What's the difference between quarantine and drift?**
Quarantine is one item that failed its rules; it's kept with its raw values and reasons. Drift is the page as a whole no longer matching the config, usually because the site's markup changed. Drift always fails the run.

**Why parse money as Decimal?**
Floats can't represent most decimal fractions exactly, so 0.1 + 0.2 isn't 0.3. For prices that's not acceptable, and Decimal keeps the exact digits that were on the page.

**Why not detect the number format?**
Because `1.234` is a valid number in both formats. Guessing would be right most of the time and wrong by a factor of 1000 the rest. The config states the format, and text that contradicts it is quarantined.

**How do you handle character encodings?**
Strictly, in a fixed order: BOM, header, meta tag, utf-8. A wrong charset raises an error instead of producing mojibake, and latin-1 labels are read as windows-1252, as browsers do.
