"""Command-line interface for Driftwatch."""

import typer

app = typer.Typer(
    help="Correctness-first web crawling and extraction.",
    no_args_is_help=True,
)


@app.callback()
def main() -> None:
    """Driftwatch command-line interface."""
