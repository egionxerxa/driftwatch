"""Spotting runs whose changes look more like a broken selector than a changed site."""

from collections.abc import Mapping

from driftwatch.extract.spec import ExtractConfig
from driftwatch.track.diff import ChangeKind


def suspicious_changes(
    changes: Mapping[ChangeKind, int], live_before: int, spec: ExtractConfig
) -> list[str]:
    """A reason for every limit this run's changes exceed."""
    changed = changes.get(ChangeKind.CHANGED, 0)
    compared = changed + changes.get(ChangeKind.UNCHANGED, 0)
    checks = (
        ("changed", changed, compared, spec.max_changed_ratio),
        ("vanished", changes.get(ChangeKind.GONE, 0), live_before, spec.max_gone_ratio),
    )
    return [
        f"{count} of {total} records {label} ({count / total:.1%}), above the limit of {limit:.1%}"
        for label, count, total, limit in checks
        if total and count / total > limit
    ]
