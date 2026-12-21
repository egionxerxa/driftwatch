"""Command-line interface for Driftwatch."""

import asyncio
import os
from pathlib import Path
from typing import Annotated, NoReturn

import typer

from driftwatch.config import Settings, list_sources, load_source
from driftwatch.errors import DriftwatchError
from driftwatch.fetch.runner import FetchSummary, run_fetch
from driftwatch.log import setup_logging
from driftwatch.models import FetchOutcome
from driftwatch.store.mongo import MongoStore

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
    source: Annotated[str, typer.Argument(help="Source name, e.g. example_site.")],
    limit: Annotated[int | None, typer.Option(min=1, help="Only fetch the first N URLs.")] = None,
    sources_dir: SourcesDir = Path("sources"),
) -> None:
    """Fetch a source's URLs politely, store raw responses and print a summary."""
    try:
        settings = Settings.from_env(os.environ)
        setup_logging(settings.log_level)
        config = load_source(source, sources_dir)
        with open_store(settings) as store:
            summary = asyncio.run(run_fetch(config, settings.data_dir, store, limit=limit))
    except DriftwatchError as exc:
        fail(exc)
    typer.echo(format_summary(summary))
    if not summary.succeeded:
        raise typer.Exit(EXIT_PROBLEMS)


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


def fail(exc: DriftwatchError) -> NoReturn:
    """Print a clear error to stderr and stop with the config-error exit code."""
    typer.echo(f"error: {exc}", err=True)
    raise typer.Exit(EXIT_CONFIG_ERROR)
