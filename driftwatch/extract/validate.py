"""Converting raw field values to typed values and checking them against the config."""

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from urllib.parse import urljoin, urlsplit

from driftwatch.extract.html import ParsedPage, RawItem
from driftwatch.extract.spec import ExtractConfig, FieldSpec, FieldType

Value = str | int | Decimal | date

NUMBER = re.compile(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
MINUS_SIGNS = ("-", "\u2212")
MISSING_DRIFT_RATIO = 0.5
SHOWN_VALUES = 3


class Problem(StrEnum):
    """Why a field was rejected."""

    MISSING = "missing"
    AMBIGUOUS = "ambiguous"
    PATTERN_MISMATCH = "pattern_mismatch"
    INVALID = "invalid"
    OUT_OF_RANGE = "out_of_range"
    DUPLICATE_KEY = "duplicate_key"


@dataclass(frozen=True)
class FieldProblem:
    """One rejected field of one item."""

    field: str
    problem: Problem
    detail: str


@dataclass(frozen=True)
class ValidItem:
    """An item whose fields all passed; optional fields that were absent are None."""

    position: int
    values: dict[str, Value | None]


@dataclass(frozen=True)
class InvalidItem:
    """An item kept for quarantine, with its raw values and every reason it failed.

    values holds the fields that did pass, so the item can often still be identified.
    """

    position: int
    raw: RawItem
    problems: tuple[FieldProblem, ...]
    values: dict[str, Value | None]


@dataclass(frozen=True)
class PageCheck:
    """The outcome of validating every item on one page."""

    valid: list[ValidItem]
    invalid: list[InvalidItem]
    drift: list[str]


class FieldRejected(Exception):
    """Raised by check_field when a value can't be accepted."""

    def __init__(self, problem: Problem, detail: str) -> None:
        super().__init__(detail)
        self.problem = problem
        self.detail = detail


def validate_page(page: ParsedPage, spec: ExtractConfig) -> PageCheck:
    """Split a page's items into valid and invalid ones and look for signs of drift."""
    valid: list[ValidItem] = []
    invalid: list[InvalidItem] = []
    for position, raw in enumerate(page.items):
        values: dict[str, Value | None] = {}
        problems: list[FieldProblem] = []
        for name, field in spec.fields.items():
            try:
                values[name] = check_field(field, raw[name], page.base_url)
            except FieldRejected as exc:
                problems.append(FieldProblem(name, exc.problem, exc.detail))
        if problems:
            invalid.append(InvalidItem(position, raw, tuple(problems), values))
        else:
            valid.append(ValidItem(position, values))
    return PageCheck(valid, invalid, find_drift(page, spec))


def find_drift(page: ParsedPage, spec: ExtractConfig) -> list[str]:
    """Page-level signs that the site's layout no longer matches the config."""
    if not page.items:
        return [f"item_selector {spec.item_selector!r} matched nothing"]
    drift = []
    total = len(page.items)
    for name, field in spec.fields.items():
        if not field.required:
            continue
        missing = sum(1 for item in page.items if not item[name])
        if missing / total > MISSING_DRIFT_RATIO:
            drift.append(f"required field {name!r} missing on {missing} of {total} items")
    return drift


def check_field(spec: FieldSpec, raw_values: list[str], base_url: str) -> Value | None:
    """Exactly one raw value, matching the pattern, converted and within range."""
    if not raw_values:
        if spec.required:
            raise FieldRejected(Problem.MISSING, "no value found")
        return None
    if len(raw_values) > 1:
        shown = raw_values[:SHOWN_VALUES]
        raise FieldRejected(Problem.AMBIGUOUS, f"{len(raw_values)} values found: {shown!r}")
    text = raw_values[0]
    if spec.pattern is not None and not re.fullmatch(spec.pattern, text):
        raise FieldRejected(Problem.PATTERN_MISMATCH, f"{text!r} does not match {spec.pattern!r}")
    try:
        value = convert(text, spec, base_url)
    except ValueError as exc:
        raise FieldRejected(Problem.INVALID, str(exc)) from exc
    check_range(value, spec)
    return value


def convert(text: str, spec: FieldSpec, base_url: str) -> Value:
    """Turn raw text into the field's type, raising ValueError with a readable reason."""
    match spec.type:
        case FieldType.STRING:
            return text
        case FieldType.INT:
            return parse_int(text)
        case FieldType.DECIMAL:
            return parse_decimal(text)
        case FieldType.URL:
            return parse_url(text, base_url)
        case FieldType.DATE:
            return parse_date(text, spec.date_format)


def check_range(value: Value, spec: FieldSpec) -> None:
    """Apply min and max, which the config only allows on numeric fields."""
    if not isinstance(value, int | Decimal):
        return
    if spec.min is not None and value < spec.min:
        raise FieldRejected(Problem.OUT_OF_RANGE, f"{value} is below min {spec.min}")
    if spec.max is not None and value > spec.max:
        raise FieldRejected(Problem.OUT_OF_RANGE, f"{value} is above max {spec.max}")


def parse_decimal(text: str) -> Decimal:
    """The single number in text, e.g. '£1,234.50' -> 1234.50; anything unclear is an error."""
    found = list(NUMBER.finditer(text))
    if len(found) != 1:
        raise ValueError(f"expected exactly one number in {text!r}, found {len(found)}")
    match = found[0]
    before, after = text[: match.start()], text[match.end() :]
    if before.endswith((".", ",")) or after.startswith((".", ",")):
        raise ValueError(f"number in {text!r} has an unexpected separator next to it")
    if not match.group().startswith(("+", "-")) and any(s in before + after for s in MINUS_SIGNS):
        raise ValueError(f"{text!r} has a minus sign that is not attached to the number")
    return Decimal(match.group().replace(",", ""))


def parse_int(text: str) -> int:
    """Like parse_decimal, but a fractional part (even '.0') is rejected."""
    number = parse_decimal(text)
    exponent = number.as_tuple().exponent
    if isinstance(exponent, int) and exponent < 0:
        raise ValueError(f"expected a whole number, got {text!r}")
    return int(number)


def parse_url(text: str, base_url: str) -> str:
    """Resolve a link against the page and accept only absolute http(s) URLs."""
    url = urljoin(base_url, text)
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"{text!r} is not an http(s) link")
    return url


def parse_date(text: str, date_format: str | None) -> date:
    """ISO 8601 by default, otherwise the field's date_format."""
    if date_format is None:
        return date.fromisoformat(text)
    return datetime.strptime(text, date_format).date()
