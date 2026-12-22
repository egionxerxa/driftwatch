"""Comparing a record's stored values with the ones just extracted."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from driftwatch.extract.validate import Value

Values = Mapping[str, Value | None]


class ChangeKind(StrEnum):
    """What happened to a record since it was last stored."""

    NEW = "new"
    UNCHANGED = "unchanged"
    CHANGED = "changed"
    CONFIG = "config"
    GONE = "gone"
    RETURNED = "returned"


@dataclass(frozen=True)
class Snapshot:
    """A record's values and the fingerprint of the config that read them."""

    values: Values
    config_hash: str


@dataclass(frozen=True)
class FieldChange:
    """One field whose value differs; None means the field was empty or not configured."""

    field: str
    old: Value | None
    new: Value | None


@dataclass(frozen=True)
class Change:
    """The kind of change and the fields that differ."""

    kind: ChangeKind
    fields: tuple[FieldChange, ...] = ()


def detect_change(old: Snapshot | None, new: Snapshot) -> Change:
    """Compare two snapshots; after a config edit we can't blame the site for differences."""
    if old is None:
        return Change(ChangeKind.NEW)
    fields = diff_values(old.values, new.values)
    if not fields:
        return Change(ChangeKind.UNCHANGED)
    if old.config_hash != new.config_hash:
        return Change(ChangeKind.CONFIG, fields)
    return Change(ChangeKind.CHANGED, fields)


def diff_values(old: Values, new: Values) -> tuple[FieldChange, ...]:
    """Every field whose value differs, in the new config's order, then removed fields."""
    names = [*new, *(name for name in old if name not in new)]
    return tuple(
        FieldChange(name, old.get(name), new.get(name))
        for name in names
        if old.get(name) != new.get(name)
    )
