"""Command-line interface for Driftwatch."""

import asyncio
import os
from pathlib import Path
from typing import Annotated, NoReturn

import typer

from driftwatch.config import Settings, SourceConfig, list_sources, load_source
from driftwatch.errors import DriftwatchError
from driftwatch.extract.runner import ExtractSummary, extract_spec, run_extract
from driftwatch.fetch.runner import FetchSummary, run_fetch
from driftwatch.log import setup_logging
from driftwatch.models import FetchOutcome
from driftwatch.store.mongo import MongoStore
from driftwatch.track.diff import ChangeKind

EXIT_PROBLEMS = 1
EXIT_CONFIG_ERROR = 2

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

SourcesDir = Annotated[
    Path, typer.Option("--sources-dir", help="Folder containing source YAML files.")
]
SourceName = Annotated[str, typer.Argument(help="Source name, e.g. example_site.")]
Limit = Annotated[int | None, typer.Option(min=1, help="Only fetch the first N URLs.")]
AcceptChanges = Annotated[
    bool, typer.Option("--accept-changes", help="Save even if suspiciously many records changed.")
]

app = typer.Typer(
    help="Correctness-first web crawling and extraction.",
    no_args_is_help=True,
)


@app.callback()
def main() -> None:
    """Driftwatch command-line interface."""


@app.command()
def sources(sources_dir: SourcesDir = Path("sources")) -> None:
    """List configured sources with their descriptions."""
    try:
        configs = list_sources(sources_dir)
    except DriftwatchError as exc:
        fail(exc)
    if not configs:
        typer.echo(f"no sources found in {sources_dir}")
        return
    width = max(len(config.name) for config in configs)
    for config in configs:
        typer.echo(f"{config.name:<{width}}  {config.description}")


@app.command()
def fetch(
    source: SourceName, limit: Limit = None, sources_dir: SourcesDir = Path("sources")
) -> None:
    """Fetch a source's URLs politely, store raw responses and print a summary."""
    try:
        settings, config = prepare(source, sources_dir)
        with open_store(settings) as store:
            summary = asyncio.run(run_fetch(config, settings.data_dir, store, limit=limit))
    except DriftwatchError as exc:
        fail(exc)
    typer.echo(format_summary(summary))
    if not summary.succeeded:
        raise typer.Exit(EXIT_PROBLEMS)


@app.command()
def extract(
    source: SourceName,
    accept_changes: AcceptChanges = False,
    sources_dir: SourcesDir = Path("sources"),
) -> None:
    """Extract records from the latest raw copy of each URL and store them."""
    try:
        settings, config = prepare(source, sources_dir)
        extract_spec(config)
        with open_store(settings) as store:
            summary = run_extract(config, settings.data_dir, store, accept_changes=accept_changes)
    except DriftwatchError as exc:
        fail(exc)
    typer.echo(format_extract_summary(summary))
    if not summary.succeeded:
        raise typer.Exit(EXIT_PROBLEMS)


@app.command()
def run(
    source: SourceName,
    limit: Limit = None,
    accept_changes: AcceptChanges = False,
    sources_dir: SourcesDir = Path("sources"),
) -> None:
    """Fetch a source and then extract it; fails if either step had problems."""
    try:
        settings, config = prepare(source, sources_dir)
        extract_spec(config)
        with open_store(settings) as store:
            fetched = asyncio.run(run_fetch(config, settings.data_dir, store, limit=limit))
            extracted = run_extract(config, settings.data_dir, store, accept_changes=accept_changes)
    except DriftwatchError as exc:
        fail(exc)
    typer.echo(format_summary(fetched))
    typer.echo(format_extract_summary(extracted))
    if not (fetched.succeeded and extracted.succeeded):
        raise typer.Exit(EXIT_PROBLEMS)


def prepare(source: str, sources_dir: Path) -> tuple[Settings, SourceConfig]:
    """Read settings, set up logging and load the source config."""
    settings = Settings.from_env(os.environ)
    setup_logging(settings.log_level)
    return settings, load_source(source, sources_dir)


def open_store(settings: Settings) -> MongoStore:
    """Connect to the MongoDB named in the settings."""
    return MongoStore.connect(settings.mongo_uri, settings.mongo_db)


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


def fail(exc: DriftwatchError) -> NoReturn:
    """Print a clear error to stderr and stop with the config-error exit code."""
    typer.echo(f"error: {exc}", err=True)
    raise typer.Exit(EXIT_CONFIG_ERROR)
