"""Tests for the fixed rules, the hand-checked answers and the score."""

from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from driftwatch.config import load_source
from driftwatch.errors import ConfigError
from driftwatch.extract.validate import FieldProblem, Problem
from driftwatch.facts.answers import (
    AnsweredDocument,
    AnswerSet,
    Group,
    Truth,
    load_answers,
    wrong_quotes,
)
from driftwatch.facts.grounding import Answer, Fact, FactCheck, check_answers
from driftwatch.facts.rules import answer_by_rule, answer_by_rules
from driftwatch.facts.scoring import Verdict, judge, score, total
from driftwatch.facts.spec import FactSpec

ROOT = Path(__file__).parents[2]
COVER = (
    "Opinion 30/2026 on the draft\ndecision of the Belgian\nSupervisory Authority regarding\n"
    "the Binding Corporate\nRules of the CCEP Group\nAdopted on 10 November 2026"
)
TRUTH = Truth(value="CCEP Group", also=("CCEP",), quote="the CCEP Group", page=1)


def document(sha: str = "a", **answers: Any) -> dict[str, Any]:
    answers = answers or {"group": None}
    return {"url": f"https://x.example/{sha}", "sha256": sha * 64, "group": "tune"} | {
        "answers": answers
    }


def answer_set(*documents: dict[str, Any]) -> AnswerSet:
    return AnswerSet.model_validate({"source": "s", "documents": documents})


def check(**facts: Fact) -> FactCheck:
    return FactCheck(facts, ())


def test_rule_gives_value_quote_and_page() -> None:
    answer = answer_by_rule(r"Rules of the (\w+ Group)", ["Cover", COVER])
    assert answer == Answer("CCEP Group", "Rules of the CCEP Group", 2)
    assert answer_by_rule(r"Version (\d)", [COVER]) == Answer(None)


def test_rules_only_read_the_allowed_pages() -> None:
    spec = FactSpec(question="What?", rule=r"(CCEP)")
    assert answer_by_rules({"group": spec}, ["Cover", COVER]) == {"group": Answer(None)}
    assert answer_by_rules({"group": FactSpec(question="What?")}, [COVER]) == {}


@pytest.mark.parametrize("rule", ["(", "no group", "(two) (groups)"])
def test_rule_must_have_one_group(rule: str) -> None:
    with pytest.raises(ValidationError):
        FactSpec(question="What?", rule=rule)


def test_edpb_rules_read_a_cover() -> None:
    specs = load_source("edpb_documents", ROOT / "sources").facts
    assert specs is not None
    result = check_answers(specs, answer_by_rules(specs, [COVER]), [COVER])
    assert result.problems == ()
    assert {name: fact.value for name, fact in result.facts.items()} == {
        "number": "30/2026",
        "adopted": date(2026, 11, 10),
        "authority": "Belgian Supervisory Authority",
        "organisation": "CCEP Group",
    }


@pytest.mark.parametrize(
    ("fact", "truth", "expected"),
    [
        (Fact("CCEP Group"), TRUTH, Verdict.RIGHT),
        (Fact("CCEP"), TRUTH, Verdict.RIGHT),
        (Fact("ACME Group"), TRUTH, Verdict.WRONG),
        (Fact("CCEP Group"), None, Verdict.WRONG),
        (Fact(None), TRUTH, Verdict.MISSED),
        (Fact(None), None, Verdict.RIGHT_NOT_STATED),
    ],
)
def test_verdicts(fact: Fact, truth: Truth | None, expected: Verdict) -> None:
    assert judge("group", check(group=fact), truth) is expected


def test_rejected_and_unanswered_facts_count_as_rejected() -> None:
    problem = FieldProblem("group", Problem.QUOTE_NOT_FOUND, "")
    assert judge("group", FactCheck({}, (problem,)), TRUTH) is Verdict.REJECTED
    assert judge("group", check(), None) is Verdict.REJECTED


def test_accuracy_counts_accepted_values_and_found_counts_stated_facts() -> None:
    facts = [Fact("CCEP Group"), Fact("ACME"), Fact(None)]
    results: list[tuple[FactCheck, dict[str, Truth | None]]]
    results = [(check(group=fact), {"group": TRUTH}) for fact in facts]
    results += [(check(group=Fact(None)), {"group": None}), (check(), {"group": TRUTH})]
    group = score(results)["group"]
    assert (group.accuracy, group.found, group.stated) == (1 / 2, 1 / 4, 4)
    both = total([group, group])
    assert (both.stated, both.counts[Verdict.WRONG], group.stated) == (8, 2, 4)


def test_score_without_values_has_no_percentage() -> None:
    empty = score([(check(group=Fact(None)), {"group": None})])["group"]
    assert (empty.accuracy, empty.found) == (None, None)


def test_mistakes_in_the_answer_set_are_errors() -> None:
    with pytest.raises(ValidationError, match="listed twice"):
        answer_set(document("a"), document("a"))
    with pytest.raises(ValidationError, match="same facts"):
        answer_set(document("a"), document("b", other=None))
    with pytest.raises(ValidationError):
        Truth(value="x", quote="", page=1)


def test_answers_must_fit_the_facts_of_the_source() -> None:
    text = answer_set(document(group=TRUTH.model_dump()))
    text.check_facts({"group": FactSpec(question="What?")})
    with pytest.raises(ConfigError, match="wrong type"):
        text.check_facts({"group": FactSpec.model_validate({"question": "?", "type": "date"})})
    with pytest.raises(ConfigError, match="don't match"):
        text.check_facts({"other": FactSpec(question="What?")})


def test_wrong_quotes_are_found() -> None:
    truths = {
        "good": TRUTH,
        "typo": TRUTH.model_copy(update={"quote": "the CCEP Grup"}),
        "page": TRUTH.model_copy(update={"page": 2}),
        "none": None,
    }
    doc = AnsweredDocument(url="u", sha256="a" * 64, group=Group.TUNE, answers=truths)
    assert wrong_quotes(doc, [COVER]) == ["typo", "page"]


def test_edpb_answer_file_fits_its_source() -> None:
    answers = load_answers(ROOT / "evals" / "edpb_documents.yaml")
    specs = load_source(answers.source, ROOT / "sources").facts
    assert specs is not None
    answers.check_facts(specs)
    groups = [doc.group for doc in answers.documents]
    assert (groups.count(Group.TUNE), groups.count(Group.TEST)) == (10, 10)


def test_broken_answer_file_is_a_config_error(tmp_path: Path) -> None:
    path = tmp_path / "answers.yaml"
    path.write_text("source: s\ndocuments: []\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="documents"):
        load_answers(path)
