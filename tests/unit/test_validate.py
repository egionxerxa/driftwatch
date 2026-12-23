"""Tests for converting and validating extracted fields."""

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from driftwatch.extract.html import parse_page
from driftwatch.extract.page import ParsedPage
from driftwatch.extract.spec import ExtractConfig, FieldSpec, NumberFormat
from driftwatch.extract.validate import (
    FieldRejected,
    Problem,
    check_field,
    parse_decimal,
    parse_int,
    validate_page,
)

PRODUCTS = (Path(__file__).parents[1] / "fixtures" / "html" / "products.html").read_bytes()
BASE = "https://shop.example/catalogue/"


def field(**data: Any) -> FieldSpec:
    return FieldSpec.model_validate(data)


def rejected(spec: FieldSpec, values: list[str]) -> FieldRejected:
    with pytest.raises(FieldRejected) as info:
        check_field(spec, values, BASE)
    return info.value


def products_spec(**overrides: Any) -> ExtractConfig:
    data: dict[str, Any] = {
        "item_selector": "article.product",
        "key": ["url"],
        "fields": {
            "url": {"selector": "h3 a", "attr": "href", "type": "url"},
            "title": {"selector": "h3 a", "attr": "title"},
            "price": {"selector": ".price", "type": "decimal", "min": 0},
            "stock": {"selector": ".stock", "required": False},
        },
    }
    data.update(overrides)
    return ExtractConfig.model_validate(data)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("£51.77", Decimal("51.77")),
        ("$1,234.50", Decimal("1234.50")),
        ("12", Decimal(12)),
        ("-3.5 °C", Decimal("-3.5")),
        ("EUR 0.99", Decimal("0.99")),
    ],
)
def test_parse_decimal_accepts_one_clear_number(text: str, expected: Decimal) -> None:
    assert parse_decimal(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "free",
        "12.99 (was 15.99)",
        "1,5",
        "1.234,56",
        ".5",
        "5.",
        "1.2.3",
        "- £5",
        "\u2212£5",
        "0,123",
        "01,234",
    ],
)
def test_parse_decimal_rejects_anything_unclear(text: str) -> None:
    with pytest.raises(ValueError):
        parse_decimal(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1.234,56 €", Decimal("1234.56")),
        ("1.234.567", Decimal(1234567)),
        ("12,5 %", Decimal("12.5")),
        ("-0,99", Decimal("-0.99")),
        ("0,123", Decimal("0.123")),
        ("1234,5", Decimal("1234.5")),
    ],
)
def test_point_comma_format_reads_european_numbers(text: str, expected: Decimal) -> None:
    assert parse_decimal(text, NumberFormat.POINT_COMMA) == expected


@pytest.mark.parametrize("text", ["1,234.56", "1.5", "0.123", "1.234,-", "1.2345", "1 234,56"])
def test_point_comma_format_rejects_other_formats(text: str) -> None:
    with pytest.raises(ValueError):
        parse_decimal(text, NumberFormat.POINT_COMMA)


def test_parse_int_rejects_fractions_even_when_zero() -> None:
    assert parse_int("1,000 reviews") == 1000
    with pytest.raises(ValueError, match="whole number"):
        parse_int("3.0")


def test_missing_required_value_is_rejected() -> None:
    assert rejected(field(selector="p"), []).problem is Problem.MISSING


def test_missing_optional_value_is_none() -> None:
    assert check_field(field(selector="p", required=False), [], BASE) is None


def test_several_values_are_ambiguous_even_for_optional_fields() -> None:
    problem = rejected(field(selector="p", required=False), ["a", "b"])
    assert problem.problem is Problem.AMBIGUOUS
    assert "2 values" in problem.detail


def test_pattern_must_match_the_whole_raw_text() -> None:
    spec = field(selector="p", pattern=r"[A-Z]-\d")
    assert check_field(spec, ["A-1"], BASE) == "A-1"
    assert rejected(spec, ["xA-1"]).problem is Problem.PATTERN_MISMATCH


def test_bad_number_is_invalid() -> None:
    assert rejected(field(selector="p", type="decimal"), ["n/a"]).problem is Problem.INVALID


def test_range_is_checked_after_conversion() -> None:
    spec = field(selector="p", type="int", min=1, max=5)
    assert check_field(spec, ["5 stars"], BASE) == 5
    assert rejected(spec, ["6 stars"]).problem is Problem.OUT_OF_RANGE
    assert rejected(spec, ["0 stars"]).problem is Problem.OUT_OF_RANGE


def test_the_same_text_depends_on_the_number_format() -> None:
    english = field(selector="p", type="decimal")
    european = field(selector="p", type="decimal", number_format="1.234,56")
    assert check_field(english, ["1.234"], BASE) == Decimal("1.234")
    assert check_field(european, ["1.234"], BASE) == Decimal(1234)


def test_number_format_applies_to_whole_numbers() -> None:
    spec = field(selector="p", type="int", number_format="1.234,56")
    assert check_field(spec, ["1.234 Bewertungen"], BASE) == 1234
    assert rejected(spec, ["3,0"]).problem is Problem.INVALID


def test_mapped_text_becomes_its_value() -> None:
    spec = field(selector="p", type="int", map={"star-rating One": 1, "star-rating Two": 2})
    assert check_field(spec, ["star-rating Two"], BASE) == 2


@pytest.mark.parametrize("text", ["star-rating Six", "star-rating one", "One", "1"])
def test_text_outside_the_map_is_rejected(text: str) -> None:
    problem = rejected(field(selector="p", type="int", map={"star-rating One": 1}), [text])
    assert problem.problem is Problem.UNMAPPED
    assert repr(text) in problem.detail


def test_a_map_does_not_hide_missing_or_ambiguous_values() -> None:
    spec = field(selector="p", map={"Yes": "in stock"})
    assert rejected(spec, []).problem is Problem.MISSING
    assert rejected(spec, ["Yes", "Yes"]).problem is Problem.AMBIGUOUS


def test_relative_url_is_resolved_against_the_base() -> None:
    spec = field(selector="a", attr="href", type="url")
    assert check_field(spec, ["book_1/index.html"], BASE) == BASE + "book_1/index.html"
    assert check_field(spec, ["../x.html"], BASE) == "https://shop.example/x.html"


@pytest.mark.parametrize("href", ["javascript:void(0)", "mailto:a@b.c", "ftp://x.example/f"])
def test_non_http_links_are_invalid(href: str) -> None:
    spec = field(selector="a", attr="href", type="url")
    assert rejected(spec, [href]).problem is Problem.INVALID


def test_dates_default_to_iso() -> None:
    spec = field(selector="time", type="date")
    assert check_field(spec, ["2026-12-21"], BASE) == date(2026, 12, 21)
    assert rejected(spec, ["21/12/2026"]).problem is Problem.INVALID


def test_dates_use_the_configured_format() -> None:
    spec = field(selector="time", type="date", date_format="%d %B %Y")
    assert check_field(spec, ["21 December 2026"], BASE) == date(2026, 12, 21)


def test_unix_time_becomes_the_utc_date() -> None:
    spec = field(path="time", type="date", date_format="unix")
    assert check_field(spec, ["1797595271"], BASE) == date(2026, 12, 18)
    for text in ("1797595271000", "2026-12-18", "-5", "1.5"):
        assert rejected(spec, [text]).problem is Problem.INVALID


def test_fixture_page_splits_into_valid_and_invalid_items() -> None:
    spec = products_spec()
    check = validate_page(parse_page(PRODUCTS, None, BASE, spec), spec)
    assert [item.position for item in check.valid] == [0, 1]
    assert check.valid[0].values == {
        "url": "https://shop.example/catalogue/a-light-in-the-attic_1000/index.html",
        "title": "A Light in the Attic",
        "price": Decimal("51.77"),
        "stock": "In stock",
    }
    assert check.valid[1].values["stock"] is None
    [bad] = check.invalid
    assert bad.position == 2
    assert bad.raw["price"] == ["£50.10", "£45.00"]
    assert [(p.field, p.problem) for p in bad.problems] == [("price", Problem.AMBIGUOUS)]
    assert check.drift == []


def test_every_problem_of_an_item_is_reported() -> None:
    spec = products_spec()
    page = ParsedPage(BASE, [{"url": [], "title": ["T"], "price": ["free"], "stock": []}])
    [bad] = validate_page(page, spec).invalid
    assert [p.problem for p in bad.problems] == [Problem.MISSING, Problem.INVALID]


def test_no_items_is_drift() -> None:
    spec = products_spec(item_selector="div.gone")
    check = validate_page(parse_page(PRODUCTS, None, BASE, spec), spec)
    assert check.valid == []
    assert check.invalid == []
    assert check.drift == ["item_selector 'div.gone' matched nothing"]


def test_required_field_missing_on_most_items_is_drift() -> None:
    fields = products_spec().model_dump()["fields"]
    fields["price"] = {"selector": ".price-new", "type": "decimal"}
    spec = products_spec(fields=fields)
    check = validate_page(parse_page(PRODUCTS, None, BASE, spec), spec)
    assert check.drift == ["required field 'price' missing on 3 of 3 items"]


def test_optional_field_missing_everywhere_is_not_drift() -> None:
    fields = products_spec().model_dump()["fields"]
    fields["stock"] = {"selector": ".gone", "required": False}
    spec = products_spec(fields=fields)
    assert validate_page(parse_page(PRODUCTS, None, BASE, spec), spec).drift == []
