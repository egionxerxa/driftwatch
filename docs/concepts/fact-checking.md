# Fact checking

Some facts in a PDF have no fixed place, so no selector can find them. A language model can, but it can also invent an answer that looks right. Driftwatch therefore treats every answer as a claim that the document has to prove.

The `facts:` block of a source lists what to look for. `check_answers()` in `driftwatch/facts/grounding.py` does the checking. It's plain code and uses no model.

## What a model must return

For each fact: the value exactly as the document writes it, a quote that contains it, and the page number. Or no value, meaning the document doesn't state it.

The model never converts anything. It returns `10 November 2026`, and the same code that reads dates from web pages turns that into a date.

## The checks

| Check | Reason when it fails |
|---|---|
| The page is one the fact may come from (`last_page`) | `wrong_page` |
| The quote is on that page | `quote_not_found` |
| The value is in the quote | `value_not_in_quote` |
| The quote contains the `evidence` text around the value | `no_evidence` |
| The value fits `pattern` and `type` | `pattern_mismatch`, `invalid` |
| A required fact has a value | `missing` |

Only spaces and line breaks may differ, because they come from the page layout. Nothing is repaired: a correct quote with the wrong page number is rejected.

### Whole words and numbers

`1/2026` is part of the text `11/2026`, but it's a different document. A quote or value therefore has to start and end where a word or number does.

### Evidence

EDPB Statement 2/2026 says "Adopted on 10 November 2026" and, on the same page, "adopted on 17 December 2021" about another decision. Both dates are real quotes. `evidence: Adopted on {value}` accepts only the first. `{value}` is required, because otherwise a long quote with both dates would let the wrong one through.

## Known limits

- **A proven answer can still be wrong.** The checks show that the text is there, not that it answers the question. A real company name can be the wrong company. Only a comparison with hand-checked answers can measure that.
- **"Not stated" can't be proven**, since there is nothing to quote.
- PDF text can glue a footnote number to a word, as in `6 July 20181`. A quote that ends there is rejected, even though a person would accept it.
- A quote can't continue on the next page.

## Interview questions

**Why not ask the model how sure it is?**
A model can be sure and wrong. Whether a quote is on the page is a yes or no question that code can answer the same way every time.

**Why reject a right quote with a wrong page?**
Repairing it means guessing which part of the answer to believe. Rejecting it costs one fact, and the reason is stored.
