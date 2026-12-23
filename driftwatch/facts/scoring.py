"""Comparing checked facts with the hand-checked answers."""

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from driftwatch.extract.validate import Value
from driftwatch.facts.answers import Truth
from driftwatch.facts.grounding import FactCheck


class Verdict(StrEnum):
    """How one fact of one document turned out."""

    RIGHT = "right"
    RIGHT_NOT_STATED = "right_not_stated"
    WRONG = "wrong"
    MISSED = "missed"
    REJECTED = "rejected"


@dataclass
class Score:
    """How often each verdict was given."""

    counts: Counter[Verdict] = field(default_factory=Counter)
    stated: int = 0

    @property
    def accepted_values(self) -> int:
        """How many values got through the checks."""
        return self.counts[Verdict.RIGHT] + self.counts[Verdict.WRONG]

    @property
    def accuracy(self) -> float | None:
        """The share of accepted values that are right; None if there were none."""
        if not self.accepted_values:
            return None
        return self.counts[Verdict.RIGHT] / self.accepted_values

    @property
    def found(self) -> float | None:
        """The share of facts stated in the documents that were found and right."""
        return self.counts[Verdict.RIGHT] / self.stated if self.stated else None


def judge(name: str, check: FactCheck, truth: Truth | None) -> Verdict:
    """Compare one fact with the truth; a missing answer counts as rejected."""
    if name not in check.facts:
        return Verdict.REJECTED
    value = check.facts[name].value
    if value is None:
        return Verdict.RIGHT_NOT_STATED if truth is None else Verdict.MISSED
    return Verdict.RIGHT if truth is not None and _matches(value, truth) else Verdict.WRONG


def score(results: Iterable[tuple[FactCheck, Mapping[str, Truth | None]]]) -> dict[str, Score]:
    """One score per fact, over all documents."""
    scores: dict[str, Score] = {}
    for check, truths in results:
        for name, truth in truths.items():
            entry = scores.setdefault(name, Score())
            entry.counts[judge(name, check, truth)] += 1
            entry.stated += truth is not None
    return scores


def total(scores: Iterable[Score]) -> Score:
    """All facts together."""
    result = Score()
    for entry in scores:
        result.counts.update(entry.counts)
        result.stated += entry.stated
    return result


def _matches(value: Value, truth: Truth) -> bool:
    return value == truth.value or value in truth.also
