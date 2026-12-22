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
    assert fingerprint() != fingerprint(fields=other_selector)
