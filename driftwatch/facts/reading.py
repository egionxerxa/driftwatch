"""Finding the facts of one document: fixed rules first, a model only for what they miss."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from driftwatch.extract.validate import FieldProblem, FieldRejected
from driftwatch.facts.grounding import Answer, Fact, FactCheck, check_answer, check_answers
from driftwatch.facts.rules import answer_by_rules
from driftwatch.facts.spec import FactSpec


class Model(Protocol):
    """Anything that can claim an answer; its claims are always checked."""

    def ask(self, question: str, pages: Sequence[str]) -> Answer:
        """Answer from these pages, or raise FieldRejected if the reply is unusable."""
        ...


@dataclass(frozen=True)
class Reading:
    """The checked facts of one document, and which ones the model was asked about."""

    check: FactCheck
    asked: tuple[str, ...]


def read_facts(
    specs: Mapping[str, FactSpec], pages: Sequence[str], model: Model | None = None
) -> Reading:
    """A value proven by a rule stands; the model is asked about everything else."""
    ruled = check_answers(specs, answer_by_rules(specs, pages), pages)
    if model is None:
        return Reading(ruled, ())
    facts: dict[str, Fact] = {}
    problems: list[FieldProblem] = []
    asked: list[str] = []
    for name, spec in specs.items():
        found = ruled.facts.get(name)
        if found is not None and found.value is not None:
            facts[name] = found
            continue
        asked.append(name)
        try:
            answer = model.ask(spec.question, pages[: spec.last_page])
            facts[name] = check_answer(spec, answer, pages)
        except FieldRejected as exc:
            problems.append(FieldProblem(name, exc.problem, exc.detail))
    return Reading(FactCheck(facts, tuple(problems)), tuple(asked))
