"""Command-line interface for Driftwatch."""

import asyncio
import os
import uuid
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, NoReturn

import typer

from driftwatch.config import Settings, SourceConfig, list_sources, load_source
from driftwatch.errors import DriftwatchError
from driftwatch.extract.runner import extract_spec, run_extract
from driftwatch.facts.answers import Group, load_answers
from driftwatch.facts.evaluate import download_config, evaluate, stored_pdfs
from driftwatch.facts.ollama import OllamaModel
from driftwatch.facts.runner import fact_specs, run_facts
from driftwatch.fetch.runner import run_fetch
from driftwatch.log import setup_logging
from driftwatch.report import (
    Command,
    RunReport,
    format_entry,
    format_evaluation,
    format_report,
    format_summaries,
)
from driftwatch.store.mongo import MongoStore

EXIT_PROBLEMS = 1
EXIT_CONFIG_ERROR = 2

SourcesDir = Annotated[
    Path, typer.Option("--sources-dir", help="Folder containing source YAML files.")
]
SourceName = Annotated[str, typer.Argument(help="Source name, e.g. example_site.")]
Limit = Annotated[int | None, typer.Option(min=1, help="Only fetch the first N URLs.")]
AcceptChanges = Annotated[
    bool, typer.Option("--accept-changes", help="Save even if suspiciously many records changed.")
]

UseModel = Annotated[
    bool, typer.Option("--use-model", help="Ask the local Ollama model what the rules can't find.")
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
    execute("fetch", source, sources_dir, limit=limit)


@app.command()
def extract(
    source: SourceName,
    accept_changes: AcceptChanges = False,
    sources_dir: SourcesDir = Path("sources"),
) -> None:
    """Extract records from the latest raw copy of each URL and store them."""
    execute("extract", source, sources_dir, accept_changes=accept_changes)


@app.command()
def run(
    source: SourceName,
    limit: Limit = None,
    accept_changes: AcceptChanges = False,
    sources_dir: SourcesDir = Path("sources"),
) -> None:
    """Fetch a source and then extract it; fails if either step had problems."""
    execute("run", source, sources_dir, limit=limit, accept_changes=accept_changes)


@app.command()
def facts(
    source: SourceName, use_model: UseModel = False, sources_dir: SourcesDir = Path("sources")
) -> None:
    """Read the facts of every stored PDF text, each one proven by a quote."""
    execute("facts", source, sources_dir, use_model=use_model)


@app.command(name="evaluate")
def evaluate_command(
    source: SourceName,
    group: Annotated[Group, typer.Option(help="Which hand-checked documents.")] = Group.TUNE,
    use_model: UseModel = False,
    answers_dir: Annotated[
        Path, typer.Option("--answers-dir", help="Folder with hand-checked answers.")
    ] = Path("evals"),
    sources_dir: SourcesDir = Path("sources"),
) -> None:
    """Score the facts on hand-checked documents, downloading their PDFs the first time."""
    try:
        settings, config = prepare(source, sources_dir)
        fact_specs(config)
        answers = load_answers(answers_dir / f"{source}.yaml")
        stored = stored_pdfs(config, settings.data_dir)
        wanted = [doc for doc in answers.documents if doc.group is group]
        missing = [doc for doc in wanted if doc.sha256 not in stored]
        if missing:
            with open_store(settings) as store:
                download = download_config(config, missing)
                asyncio.run(run_fetch(download, settings.data_dir, store))
        with open_model(settings, use_model) as model:
            result = evaluate(config, answers, settings.data_dir, group, model)
    except DriftwatchError as exc:
        fail(exc)
    used = settings.ollama_model if use_model else "none, rules only"
    typer.echo(format_evaluation(result, f"source={source}  group={group}  model={used}"))
    if result.skipped:
        raise typer.Exit(EXIT_PROBLEMS)


@app.command()
def report(
    source: SourceName,
    last: Annotated[int, typer.Option(min=1, help="How many runs to show.")] = 1,
    sources_dir: SourcesDir = Path("sources"),
) -> None:
    """Show the reports of the most recent runs, newest first."""
    try:
        settings, config = prepare(source, sources_dir)
        with open_store(settings) as store:
            reports = store.load_reports(config.name, last)
    except DriftwatchError as exc:
        fail(exc)
    typer.echo("\n\n".join(map(format_report, reports)) or f"no runs recorded for {source}")


@app.command()
def changes(
    source: SourceName,
    limit: Annotated[int, typer.Option(min=1, help="How many changes to show.")] = 20,
    sources_dir: SourcesDir = Path("sources"),
) -> None:
    """Show the most recent record changes, newest first."""
    try:
        settings, config = prepare(source, sources_dir)
        with open_store(settings) as store:
            history = store.load_history(config.name, limit)
    except DriftwatchError as exc:
        fail(exc)
    typer.echo("\n".join(map(format_entry, history)) or f"no changes recorded for {source}")


def execute(
    command: Command,
    source: str,
    sources_dir: Path,
    *,
    limit: int | None = None,
    accept_changes: bool = False,
    use_model: bool = False,
) -> None:
    """Run the steps of a command under one run ID, save the report and print it."""
    started_at = datetime.now(UTC)
    run_id = uuid.uuid4().hex
    fetched = extracted = found = None
    try:
        settings, config = prepare(source, sources_dir)
        if command == "facts":
            fact_specs(config)
        elif command != "fetch":
            extract_spec(config)
        with open_store(settings) as store:
            if command in ("fetch", "run"):
                fetched = asyncio.run(
                    run_fetch(config, settings.data_dir, store, run_id=run_id, limit=limit)
                )
            if command in ("extract", "run"):
                extracted = run_extract(
                    config, settings.data_dir, store, run_id=run_id, accept_changes=accept_changes
                )
            if command == "facts":
                with open_model(settings, use_model) as model:
                    found = run_facts(config, store, model)
            finished_at = datetime.now(UTC)
            result = RunReport(
                run_id, config.name, command, started_at, finished_at, fetched, extracted, found
            )
            store.save_report(result)
    except DriftwatchError as exc:
        fail(exc)
    typer.echo(format_summaries(result))
    if not result.succeeded:
        raise typer.Exit(EXIT_PROBLEMS)


def prepare(source: str, sources_dir: Path) -> tuple[Settings, SourceConfig]:
    """Read settings, set up logging and load the source config."""
    settings = Settings.from_env(os.environ)
    setup_logging(settings.log_level)
    return settings, load_source(source, sources_dir)


def open_store(settings: Settings) -> MongoStore:
    """Connect to the MongoDB named in the settings."""
    return MongoStore.connect(settings.mongo_uri, settings.mongo_db)


def open_model(settings: Settings, use_model: bool) -> AbstractContextManager[OllamaModel | None]:
    """The local model named in the settings, or nothing if it isn't wanted."""
    if not use_model:
        return nullcontext()
    return OllamaModel(settings.ollama_url, settings.ollama_model)


def fail(exc: DriftwatchError) -> NoReturn:
    """Print a clear error to stderr and stop with the config-error exit code."""
    typer.echo(f"error: {exc}", err=True)
    raise typer.Exit(EXIT_CONFIG_ERROR)
