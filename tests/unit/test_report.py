"""Tests for run reports and the text built from them."""

from collections import Counter
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from driftwatch.extract.summary import ExtractSummary
from driftwatch.fetch.summary import FetchSummary
from driftwatch.models import FetchOutcome
from driftwatch.report import (
    RunReport,
    format_entry,
    format_extract_summary,
    format_report,
    format_summary,
)
from driftwatch.store.documents import report_fields, to_report
from driftwatch.store.records import HistoryEntry
from driftwatch.track.diff import Change, ChangeKind, FieldChange

START = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)


def make_report() -> RunReport:
    return RunReport(
        "abc123",
        "demo",
        "run",
        START,
        START + timedelta(seconds=3.2),
        FetchSummary("demo", Counter({FetchOutcome.OK: 2}), stored_new=2),
        ExtractSummary(
            "demo",
            0.1,
            pages=2,
            changes=Counter({ChangeKind.CHANGED: 1}),
            held=["1 of 1 records changed"],
            drift=[("https://a/", "gone")],
        ),
    )


def test_a_run_succeeds_only_if_every_step_did() -> None:
    report = make_report()
    assert report.succeeded is False
    assert RunReport("x", "demo", "fetch", START, START, report.fetch).succeeded is True


def test_report_shows_time_result_and_summaries() -> None:
    lines = format_report(make_report()).splitlines()
    assert lines[0] == "2026-12-22 09:00 UTC  run  FAILED  3.2s  run=abc123"
    assert lines[1] == "Driftwatch fetch  source=demo"
    assert "Driftwatch extract  source=demo" in lines


def test_report_survives_a_round_trip_through_a_document() -> None:
    report = make_report()
    restored = to_report({"run_id": report.run_id, **report_fields(report)})
    assert restored == report
    assert format_report(restored) == format_report(report)


def test_entry_lists_old_and_new_values() -> None:
    change = Change(
        ChangeKind.CHANGED,
        (
            FieldChange("price", Decimal("51.77"), Decimal("49.99")),
            FieldChange("stock", "In stock", None),
            FieldChange("published", None, date(2026, 1, 2)),
        ),
    )
    entry = HistoryEntry({"url": "https://a/x"}, 2, change, "abc123", START)
    assert format_entry(entry).splitlines() == [
        "2026-12-22 09:00 UTC  changed  url=https://a/x",
        "  price: 51.77 -> 49.99",
        "  stock: 'In stock' -> (empty)",
        "  published: (empty) -> 2026-01-02",
    ]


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


def test_format_extract_summary_lists_unreadable_pdfs() -> None:
    summary = ExtractSummary(
        "demo",
        0.1,
        pdfs_read=1,
        pdfs_missing=2,
        pdfs_unreadable=[("https://a/x.pdf", "PDF is encrypted")],
        max_unreadable_pdf_ratio=0.25,
    )
    lines = format_extract_summary(summary).splitlines()
    assert lines[2:] == [
        "  pdfs read 1 | unreadable 1",
        "  no copy yet of 2 PDFs",
        "  pdf unreadable: https://a/x.pdf: PDF is encrypted",
        "  too many unreadable PDFs, the limit is 25.0%",
    ]
