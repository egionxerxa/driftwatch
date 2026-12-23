"""What one fetch run did."""

from collections import Counter
from dataclasses import dataclass, field

from driftwatch.models import FetchOutcome

SUCCESS_OUTCOMES = frozenset({FetchOutcome.OK, FetchOutcome.NOT_MODIFIED, FetchOutcome.NOT_FOUND})


@dataclass
class FetchSummary:
    """Counts for one run, used for the CLI summary and the exit code."""

    source: str
    counts: Counter[FetchOutcome] = field(default_factory=Counter)
    stored_new: int = 0
    duplicates: int = 0
    links_over_limit: int = 0
    links_offsite: int = 0
    pdfs_over_limit: int = 0
    link_problems: list[tuple[str, str]] = field(default_factory=list)

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    @property
    def succeeded(self) -> bool:
        """Every URL ended in ok, not_modified or not_found, and all links could be read."""
        fetched = all(outcome in SUCCESS_OUTCOMES for outcome in self.counts)
        return fetched and not self.link_problems
