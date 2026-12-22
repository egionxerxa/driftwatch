"""Tests for the CLI commands, summary text and exit codes."""

from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from driftwatch import cli
from driftwatch.cli import app
from driftwatch.extract.summary import ExtractSummary
from driftwatch.fetch.summary import FetchSummary
from driftwatch.models import FetchOutcome
from driftwatch.store.records import HistoryEntry
from driftwatch.track.diff import Change, ChangeKind
from tests.fakes import InMemoryStore

runner = CliRunner()

SOURCE_YAML = """\
name: {name}
description: {description}
user_agent: "TestBot/1.0"
urls:
  - https://example.com/
"""


def write_source(directory: Path, name: str, description: str) -> None:
    text = SOURCE_YAML.format(name=name, description=description)
    (directory / f"{name}.yaml").write_text(text, encoding="utf-8")


def test_help_runs() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "Correctness-first" in result.output


def test_sources_lists_name_and_description(tmp_path: Path) -> None:
    write_source(tmp_path, "jobs_board", "Job listings")
    write_source(tmp_path, "alpha", "First source")
    result = runner.invoke(app, ["sources", "--sources-dir", str(tmp_path)])
    assert result.exit_code == 0
    assert result.output.splitlines() == ["alpha       First source", "jobs_board  Job listings"]


def test_sources_with_empty_folder(tmp_path: Path) -> None:
    result = runner.invoke(app, ["sources", "--sources-dir", str(tmp_path)])
    assert result.exit_code == 0
    assert "no sources found" in result.output


def test_sources_reports_invalid_config(tmp_path: Path) -> None:
    (tmp_path / "bad.yaml").write_text("name: bad\n", encoding="utf-8")
    result = runner.invoke(app, ["sources", "--sources-dir", str(tmp_path)])
    assert result.exit_code == 2
    assert "bad.yaml: user_agent" in result.output


def test_fetch_unknown_source_exits_with_config_error(tmp_path: Path) -> None:
    result = runner.invoke(app, ["fetch", "nope", "--sources-dir", str(tmp_path)])
    assert result.exit_code == 2
    assert "no source named 'nope'" in result.output


def fake_run_fetch(outcomes: list[FetchOutcome]) -> Any:
    async def run_fetch(*args: object, **kwargs: object) -> FetchSummary:
        summary = FetchSummary("demo")
        summary.counts.update(outcomes)
        return summary

    return run_fetch


@pytest.mark.parametrize(
    ("outcomes", "exit_code"),
    [
        ([FetchOutcome.OK, FetchOutcome.NOT_MODIFIED, FetchOutcome.NOT_FOUND], 0),
        ([FetchOutcome.OK, FetchOutcome.BLOCKED], 1),
        ([FetchOutcome.OK, FetchOutcome.CAPTCHA], 1),
        ([FetchOutcome.OK, FetchOutcome.SERVER_ERROR], 1),
        ([FetchOutcome.OK, FetchOutcome.DISALLOWED_BY_ROBOTS], 1),
    ],
)
def test_fetch_exit_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    outcomes: list[FetchOutcome],
    exit_code: int,
) -> None:
    write_source(tmp_path, "demo", "Demo")
    monkeypatch.setattr(cli, "run_fetch", fake_run_fetch(outcomes))
    monkeypatch.setattr(cli, "open_store", lambda settings: InMemoryStore())
    monkeypatch.setenv("DRIFTWATCH_DATA_DIR", str(tmp_path / "data"))
    result = runner.invoke(app, ["fetch", "demo", "--sources-dir", str(tmp_path)])
    assert result.exit_code == exit_code
    assert "Driftwatch fetch  source=demo" in result.output


EXTRACT_BLOCK = """\
extract:
  item_selector: li
  key: [name]
  fields:
    name: {}
"""


def test_extract_without_extract_block_exits_with_config_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_source(tmp_path, "demo", "Demo")
    opened: list[object] = []
    monkeypatch.setattr(cli, "open_store", lambda settings: opened.append(settings))
    result = runner.invoke(app, ["extract", "demo", "--sources-dir", str(tmp_path)])
    assert result.exit_code == 2
    assert "no extract block" in result.output
    assert opened == []


@pytest.mark.parametrize(
    ("summary", "exit_code"),
    [
        (ExtractSummary("demo", 0.1, pages=1, changes=Counter({ChangeKind.NEW: 10})), 0),
        (
            ExtractSummary(
                "demo", 0.1, pages=1, changes=Counter({ChangeKind.NEW: 8}), quarantined=2
            ),
            1,
        ),
        (ExtractSummary("demo", 0.1, pages=1, drift=[("https://a/", "gone")]), 1),
        (ExtractSummary("demo", 0.1, pages=1, failed_pages=[("https://a/", "bad")]), 1),
    ],
)
def test_extract_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, summary: ExtractSummary, exit_code: int
) -> None:
    write_source(tmp_path, "demo", "Demo")
    with (tmp_path / "demo.yaml").open("a", encoding="utf-8") as file:
        file.write(EXTRACT_BLOCK)
    monkeypatch.setattr(cli, "open_store", lambda settings: InMemoryStore())
    monkeypatch.setattr(cli, "run_extract", lambda *args, **kwargs: summary)
    result = runner.invoke(app, ["extract", "demo", "--sources-dir", str(tmp_path)])
    assert result.exit_code == exit_code
    assert "Driftwatch extract  source=demo" in result.output


@pytest.mark.parametrize(
    ("fetch_outcome", "extract_summary", "exit_code"),
    [
        (
            FetchOutcome.OK,
            ExtractSummary("demo", 0.1, pages=1, changes=Counter({ChangeKind.NEW: 1})),
            0,
        ),
        (
            FetchOutcome.BLOCKED,
            ExtractSummary("demo", 0.1, pages=1, changes=Counter({ChangeKind.NEW: 1})),
            1,
        ),
        (FetchOutcome.OK, ExtractSummary("demo", 0.1, drift=[("https://a/", "gone")]), 1),
    ],
)
def test_run_fetches_then_extracts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fetch_outcome: FetchOutcome,
    extract_summary: ExtractSummary,
    exit_code: int,
) -> None:
    write_source(tmp_path, "demo", "Demo")
    with (tmp_path / "demo.yaml").open("a", encoding="utf-8") as file:
        file.write(EXTRACT_BLOCK)
    monkeypatch.setattr(cli, "open_store", lambda settings: InMemoryStore())
    monkeypatch.setattr(cli, "run_fetch", fake_run_fetch([fetch_outcome]))
    monkeypatch.setattr(cli, "run_extract", lambda *args, **kwargs: extract_summary)
    result = runner.invoke(app, ["run", "demo", "--sources-dir", str(tmp_path)])
    assert result.exit_code == exit_code
    assert "Driftwatch fetch  source=demo" in result.output
    assert "Driftwatch extract  source=demo" in result.output


@pytest.mark.parametrize("flags", [[], ["--accept-changes"]])
def test_accept_changes_is_passed_to_the_extraction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str]
) -> None:
    write_source(tmp_path, "demo", "Demo")
    with (tmp_path / "demo.yaml").open("a", encoding="utf-8") as file:
        file.write(EXTRACT_BLOCK)
    accepted: list[bool] = []

    def fake_run_extract(*args: object, run_id: str, accept_changes: bool) -> ExtractSummary:
        accepted.append(accept_changes)
        return ExtractSummary("demo", 0.1)

    monkeypatch.setattr(cli, "open_store", lambda settings: InMemoryStore())
    monkeypatch.setattr(cli, "run_fetch", fake_run_fetch([FetchOutcome.OK]))
    monkeypatch.setattr(cli, "run_extract", fake_run_extract)
    for command in ("extract", "run"):
        runner.invoke(app, [command, "demo", *flags, "--sources-dir", str(tmp_path)])
    assert accepted == [bool(flags)] * 2


def test_every_run_saves_a_report_that_can_be_shown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_source(tmp_path, "demo", "Demo")
    store = InMemoryStore()
    monkeypatch.setattr(cli, "open_store", lambda settings: store)
    options = ["demo", "--sources-dir", str(tmp_path)]
    assert "no runs recorded for demo" in runner.invoke(app, ["report", *options]).output

    for outcome in (FetchOutcome.OK, FetchOutcome.BLOCKED):
        monkeypatch.setattr(cli, "run_fetch", fake_run_fetch([outcome]))
        runner.invoke(app, ["fetch", *options])
    assert [report.succeeded for report in store.reports] == [True, False]
    assert len({report.run_id for report in store.reports}) == 2

    latest = runner.invoke(app, ["report", *options])
    assert latest.exit_code == 0
    assert "fetch  FAILED" in latest.output
    assert "fetch  ok" not in latest.output
    both = runner.invoke(app, ["report", *options, "--last", "2"]).output
    assert both.index("fetch  FAILED") < both.index("fetch  ok")


def test_fetch_and_extract_of_one_run_share_a_run_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_source(tmp_path, "demo", "Demo")
    with (tmp_path / "demo.yaml").open("a", encoding="utf-8") as file:
        file.write(EXTRACT_BLOCK)
    store = InMemoryStore()
    run_ids: list[object] = []

    async def run_fetch(*args: object, **kwargs: object) -> FetchSummary:
        run_ids.append(kwargs["run_id"])
        return FetchSummary("demo")

    def run_extract(*args: object, **kwargs: object) -> ExtractSummary:
        run_ids.append(kwargs["run_id"])
        return ExtractSummary("demo", 0.1)

    monkeypatch.setattr(cli, "open_store", lambda settings: store)
    monkeypatch.setattr(cli, "run_fetch", run_fetch)
    monkeypatch.setattr(cli, "run_extract", run_extract)
    runner.invoke(app, ["run", "demo", "--sources-dir", str(tmp_path)])
    assert run_ids == [store.reports[0].run_id] * 2


def test_changes_lists_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_source(tmp_path, "demo", "Demo")
    store = InMemoryStore()
    monkeypatch.setattr(cli, "open_store", lambda settings: store)
    options = ["demo", "--sources-dir", str(tmp_path)]
    assert "no changes recorded for demo" in runner.invoke(app, ["changes", *options]).output

    seen = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
    for number in (1, 2):
        change = Change(ChangeKind.NEW)
        store.history.append(HistoryEntry({"name": f"book-{number}"}, 1, change, "run", seen))
    result = runner.invoke(app, ["changes", *options, "--limit", "1"])
    assert result.output.splitlines() == ["2026-12-22 09:00 UTC  new  name=book-2"]
