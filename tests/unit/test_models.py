"""Tests for shared data models."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from driftwatch.models import FetchOutcome, FetchResult, RawDocument


def test_outcome_values_are_snake_case_strings() -> None:
    assert FetchOutcome("disallowed_by_robots") is FetchOutcome.DISALLOWED_BY_ROBOTS
    assert len(FetchOutcome) == 11


def test_fetch_result_requires_timezone_aware_time() -> None:
    with pytest.raises(ValidationError, match="fetched_at"):
        FetchResult(
            url="https://example.com/",
            final_url="https://example.com/",
            outcome=FetchOutcome.OK,
            attempt_count=1,
            elapsed_ms=5,
            fetched_at=datetime(2026, 1, 1),
        )


def test_raw_document_rejects_bad_sha256() -> None:
    with pytest.raises(ValidationError, match="sha256"):
        RawDocument(
            source="demo",
            url="https://example.com/",
            content_type="text/html",
            sha256="not-a-hash",
            blob_key="raw/demo/no/no.html",
            size_bytes=3,
            fetched_at=datetime.now(UTC),
        )
