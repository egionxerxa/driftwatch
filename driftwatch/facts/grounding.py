"""Accepting an answer only if the document's own text proves it."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from driftwatch.extract.validate import FieldProblem, FieldRejected, Problem, Value, check_field
from driftwatch.facts.spec import VALUE, FactSpec


@dataclass(frozen=True)
class Answer:
    """What a model claims: the value as written, the quote that shows it, and its page.

    A value of None means the document doesn't state the fact.
    """

    value: str | None
    quote: str | None = None
    page: int | None = None


@dataclass(frozen=True)
class Fact:
    """An accepted answer; a value of None means 'not stated', which no quote can prove."""

    value: Value | None
    quote: str | None = None
    page: int | None = None


@dataclass(frozen=True)
class FactCheck:
    """The accepted facts of one document, and every rejected one with its reason."""

    facts: dict[str, Fact]
    problems: tuple[FieldProblem, ...]


def check_answers(
    specs: Mapping[str, FactSpec], answers: Mapping[str, Answer], pages: Sequence[str]
) -> FactCheck:
    """Check each fact on its own, so one bad answer doesn't cost the others."""
    facts: dict[str, Fact] = {}
    problems = []
    for name, spec in specs.items():
        answer = answers.get(name)
        try:
            if answer is None:
                raise FieldRejected(Problem.MISSING, "no answer given")
            facts[name] = check_answer(spec, answer, pages)
        except FieldRejected as exc:
            problems.append(FieldProblem(name, exc.problem, exc.detail))
    return FactCheck(facts, tuple(problems))


def check_answer(spec: FactSpec, answer: Answer, pages: Sequence[str]) -> Fact:
    """The quote must be on the page, the value in the quote, and the value must be valid."""
    if answer.value is None:
        return Fact(check_field(spec.field, [], ""))
    value, quote = _one_line(answer.value), _one_line(answer.quote or "")
    if not value:
        raise FieldRejected(Problem.INVALID, "the value is empty")
    if not quote:
        raise FieldRejected(Problem.QUOTE_NOT_FOUND, "no quote given")
    page = answer.page
    if page is None or not 1 <= page <= min(spec.last_page, len(pages)):
        raise FieldRejected(Problem.WRONG_PAGE, f"page {page} is not one of the pages to read")
    if not contains(_one_line(pages[page - 1]), quote):
        raise FieldRejected(Problem.QUOTE_NOT_FOUND, f"{quote!r} is not on page {page}")
    if not contains(quote, value):
        raise FieldRejected(Problem.VALUE_NOT_IN_QUOTE, f"{value!r} is not in {quote!r}")
    if spec.evidence is not None:
        expected = spec.evidence.replace(VALUE, value)
        if not contains(quote, expected):
            raise FieldRejected(Problem.NO_EVIDENCE, f"{expected!r} is not in {quote!r}")
    return Fact(check_field(spec.field, [value], ""), quote, page)


def contains(text: str, part: str) -> bool:
    """Whether part is in text as whole words and numbers: '1/2026' isn't in '11/2026'."""
    before = r"(?<!\w)" if re.match(r"\w", part) else ""
    after = r"(?!\w)" if re.search(r"\w\Z", part) else ""
    if re.match(r"\d", part):
        before += r"(?<!\d[.,/-])"
    if re.search(r"\d\Z", part):
        after += r"(?![.,/-]\d)"
    return re.search(before + re.escape(part) + after, text) is not None


def _one_line(text: str) -> str:
    """Line breaks and repeated spaces come from the PDF's layout, so they don't count."""
    return " ".join(text.split())
