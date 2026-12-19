"""Smoke tests for the CLI entry point."""

from typer.testing import CliRunner

from driftwatch.cli import app


def test_help_runs() -> None:
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "Correctness-first" in result.output
