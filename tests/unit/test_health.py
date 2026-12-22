"""Tests for the limits on how much may change in one run."""

from driftwatch.extract.spec import ExtractConfig
from driftwatch.track.diff import ChangeKind
from driftwatch.track.health import suspicious_changes

SPEC = ExtractConfig.model_validate(
    {
        "item_selector": "li",
        "key": ["name"],
        "fields": {"name": {}},
        "max_changed_ratio": 0.5,
        "max_gone_ratio": 0.2,
    }
)


def test_changes_at_the_limit_are_fine() -> None:
    changes = {ChangeKind.CHANGED: 5, ChangeKind.UNCHANGED: 5, ChangeKind.GONE: 2}
    assert suspicious_changes(changes, 10, SPEC) == []


def test_every_exceeded_limit_is_reported() -> None:
    changes = {ChangeKind.CHANGED: 6, ChangeKind.UNCHANGED: 1, ChangeKind.GONE: 3}
    assert suspicious_changes(changes, 10, SPEC) == [
        "6 of 7 records changed (85.7%), above the limit of 50.0%",
        "3 of 10 records vanished (30.0%), above the limit of 20.0%",
    ]


def test_new_records_and_config_edits_are_not_suspicious() -> None:
    assert suspicious_changes({ChangeKind.NEW: 100}, 0, SPEC) == []
    assert suspicious_changes({ChangeKind.CONFIG: 100}, 100, SPEC) == []
