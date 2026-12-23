"""Tests for the rule that an answer must be proven by the document's own text."""

from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from driftwatch.config import SourceConfig, load_source
from driftwatch.extract.validate import FieldRejected, Problem
from driftwatch.facts.grounding import Answer, Fact, check_answer, check_answers, contains
from driftwatch.facts.spec import FactSpec

SOURCES = Path(__file__).parents[2] / "sources"
COVER = (
    "Opinion 30/2026 on the draft\ndecision of the Belgian\nSupervisory Authority regarding\n"
    "the Rules of the CCEP Group\nAdopted on 10 November 2026"
)
STATEMENT = (
    "Statement 2/2026 on the adequacy decision\nAdopted on 10 November 2026\n"
    "The decision for the Republic of Korea adopted on 17 December 2021 was reviewed."
)
ADOPTED = {"type": "date", "date_format": "%d %B %Y", "evidence": "Adopted on {value}"}


def fact(**data: Any) -> FactSpec:
    return FactSpec.model_validate({"question": "What?", **data})


def problem(spec: FactSpec, answer: Answer, *pages: str) -> Problem:
    with pytest.raises(FieldRejected) as info:
        check_answer(spec, answer, pages or (COVER,))
    return info.value.problem


def test_proven_date_is_converted_by_code() -> None:
    answer = Answer("10 November 2026", "Adopted on 10 November 2026", 1)
    expected = Fact(date(2026, 11, 10), "Adopted on 10 November 2026", 1)
    assert check_answer(fact(**ADOPTED), answer, [COVER]) == expected


def test_line_breaks_in_the_pdf_do_not_matter() -> None:
    answer = Answer("Belgian  Supervisory Authority", "the Belgian Supervisory\nAuthority", 1)
    assert check_answer(fact(), answer, [COVER]).value == "Belgian Supervisory Authority"


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (Answer("CCEP Group", "the rules of the CCEP Group", 1), Problem.QUOTE_NOT_FOUND),
        (Answer("CCEP Group", None, 1), Problem.QUOTE_NOT_FOUND),
        (Answer("CCEP Group", " \n", 1), Problem.QUOTE_NOT_FOUND),
        (Answer("CCEP Holding", "the CCEP Group", 1), Problem.VALUE_NOT_IN_QUOTE),
        (Answer("CCEP Group", "the CCEP Group", 2), Problem.WRONG_PAGE),
        (Answer("CCEP Group", "the CCEP Group", 0), Problem.WRONG_PAGE),
        (Answer("CCEP Group", "the CCEP Group", -1), Problem.WRONG_PAGE),
        (Answer("CCEP Group", "the CCEP Group"), Problem.WRONG_PAGE),
        (Answer("", "the CCEP Group", 1), Problem.INVALID),
        (Answer(None), Problem.MISSING),
    ],
)
def test_unproven_answers_are_rejected(answer: Answer, expected: Problem) -> None:
    assert problem(fact(), answer, COVER, "Something else") is expected


def test_page_must_exist_even_if_the_config_allows_it() -> None:
    assert problem(fact(last_page=5), Answer("CCEP", "CCEP", 3), COVER) is Problem.WRONG_PAGE


def test_quote_on_another_page_is_not_repaired() -> None:
    answer = Answer("CCEP Group", "the CCEP Group", 1)
    assert problem(fact(last_page=2), answer, "Cover", COVER) is Problem.QUOTE_NOT_FOUND


def test_date_of_another_document_is_rejected() -> None:
    other = Answer("17 December 2021", "Korea adopted on 17 December 2021", 1)
    assert problem(fact(**ADOPTED), other, STATEMENT) is Problem.NO_EVIDENCE


def test_evidence_must_belong_to_the_value_not_just_be_in_the_quote() -> None:
    both = Answer("17 December 2021", STATEMENT, 1)
    assert problem(fact(**ADOPTED), both, STATEMENT) is Problem.NO_EVIDENCE


def test_value_must_follow_the_pattern_and_be_a_real_date() -> None:
    number = Answer("Opinion 30/2026", "Opinion 30/2026 on the draft", 1)
    assert problem(fact(pattern=r"\d+/\d{4}"), number) is Problem.PATTERN_MISMATCH
    page = "Adopted on 31 February 2026"
    assert problem(fact(**ADOPTED), Answer("31 February 2026", page, 1), page) is Problem.INVALID


def test_not_stated_is_only_accepted_for_optional_facts() -> None:
    assert check_answer(fact(required=False), Answer(None), [COVER]) == Fact(None)


@pytest.mark.parametrize(
    ("text", "part", "expected"),
    [
        ("Opinion 11/2026", "1/2026", False),
        ("Opinion 1/20261", "1/2026", False),
        ("6 July 20181", "6 July 2018", False),
        ("on 10 November 2026", "0 November 2026", False),
        ("version 1.2.0", "2.0", False),
        ("Version 2.0.", "2.0", True),
        ("Opinion 1/2026, adopted", "1/2026", True),
        ("the SE SA (‘SE SA’)", "(‘SE SA’)", True),
        ("Groupe", "Group", False),
        ("a.b", "axb", False),
    ],
)
def test_only_whole_words_and_numbers_count(text: str, part: str, expected: bool) -> None:
    assert contains(text, part) is expected


def test_one_bad_answer_does_not_cost_the_others() -> None:
    specs = {"number": fact(), "group": fact(), "extra": fact()}
    answers = {
        "number": Answer("30/2026", "Opinion 30/2026", 1),
        "group": Answer("ACME", "the ACME Group", 1),
        "invented": Answer("x", "x", 1),
    }
    check = check_answers(specs, answers, [COVER])
    assert list(check.facts) == ["number"]
    assert [(p.field, p.problem) for p in check.problems] == [
        ("group", Problem.QUOTE_NOT_FOUND),
        ("extra", Problem.MISSING),
    ]


@pytest.mark.parametrize(
    "bad",
    [
        {"evidence": "Adopted on"},
        {"evidence": "{value} or {value}"},
        {"evidence": "Adopted  on {value}"},
        {"pattern": "("},
        {"date_format": "%d %B %Y"},
        {"type": "date", "date_format": "%d %B"},
        {"type": "int"},
        {"last_page": 0},
        {"question": ""},
        {"selector": "h1"},
    ],
)
def test_mistakes_in_a_fact_are_found_when_the_config_loads(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        fact(**bad)


def test_edpb_facts_load_and_accept_a_real_cover() -> None:
    specs = load_source("edpb_documents", SOURCES).facts
    assert specs is not None
    answers = {
        "number": Answer("30/2026", "Opinion 30/2026 on the draft", 1),
        "adopted": Answer("10 November 2026", "Adopted on 10 November 2026", 1),
        "authority": Answer("Belgian Supervisory Authority", "Belgian Supervisory Authority", 1),
        "organisation": Answer("CCEP Group", "Rules of the CCEP Group", 1),
    }
    check = check_answers(specs, answers, [COVER])
    assert check.problems == ()
    assert check.facts["adopted"].value == date(2026, 11, 10)


@pytest.mark.parametrize("change", ["no_pdf", "no_extract", "bad_name", "empty"])
def test_facts_need_pdfs_and_valid_names(change: str) -> None:
    data = load_source("edpb_documents", SOURCES).model_dump(mode="json", exclude_unset=True)
    if change == "no_pdf":
        del data["extract"]["pdf"]
    elif change == "no_extract":
        del data["extract"]
    elif change == "bad_name":
        data["facts"]["Bad Name"] = {"question": "What?"}
    else:
        data["facts"] = {}
    with pytest.raises(ValidationError, match="facts"):
        SourceConfig.model_validate(data)
