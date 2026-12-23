"""Tests for the extract block of a source config."""

from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from driftwatch.extract.spec import ExtractConfig, FieldSpec, FieldType


def field_spec(**data: Any) -> FieldSpec:
    return FieldSpec.model_validate(data)


def extract_config(**overrides: Any) -> ExtractConfig:
    data: dict[str, Any] = {
        "item_selector": "article.product",
        "key": ["url"],
        "fields": {
            "url": {"selector": "h3 a", "attr": "href", "type": "url"},
            "title": {"selector": "h3 a", "attr": "title"},
            "price": {"selector": ".price", "type": "decimal", "min": 0},
        },
    }
    data.update(overrides)
    return ExtractConfig.model_validate(data)


def test_valid_config_applies_defaults() -> None:
    config = extract_config()
    assert config.max_quarantine_ratio == 0.1
    assert config.fields["title"].type is FieldType.STRING
    assert config.fields["title"].required is True
    assert config.fields["price"].min == Decimal(0)


def test_field_without_selector_reads_the_item_itself() -> None:
    assert field_spec(attr="data-id").selector is None


@pytest.mark.parametrize("selector", ["a[", "", ">>", "p:::x"])
def test_invalid_field_selector_is_rejected(selector: str) -> None:
    with pytest.raises(ValidationError, match="invalid CSS selector"):
        field_spec(selector=selector)


def test_invalid_item_selector_is_rejected() -> None:
    with pytest.raises(ValidationError, match="item_selector"):
        extract_config(item_selector="div[")


def json_config(**overrides: Any) -> ExtractConfig:
    data = {"item_path": "$.jobs[*]", "key": ["id"], "fields": {"id": {"path": "id"}}}
    return ExtractConfig.model_validate({**data, **overrides})


def test_item_path_makes_it_a_json_config() -> None:
    assert json_config().is_json is True
    assert extract_config().is_json is False


def test_exactly_one_way_to_find_items() -> None:
    with pytest.raises(ValidationError, match="either item_selector"):
        json_config(item_selector="li")
    with pytest.raises(ValidationError, match="either item_selector"):
        extract_config(item_selector=None)


@pytest.mark.parametrize("option", [{"selector": "a"}, {"attr": "href"}])
def test_json_fields_cannot_use_html_options(option: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="JSON needs path"):
        json_config(fields={"id": option})


def test_html_fields_cannot_use_path() -> None:
    with pytest.raises(ValidationError, match="HTML needs selector"):
        extract_config(fields={"url": {"path": "url"}})


def test_invalid_paths_are_rejected() -> None:
    with pytest.raises(ValidationError, match="must start with"):
        json_config(item_path="jobs[*]")
    with pytest.raises(ValidationError, match="invalid path"):
        field_spec(path="a..b")


def test_unix_dates_are_allowed() -> None:
    assert field_spec(path="time", type="date", date_format="unix").date_format == "unix"


def test_invalid_pattern_is_rejected() -> None:
    with pytest.raises(ValidationError, match="invalid regular expression"):
        field_spec(selector="p", pattern="(unclosed")


def test_min_max_only_for_numbers() -> None:
    with pytest.raises(ValidationError, match="only allowed for int and decimal"):
        field_spec(selector="p", min=1)


def test_min_greater_than_max_is_rejected() -> None:
    with pytest.raises(ValidationError, match="greater than max"):
        field_spec(selector="p", type="int", min=5, max=1)


def test_date_format_only_for_dates() -> None:
    with pytest.raises(ValidationError, match="only allowed for type date"):
        field_spec(selector="p", date_format="%Y-%m-%d")


def test_date_format_must_capture_a_full_date() -> None:
    with pytest.raises(ValidationError, match="full date"):
        field_spec(selector="p", type="date", date_format="%Y")


def test_good_date_format_is_accepted() -> None:
    assert field_spec(selector="p", type="date", date_format="%d %B %Y").date_format == "%d %B %Y"


@pytest.mark.parametrize("field_type", ["string", "url", "date"])
def test_number_format_only_for_numbers(field_type: str) -> None:
    with pytest.raises(ValidationError, match="number_format only allowed for int and decimal"):
        field_spec(selector="p", type=field_type, number_format="1.234,56")


def test_unknown_number_format_lists_the_choices() -> None:
    with pytest.raises(ValidationError, match=r"1,234\.56.*1\.234,56"):
        field_spec(selector="p", type="int", number_format="1 234,56")


@pytest.mark.parametrize(
    ("field_type", "value", "expected"),
    [
        ("string", "low", "low"),
        ("int", 3, 3),
        ("decimal", 3, Decimal(3)),
        ("decimal", 4.5, Decimal("4.5")),
    ],
)
def test_mapped_values_get_the_field_type(field_type: str, value: object, expected: object) -> None:
    mapping = field_spec(selector="p", type=field_type, map={"x": value}).map
    assert mapping == {"x": expected}
    assert type(mapping["x"]) is type(expected)


@pytest.mark.parametrize(
    ("field_type", "value"),
    [("string", 3), ("int", "three"), ("int", "3"), ("int", 3.5), ("decimal", "4.5")],
)
def test_mapped_value_of_another_type_is_rejected(field_type: str, value: object) -> None:
    with pytest.raises(ValidationError, match=f"doesn't fit type {field_type}"):
        field_spec(selector="p", type=field_type, map={"x": value})


@pytest.mark.parametrize("value", [True, None, ["a"]])
def test_mapped_value_must_be_text_or_a_number(value: object) -> None:
    with pytest.raises(ValidationError, match="valid string"):
        field_spec(selector="p", map={"x": value})


@pytest.mark.parametrize("field_type", ["url", "date"])
def test_map_is_not_for_urls_or_dates(field_type: str) -> None:
    with pytest.raises(ValidationError, match="map is only allowed for"):
        field_spec(selector="p", type=field_type, map={"x": "2026-01-01"})


@pytest.mark.parametrize("text", ["", " In stock", "In  stock", "In stock\n"])
def test_map_text_that_can_never_match_is_rejected(text: str) -> None:
    with pytest.raises(ValidationError, match="can never match"):
        field_spec(selector="p", map={text: "yes"})


def test_empty_map_is_rejected() -> None:
    with pytest.raises(ValidationError, match="at least 1 item"):
        field_spec(selector="p", map={})


@pytest.mark.parametrize(
    "rule", [{"pattern": "x"}, {"min": 1}, {"max": 5}, {"number_format": "1.234,56"}]
)
def test_map_cannot_be_combined_with_rules_it_replaces(rule: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match=f"map can't be combined with {next(iter(rule))}"):
        field_spec(selector="p", type="int", map={"x": 1}, **rule)


def test_unknown_field_option_is_rejected() -> None:
    with pytest.raises(ValidationError, match="selecter"):
        field_spec(selecter="p")


def test_key_must_reference_a_defined_field() -> None:
    with pytest.raises(ValidationError, match="'sku' is not defined"):
        extract_config(key=["sku"])


def test_key_field_must_be_required() -> None:
    fields = {"url": {"selector": "a", "attr": "href", "required": False}}
    with pytest.raises(ValidationError, match="must be required"):
        extract_config(fields=fields)


def test_key_cannot_repeat_a_field() -> None:
    with pytest.raises(ValidationError, match="same field twice"):
        extract_config(key=["url", "url"])


def test_field_names_must_be_snake_case() -> None:
    fields = {"url": {"selector": "a"}, "Bad-Name": {"selector": "p"}}
    with pytest.raises(ValidationError, match="Bad-Name"):
        extract_config(fields=fields)


def test_quarantine_ratio_must_be_a_fraction() -> None:
    with pytest.raises(ValidationError, match="max_quarantine_ratio"):
        extract_config(max_quarantine_ratio=1.5)


def fingerprint(**changes: Any) -> str:
    base: dict[str, Any] = {
        "item_selector": "li",
        "key": ["name"],
        "fields": {"name": {}, "price": {"selector": "b", "type": "decimal"}},
    }
    return ExtractConfig.model_validate({**base, **changes}).fingerprint()


def test_fingerprint_ignores_order_defaults_and_limits() -> None:
    reordered = {"price": {"type": "decimal", "selector": "b", "required": True}, "name": {}}
    assert fingerprint() == fingerprint(fields=reordered) == fingerprint(max_quarantine_ratio=0.5)


def test_fingerprint_changes_with_anything_that_affects_values() -> None:
    other_selector = {"name": {}, "price": {"selector": "i", "type": "decimal"}}
    assert fingerprint() != fingerprint(item_selector="tr")
    assert json_config().fingerprint() != json_config(item_path="$[*]").fingerprint()
    assert fingerprint() != fingerprint(fields=other_selector)


def test_fingerprint_covers_map_and_number_format() -> None:
    def with_price(**options: Any) -> str:
        return fingerprint(fields={"name": {}, "price": {"type": "int", **options}})

    one_two = with_price(map={"One": 1, "Two": 2})
    assert one_two == with_price(map={"Two": 2, "One": 1})
    assert one_two != with_price(map={"One": 1, "Two": 3})
    assert with_price() != with_price(number_format="1.234,56")
