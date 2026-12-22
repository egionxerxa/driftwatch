"""Tests for comparing stored and newly extracted values."""

from datetime import date
from decimal import Decimal

from driftwatch.track.diff import (
    Change,
    ChangeKind,
    FieldChange,
    Snapshot,
    detect_change,
    diff_values,
)

BOOK = Snapshot({"title": "Attic", "price": Decimal("51.77"), "stock": None}, "config-1")


def test_first_sighting_is_new() -> None:
    assert detect_change(None, BOOK) == Change(ChangeKind.NEW)


def test_equal_values_are_unchanged_even_after_a_config_edit() -> None:
    assert detect_change(BOOK, BOOK) == Change(ChangeKind.UNCHANGED)
    assert detect_change(BOOK, Snapshot(BOOK.values, "config-2")).kind is ChangeKind.UNCHANGED


def test_changed_value_lists_old_and_new() -> None:
    new = Snapshot({**BOOK.values, "price": Decimal("49.99")}, "config-1")
    assert detect_change(BOOK, new) == Change(
        ChangeKind.CHANGED, (FieldChange("price", Decimal("51.77"), Decimal("49.99")),)
    )


def test_difference_after_a_config_edit_is_not_a_site_change() -> None:
    new = Snapshot({**BOOK.values, "price": Decimal("49.99")}, "config-2")
    assert detect_change(BOOK, new).kind is ChangeKind.CONFIG


def test_decimals_compare_by_value_not_by_digits() -> None:
    assert diff_values({"price": Decimal("50.0")}, {"price": Decimal("50.00")}) == ()


def test_values_appearing_and_disappearing_are_changes() -> None:
    old = {"stock": None, "published": date(2026, 1, 2)}
    new = {"stock": 3, "published": None}
    assert diff_values(old, new) == (
        FieldChange("stock", None, 3),
        FieldChange("published", date(2026, 1, 2), None),
    )


def test_added_and_removed_fields_are_reported() -> None:
    assert diff_values({"old": "x", "same": 1}, {"same": 1, "added": "y"}) == (
        FieldChange("added", None, "y"),
        FieldChange("old", "x", None),
    )
