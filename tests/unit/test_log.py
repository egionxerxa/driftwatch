"""Tests for key=value logging helpers."""

import logging

import pytest

from driftwatch.errors import ConfigError
from driftwatch.log import kv, setup_logging


def test_kv_renders_simple_fields() -> None:
    assert kv("fetch_done", url="https://example.com/", status=200) == (
        "event=fetch_done url=https://example.com/ status=200"
    )


def test_kv_quotes_values_with_spaces_and_quotes() -> None:
    assert kv("note", reason='robots "5xx" error') == 'event=note reason="robots \\"5xx\\" error"'


def test_kv_quotes_empty_values() -> None:
    assert kv("note", etag="") == 'event=note etag=""'


def test_setup_logging_sets_level() -> None:
    setup_logging("debug")
    assert logging.getLogger("driftwatch").level == logging.DEBUG


def test_setup_logging_rejects_unknown_level() -> None:
    with pytest.raises(ConfigError, match="DRIFTWATCH_LOG_LEVEL"):
        setup_logging("loud")
