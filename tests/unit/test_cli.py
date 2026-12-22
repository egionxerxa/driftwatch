"""Tests for the CLI commands, summary text and exit codes."""

from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from driftwatch import cli
from driftwatch.cli import app, format_extract_summary, format_summary
from driftwatch.extract.runner import ExtractSummary
from driftwatch.fetch.runner import FetchSummary
from driftwatch.models import FetchOutcome
from driftwatch.track.diff import ChangeKind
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


def test_format_summary_matches_the_documented_layout() -> None:
    summary = FetchSummary("example_site", stored_new=7, duplicates=1)
    summary.counts.update(
        [FetchOutcome.OK] * 8
        + [FetchOutcome.NOT_MODIFIED] * 2
        + [FetchOutcome.NOT_FOUND]
        + [FetchOutcome.DISALLOWED_BY_ROBOTS]
    )
    assert format_summary(summary) == (
        "Driftwatch fetch  source=example_site\n"
        "  urls 12 | ok 8 | not modified 2 | not found 1 | blocked 0 | robots disallowed 1\n"
        "  stored 7 new raw documents (1 duplicate content skipped)"
    )


def test_format_summary_lists_problems_only_when_present() -> None:
    summary = FetchSummary("demo")
    summary.counts.update([FetchOutcome.SERVER_ERROR, FetchOutcome.SKIPPED, FetchOutcome.SKIPPED])
    assert "  problems: server error 1 | skipped 2" in format_summary(summary).splitlines()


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


def test_format_extract_summary_matches_the_documented_layout() -> None:
    summary = ExtractSummary(
        "books",
        0.1,
        pages=3,
        missing_raw=1,
        changes=Counter({ChangeKind.NEW: 50, ChangeKind.CHANGED: 2, ChangeKind.UNCHANGED: 4}),
        duplicates_merged=2,
        quarantined=4,
        failed_pages=[("https://a/x", "body is not valid utf-8")],
        drift=[("https://a/y", "item_selector 'li' matched nothing")],
    )
    assert format_extract_summary(summary) == (
        "Driftwatch extract  source=books\n"
        "  pages 3 | records 56 (new 50, changed 2, unchanged 4) | quarantined 4 (6.7%)\n"
        "  merged 2 identical duplicates\n"
        "  no raw copy yet for 1 URLs\n"
        "  failed: https://a/x: body is not valid utf-8\n"
        "  drift: https://a/y: item_selector 'li' matched nothing"
    )


def test_format_extract_summary_names_the_quarantine_limit() -> None:
    summary = ExtractSummary(
        "demo", 0.1, pages=1, changes=Counter({ChangeKind.NEW: 8}), quarantined=2
    )
    assert format_extract_summary(summary).splitlines()[-1] == (
        "  quarantine 20.0% is above the limit of 10.0%"
    )


def test_format_extract_summary_mentions_config_edits() -> None:
    summary = ExtractSummary("demo", 0.1, pages=1, changes=Counter({ChangeKind.CONFIG: 3}))
    assert "  3 records differ because the config was edited" in format_extract_summary(summary)


def test_format_extract_summary_explains_vanished_records() -> None:
    summary = ExtractSummary(
        "demo", 0.1, pages=1, changes=Counter({ChangeKind.GONE: 2, ChangeKind.RETURNED: 1})
    )
    assert "  gone 2 | returned 1" in format_extract_summary(summary)
    summary = ExtractSummary("demo", 0.1, unproven_absent=3, unproven_reason="pages differ")
    assert "  3 records not found but not marked gone: pages differ" in (
        format_extract_summary(summary)
    )


def test_format_extract_summary_says_when_nothing_was_saved() -> None:
    summary = ExtractSummary("demo", 0.1, held=["8 of 10 records changed"])
    assert format_extract_summary(summary).splitlines()[-2:] == [
        "  held back: 8 of 10 records changed",
        "  no records were saved; if the site really changed, use --accept-changes",
    ]


@pytest.mark.parametrize("flags", [[], ["--accept-changes"]])
def test_accept_changes_is_passed_to_the_extraction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str]
) -> None:
    write_source(tmp_path, "demo", "Demo")
    with (tmp_path / "demo.yaml").open("a", encoding="utf-8") as file:
        file.write(EXTRACT_BLOCK)
    accepted: list[bool] = []

    def fake_run_extract(*args: object, accept_changes: bool) -> ExtractSummary:
        accepted.append(accept_changes)
        return ExtractSummary("demo", 0.1)

    monkeypatch.setattr(cli, "open_store", lambda settings: InMemoryStore())
    monkeypatch.setattr(cli, "run_fetch", fake_run_fetch([FetchOutcome.OK]))
    monkeypatch.setattr(cli, "run_extract", fake_run_extract)
    for command in ("extract", "run"):
        runner.invoke(app, [command, "demo", *flags, "--sources-dir", str(tmp_path)])
    assert accepted == [bool(flags)] * 2
