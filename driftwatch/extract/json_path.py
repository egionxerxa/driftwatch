"""Small paths into JSON: names separated by dots, and [*] for every element of a list."""

import re
from typing import Any

EACH = "[*]"
STEP = re.compile(r"\.([^.\[\]*$\s]+)|(\[\*\])")

KINDS = ((dict, "an object"), (list, "a list"), (str, "text or a number"), (bool, "true or false"))


def parse_item_path(text: str) -> tuple[str, ...]:
    """Steps from the top of the page, e.g. '$.jobs[*]' -> ('jobs', '[*]')."""
    if not text.startswith("$"):
        raise ValueError(f"invalid path {text!r}: it must start with $, the whole page")
    return _parse_steps(text.removeprefix("$"), text)


def parse_field_path(text: str) -> tuple[str, ...]:
    """Steps from the item, e.g. 'company.name' -> ('company', 'name')."""
    if not text or text.startswith((".", "$")):
        raise ValueError(f"invalid path {text!r}: it must start with a name inside the item")
    return _parse_steps(text if text.startswith("[") else f".{text}", text)


def find(value: Any, steps: tuple[str, ...]) -> list[Any]:
    """Every value the steps lead to; a missing name or null leads nowhere.

    A step that doesn't fit the data raises ValueError, because the structure isn't as expected.
    """
    values = [value]
    for step in steps:
        values = [child for parent in values for child in _children(parent, step)]
    return values


def kind(value: Any) -> str:
    """What a value is, for error messages."""
    return next((name for type_, name in KINDS if isinstance(value, type_)), "null")


def _parse_steps(steps: str, original: str) -> tuple[str, ...]:
    found = []
    position = 0
    while position < len(steps):
        match = STEP.match(steps, position)
        if match is None:
            raise ValueError(f"invalid path {original!r}: use names, dots and [*]")
        found.append(match.group(1) or EACH)
        position = match.end()
    return tuple(found)


def _children(parent: Any, step: str) -> list[Any]:
    if parent is None:
        return []
    if step == EACH:
        if not isinstance(parent, list):
            raise ValueError(f"expected a list for [*], found {kind(parent)}")
        return parent
    if not isinstance(parent, dict):
        raise ValueError(f"expected an object with {step!r}, found {kind(parent)}")
    return [parent[step]] if step in parent else []
