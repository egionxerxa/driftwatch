"""Converting raw field values to typed values and checking them against the config."""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from urllib.parse import urljoin, urlsplit

from driftwatch.extract.page import ParsedPage, RawItem
from driftwatch.extract.spec import UNIX, ExtractConfig, FieldSpec, FieldType, NumberFormat

Value = str | int | Decimal | date

UNIX_SECONDS = re.compile(r"[0-9]{1,11}")
MINUS_SIGNS = ("-", "\u2212")
MISSING_DRIFT_RATIO = 0.5
SHOWN_VALUES = 3


def _number_pattern(number_format: NumberFormat) -> re.Pattern[str]:
    """Plain digits or groups of three, which never start with 0: '0,123' isn't 123."""
    group, point = re.escape(number_format.group), re.escape(number_format.point)
    return re.compile(rf"[+-]?(?:[1-9]\d{{0,2}}(?:{group}\d{{3}})+|\d+)(?:{point}\d+)?")


NUMBERS = {number_format: _number_pattern(number_format) for number_format in NumberFormat}


class Problem(StrEnum):
    """Why a field was rejected."""

    MISSING = "missing"
    AMBIGUOUS = "ambiguous"
    PATTERN_MISMATCH = "pattern_mismatch"
    UNMAPPED = "unmapped"
    INVALID = "invalid"
    OUT_OF_RANGE = "out_of_range"
    DUPLICATE_KEY = "duplicate_key"
    WRONG_PAGE = "wrong_page"
    QUOTE_NOT_FOUND = "quote_not_found"
    VALUE_NOT_IN_QUOTE = "value_not_in_quote"
    NO_EVIDENCE = "no_evidence"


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
            unreadable = page.unreadable.get((position, name))
            if unreadable:
                problems.append(FieldProblem(name, Problem.INVALID, unreadable))
                continue
            try:
                values[name] = check_field(field, raw[name], page.base_url)
            except FieldRejected as exc:
                problems.append(FieldProblem(name, exc.problem, exc.detail))
        if problems:
            invalid.append(InvalidItem(position, raw, tuple(problems), values))
        else:
            valid.append(ValidItem(position, values))
    return PageCheck(valid, invalid, find_drift(page.items, spec))


def find_drift(items: list[RawItem], spec: ExtractConfig) -> list[str]:
    """Signs that the site's layout no longer matches the config."""
    if not items:
        option = "item_path" if spec.is_json else "item_selector"
        return [f"{option} {spec.item_locator!r} matched nothing"]
    drift = []
    total = len(items)
    for name, field in spec.fields.items():
        if not field.required:
            continue
        missing = sum(1 for item in items if not item[name])
        if missing / total > MISSING_DRIFT_RATIO:
            drift.append(f"required field {name!r} missing on {missing} of {total} items")
    return drift


def check_field(spec: FieldSpec, raw_values: list[str], base_url: str) -> Value | None:
    """Exactly one raw value: looked up in the map, or matched, converted and within range."""
    if not raw_values:
        if spec.required:
            raise FieldRejected(Problem.MISSING, "no value found")
        return None
    if len(raw_values) > 1:
        shown = raw_values[:SHOWN_VALUES]
        raise FieldRejected(Problem.AMBIGUOUS, f"{len(raw_values)} values found: {shown!r}")
    text = raw_values[0]
    if spec.map is not None:
        if text not in spec.map:
            raise FieldRejected(Problem.UNMAPPED, f"{text!r} is not in the map")
        return spec.map[text]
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
    number_format = spec.number_format or NumberFormat.COMMA_POINT
    match spec.type:
        case FieldType.STRING:
            return text
        case FieldType.INT:
            return parse_int(text, number_format)
        case FieldType.DECIMAL:
            return parse_decimal(text, number_format)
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


def parse_decimal(text: str, number_format: NumberFormat = NumberFormat.COMMA_POINT) -> Decimal:
    """The single number in text, e.g. '£1,234.50' -> 1234.50; anything unclear is an error."""
    found = list(NUMBERS[number_format].finditer(text))
    if len(found) != 1:
        raise ValueError(f"expected exactly one number in {text!r}, found {len(found)}")
    match = found[0]
    before, after = text[: match.start()], text[match.end() :]
    if before.endswith((".", ",")) or after.startswith((".", ",")):
        raise ValueError(f"number in {text!r} has an unexpected separator next to it")
    if not match.group().startswith(("+", "-")) and any(s in before + after for s in MINUS_SIGNS):
        raise ValueError(f"{text!r} has a minus sign that is not attached to the number")
    digits = match.group().replace(number_format.group, "")
    return Decimal(digits.replace(number_format.point, "."))


def parse_int(text: str, number_format: NumberFormat = NumberFormat.COMMA_POINT) -> int:
    """Like parse_decimal, but a fractional part (even '.0') is rejected."""
    number = parse_decimal(text, number_format)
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
    """ISO 8601 by default, otherwise the field's date_format; unix seconds give the UTC date."""
    if date_format is None:
        return date.fromisoformat(text)
    if date_format == UNIX:
        if not UNIX_SECONDS.fullmatch(text):
            raise ValueError(f"{text!r} is not a unix time in seconds")
        return datetime.fromtimestamp(int(text), UTC).date()
    return datetime.strptime(text, date_format).date()
