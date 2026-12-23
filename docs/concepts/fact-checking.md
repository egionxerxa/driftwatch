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

## The local model

`driftwatch/facts/ollama.py` talks to [Ollama](https://ollama.com), which runs open models on this computer. It costs nothing and no text leaves the machine.

- **Rules first.** `read_facts()` keeps every value a rule can prove and asks the model only about the rest. A small model on a laptop is slow, and a rule gives the same answer every time.
- **No cloud.** Ollama also offers cloud models, which can cost money, under the same local address. The address must be this computer, and a model that is marked as remote is refused before any text is sent.
- **Nothing cut off.** Ollama can shorten a prompt that doesn't fit. Text that might not fit is refused, and so is a reply that stopped early.
- **One question per request.** It gets only the pages the fact may come from.
- **Not fully repeatable.** Temperature 0 and a fixed seed reduce the variation, but one question still got two different answers on the same laptop. Stored facts don't change, because a document is read only once. The model's hash is part of the stored method.
- **No tools.** Text in a PDF could try to give the model orders. The worst it can do is cause a bad answer, which then has to pass the same checks.

An unusable reply costs one fact. If Ollama isn't running or the model isn't installed, a `ModelError` stops the work, because every other question would fail too.

## Storage

`facts` reads the texts in `pdf_texts` and saves the result in `pdf_facts`, under the same hash. Each document is saved as soon as it's done, so a stopped run keeps its work.

A document is read once. Next to the facts is a hash of the questions, rules, prompt and model. If any of them changes, the document is read again and the new result replaces the old one. Facts can always be rebuilt from the text, so they have no version history. Switching between `--use-model` and rules only also counts as a change.

One odd document is normal and only gets listed. If the same fact is rejected in most documents, their layout has changed and the run fails.

## Measuring accuracy

`evals/edpb_documents.yaml` holds the right answers for 20 documents, each with a quote and page so that it can be verified. A document is identified by its hash, because a replaced PDF may have different answers. The PDFs themselves aren't in the repo; `evaluate` downloads them the first time, with the usual limits. If the site has replaced one, it's skipped and reported.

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

### Results

Measured on 2026-12-23 with `qwen3:1.7b` on a laptop with an i3 processor and 8 GB of memory. The 20 documents state 60 facts.

| | Tune: found | Tune: wrong | Test: found | Test: wrong |
|---|---|---|---|---|
| Rules only | 26 of 27 | 0 | 32 of 33 | 0 |
| Rules, then the model | 26 of 27 | 2 | 33 of 33 | 2 |

The model found one company that the rules miss, and stored four wrong ones. All four were the title of the document or a part of it, given as the name of a company. The quotes are real, so the proof checks pass. **That's why the model is off by default.** Wrong values cost more than one missing value.

Before the questions and patterns were improved on the tuning documents, the model gave 8 wrong values there instead of 2. The test documents were scored with the model once, after that.

The rules' own score is flattering, because they were written after reading all 20 covers. They miss "July 7th 2026", which is written differently from every other date, and a company that isn't called a "Group".

An answer took between 2 and 37 seconds. A larger model may do better, but was not tried, because it wouldn't leave enough memory on this laptop.

## Known limits

- **A proven answer can still be wrong.** The checks show that the text is there, not that it answers the question. The title of a document is really on the page, and still isn't a company. Only a comparison with hand-checked answers can measure that.
- **"Not stated" can't be proven**, since there is nothing to quote.
- PDF text can glue a footnote number to a word, as in `6 July 20181`. A quote that ends there is rejected, even though a person would accept it.
- A quote can't continue on the next page.
- Twenty documents from one website are a small sample. A few percent difference means nothing.

## Interview questions

**Why not ask the model how sure it is?**
A model can be sure and wrong. Whether a quote is on the page is a yes or no question that code can answer the same way every time.

**Why reject a right quote with a wrong page?**
Repairing it means guessing which part of the answer to believe. Rejecting it costs one fact, and the reason is stored.

**You built a model integration and then turned it off?**
Yes, because it was measured. Fixed rules found 58 of 60 facts without a mistake. The model added one right value and four wrong ones. It stays available for sources where rules work less well, and `evaluate` shows whether it helps there.
