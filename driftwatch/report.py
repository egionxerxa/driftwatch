"""The report saved for every run, and the text the CLI prints."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from driftwatch.extract.summary import ExtractSummary
from driftwatch.extract.validate import Value
from driftwatch.fetch.summary import FetchSummary
from driftwatch.models import FetchOutcome
from driftwatch.store.records import HistoryEntry
from driftwatch.track.diff import ChangeKind

Command = Literal["fetch", "extract", "run"]

TIME_FORMAT = "%Y-%m-%d %H:%M UTC"
MAIN_COUNTS = (
    ("ok", FetchOutcome.OK),
    ("not modified", FetchOutcome.NOT_MODIFIED),
    ("not found", FetchOutcome.NOT_FOUND),
    ("blocked", FetchOutcome.BLOCKED),
    ("robots disallowed", FetchOutcome.DISALLOWED_BY_ROBOTS),
)

PROBLEM_COUNTS = (
    ("captcha", FetchOutcome.CAPTCHA),
    ("rate limited", FetchOutcome.RATE_LIMITED),
    ("server error", FetchOutcome.SERVER_ERROR),
    ("network error", FetchOutcome.NETWORK_ERROR),
    ("unexpected status", FetchOutcome.UNEXPECTED_STATUS),
    ("skipped", FetchOutcome.SKIPPED),
)


@dataclass(frozen=True)
class RunReport:
    """One command run: when it ran, what each step found and whether it can be trusted."""

    run_id: str
    source: str
    command: Command
    started_at: datetime
    finished_at: datetime
    fetch: FetchSummary | None = None
    extract: ExtractSummary | None = None

    @property
    def succeeded(self) -> bool:
        """True only if every step that ran succeeded."""
        return all(step.succeeded for step in (self.fetch, self.extract) if step is not None)


def format_report(report: RunReport) -> str:
    """A saved run with its time and result, followed by the summaries it printed."""
    status = "ok" if report.succeeded else "FAILED"
    seconds = (report.finished_at - report.started_at).total_seconds()
    header = (
        f"{report.started_at.strftime(TIME_FORMAT)}  {report.command}  {status}  "
        f"{seconds:.1f}s  run={report.run_id}"
    )
    return f"{header}\n{format_summaries(report)}"


def format_summaries(report: RunReport) -> str:
    """The summaries of the steps that ran."""
    parts = []
    if report.fetch is not None:
        parts.append(format_summary(report.fetch))
    if report.extract is not None:
        parts.append(format_extract_summary(report.extract))
    return "\n".join(parts)


def format_entry(entry: HistoryEntry) -> str:
    """One history entry, with a line for every field that differs."""
    key = " ".join(f"{name}={value}" for name, value in entry.key.items())
    lines = [f"{entry.recorded_at.strftime(TIME_FORMAT)}  {entry.change.kind}  {key}"]
    lines.extend(
        f"  {change.field}: {format_value(change.old)} -> {format_value(change.new)}"
        for change in entry.change.fields
    )
    return "\n".join(lines)


def format_value(value: Value | None) -> str:
    """Text is quoted, so an empty field can't be mistaken for a value."""
    if value is None:
        return "(empty)"
    return repr(value) if isinstance(value, str) else str(value)


def format_summary(summary: FetchSummary) -> str:
    """The human-readable run summary printed after a fetch."""
    counts = summary.counts
    main_line = " | ".join(f"{label} {counts[outcome]}" for label, outcome in MAIN_COUNTS)
    lines = [
        f"Driftwatch fetch  source={summary.source}",
        f"  urls {summary.total} | {main_line}",
    ]
    problems = [
        f"{label} {counts[outcome]}" for label, outcome in PROBLEM_COUNTS if counts[outcome]
    ]
    if problems:
        lines.append(f"  problems: {' | '.join(problems)}")
    lines.append(
        f"  stored {summary.stored_new} new raw documents "
        f"({summary.duplicates} duplicate content skipped)"
    )
    if summary.links_over_limit:
        lines.append(f"  {summary.links_over_limit} more links not followed (follow.max_pages)")
    if summary.pdfs_over_limit:
        lines.append(f"  {summary.pdfs_over_limit} more PDFs not downloaded (pdf.max_files)")
    if summary.links_offsite:
        lines.append(f"  {summary.links_offsite} links to other sites not followed")
    lines.extend(f"  links: {url}: {reason}" for url, reason in summary.link_problems)
    return "\n".join(lines)


def format_extract_summary(summary: ExtractSummary) -> str:
    """The human-readable run summary printed after an extraction."""
    changes = summary.changes
    lines = [
        f"Driftwatch extract  source={summary.source}",
        f"  pages {summary.pages} | records {summary.records} "
        f"(new {changes[ChangeKind.NEW]}, changed {changes[ChangeKind.CHANGED]}, "
        f"unchanged {changes[ChangeKind.UNCHANGED]}) | "
        f"quarantined {summary.quarantined} ({summary.quarantine_ratio:.1%})",
    ]
    if changes[ChangeKind.GONE] or changes[ChangeKind.RETURNED]:
        lines.append(f"  gone {changes[ChangeKind.GONE]} | returned {changes[ChangeKind.RETURNED]}")
    if summary.unproven_absent:
        lines.append(
            f"  {summary.unproven_absent} records not found but not marked gone: "
            f"{summary.unproven_reason}"
        )
    if changes[ChangeKind.CONFIG]:
        lines.append(f"  {changes[ChangeKind.CONFIG]} records differ because the config was edited")
    if summary.duplicates_merged:
        lines.append(f"  merged {summary.duplicates_merged} identical duplicates")
    if summary.missing_raw:
        lines.append(f"  no raw copy yet for {summary.missing_raw} URLs")
    if summary.pdfs_read or summary.pdfs_unreadable:
        lines.append(f"  pdfs read {summary.pdfs_read} | unreadable {len(summary.pdfs_unreadable)}")
    if summary.pdfs_missing:
        lines.append(f"  no copy yet of {summary.pdfs_missing} PDFs")
    lines.extend(f"  pdf unreadable: {url}: {reason}" for url, reason in summary.pdfs_unreadable)
    if summary.over_pdf_limit:
        lines.append(
            f"  too many unreadable PDFs, the limit is {summary.max_unreadable_pdf_ratio:.1%}"
        )
    lines.extend(f"  failed: {url}: {reason}" for url, reason in summary.failed_pages)
    lines.extend(f"  drift: {url}: {reason}" for url, reason in summary.drift)
    if summary.over_quarantine_limit:
        lines.append(
            f"  quarantine {summary.quarantine_ratio:.1%} is above the limit of "
            f"{summary.max_quarantine_ratio:.1%}"
        )
    lines.extend(f"  held back: {reason}" for reason in summary.held)
    if summary.held:
        lines.append("  no records were saved; if the site really changed, use --accept-changes")
    return "\n".join(lines)
