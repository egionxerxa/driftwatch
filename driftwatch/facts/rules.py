"""Answering a fact with a fixed rule instead of a model, as the score to beat."""

import re
from collections.abc import Mapping, Sequence

from driftwatch.facts.grounding import Answer, one_line
from driftwatch.facts.spec import FactSpec


def answer_by_rules(specs: Mapping[str, FactSpec], pages: Sequence[str]) -> dict[str, Answer]:
    """An answer for every fact that has a rule."""
    return {
        name: answer_by_rule(spec.rule, pages[: spec.last_page])
        for name, spec in specs.items()
        if spec.rule is not None
    }


def answer_by_rule(rule: str, pages: Sequence[str]) -> Answer:
    """The first match on the earliest page; the rule's group is the value."""
    for number, page in enumerate(pages, start=1):
        match = re.search(rule, one_line(page))
        if match is not None:
            return Answer(match.group(1), match.group(), number)
    return Answer(None)
