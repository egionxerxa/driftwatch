"""What one extraction run found."""

from collections import Counter
from dataclasses import dataclass, field

from driftwatch.track.diff import ChangeKind


@dataclass
class ExtractSummary:
    """Counts and problems for one extraction run, used for the CLI summary and exit code."""

    source: str
    max_quarantine_ratio: float
    pages: int = 0
    missing_raw: int = 0
    links_over_limit: int = 0
    changes: Counter[ChangeKind] = field(default_factory=Counter)
    duplicates_merged: int = 0
    quarantined: int = 0
    pdfs_read: int = 0
    pdfs_missing: int = 0
    pdfs_unreadable: list[tuple[str, str]] = field(default_factory=list)
    max_unreadable_pdf_ratio: float = 1.0
    unproven_absent: int = 0
    unproven_reason: str | None = None
    held: list[str] = field(default_factory=list)
    failed_pages: list[tuple[str, str]] = field(default_factory=list)
    drift: list[tuple[str, str]] = field(default_factory=list)

    @property
    def records(self) -> int:
        """Records extracted in this run; vanished ones were not."""
        return self.changes.total() - self.changes[ChangeKind.GONE]

    @property
    def quarantine_ratio(self) -> float:
        items = self.records + self.quarantined
        return self.quarantined / items if items else 0.0

    @property
    def over_quarantine_limit(self) -> bool:
        return self.quarantine_ratio > self.max_quarantine_ratio

    @property
    def over_pdf_limit(self) -> bool:
        """One odd PDF is normal; many unreadable ones mean something is broken."""
        unreadable = len(self.pdfs_unreadable)
        total = self.pdfs_read + unreadable
        return total > 0 and unreadable / total > self.max_unreadable_pdf_ratio

    @property
    def succeeded(self) -> bool:
        """No failed pages, no drift, nothing held back, quarantine and PDFs within limits."""
        problems = self.failed_pages or self.drift or self.held
        return not (problems or self.over_quarantine_limit or self.over_pdf_limit)
