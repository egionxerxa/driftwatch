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

## Measuring accuracy

`evals/edpb_documents.yaml` holds the right answers for 20 documents, each with a quote and page so that it can be verified. A document is identified by its hash, because a replaced PDF may have different answers. The PDFs themselves aren't in the repo.

| Verdict | Meaning |
|---|---|
| `right` | An accepted value that matches |
| `right_not_stated` | Correctly found nothing |
| `wrong` | An accepted value that doesn't match. This is the dangerous one |
| `missed` | Said "not stated", but the document does state it |
| `rejected` | The answer failed a check, so nothing was stored |

Two numbers summarize them. **Accuracy** is the share of accepted values that are right. **Found** is the share of stated facts that were found and right. Rejecting everything would give no wrong values but also find nothing, so neither number is enough alone.

Ten documents are for tuning and ten are only for the final score. Improving a prompt until it fits the test documents would make the score meaningless.

### Fixed rules as the score to beat

Each fact can have a `rule`, a regular expression that finds it without a model. A model is only worth its time where it beats the rule. Rule answers go through the same checks.

On these 20 documents the rules find 58 of 60 stated facts, with no wrong values. They miss "July 7th 2026", which is written differently from every other date, and a company that isn't called a "Group". The score is flattering, because the rules were written after reading all 20 covers.

## Known limits

- **A proven answer can still be wrong.** The checks show that the text is there, not that it answers the question. A real company name can be the wrong company. Only a comparison with hand-checked answers can measure that.
- **"Not stated" can't be proven**, since there is nothing to quote.
- PDF text can glue a footnote number to a word, as in `6 July 20181`. A quote that ends there is rejected, even though a person would accept it.
- A quote can't continue on the next page.
- Twenty documents from one website are a small sample. A few percent difference means nothing.

## Interview questions

**Why not ask the model how sure it is?**
A model can be sure and wrong. Whether a quote is on the page is a yes or no question that code can answer the same way every time.

**Why reject a right quote with a wrong page?**
Repairing it means guessing which part of the answer to believe. Rejecting it costs one fact, and the reason is stored.
