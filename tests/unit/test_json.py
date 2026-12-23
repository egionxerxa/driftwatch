"""Tests for JSON paths and for reading raw values out of JSON pages."""

import json
from typing import Any

import pytest

from driftwatch.errors import ExtractionError
from driftwatch.extract.json_page import load_json, parse_json_page
from driftwatch.extract.json_path import find, parse_field_path, parse_item_path
from driftwatch.extract.page import ParsedPage
from driftwatch.extract.spec import ExtractConfig

URL = "https://api.example/jobs.json"


def parse(body: str, item_path: str = "$", **field: Any) -> ParsedPage:
    """Read one page with a single field called 'x'."""
    spec = ExtractConfig.model_validate(
        {"item_path": item_path, "key": ["x"], "fields": {"x": field}}
    )
    return parse_json_page(body.encode(), "application/json", URL, spec)


def test_paths_are_split_into_steps() -> None:
    assert parse_item_path("$") == ()
    assert parse_item_path("$[*]") == ("[*]",)
    assert parse_item_path("$.data.jobs[*]") == ("data", "jobs", "[*]")
    assert parse_field_path("company.@type") == ("company", "@type")
    assert parse_field_path("tags[*].name") == ("tags", "[*]", "name")


@pytest.mark.parametrize("path", ["", "jobs", "$jobs", "$.", "$.a[0]", "$..a", "$.a b", "$.*"])
def test_bad_item_paths_are_rejected(path: str) -> None:
    with pytest.raises(ValueError, match="invalid path"):
        parse_item_path(path)


@pytest.mark.parametrize("path", ["", "$.a", ".a", "a.", "a[0]", "a[*]b"])
def test_bad_field_paths_are_rejected(path: str) -> None:
    with pytest.raises(ValueError, match="invalid path"):
        parse_field_path(path)


def test_missing_names_and_null_lead_nowhere() -> None:
    assert find({"a": None}, ("b",)) == []
    assert find({"a": None}, ("a", "b")) == []
    assert find({"a": None}, ("a", "[*]")) == []


def test_single_object_and_list_of_plain_values() -> None:
    assert parse('{"id": 7}', path="id").items == [{"x": ["7"]}]
    assert parse("[1, 2]", "$[*]").items == [{"x": ["1"]}, {"x": ["2"]}]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0.10", ["0.10"]),
        ("12345678901234567890", ["12345678901234567890"]),
        ("true", ["true"]),
        ("false", ["false"]),
        ("null", []),
        ('""', []),
        (r'" a \n b "', ["a b"]),
    ],
)
def test_values_become_text(value: str, expected: list[str]) -> None:
    page = parse(f'{{"v": {value}}}', path="v")
    assert page.items == [{"x": expected}]
    assert all(type(text) is str for text in page.items[0]["x"])
    assert page.unreadable == {}


def test_every_list_element_is_kept_so_ambiguity_is_visible() -> None:
    assert parse('{"tags": ["a", "b"]}', path="tags[*]").items == [{"x": ["a", "b"]}]


@pytest.mark.parametrize(
    ("body", "path", "reason"),
    [
        ('{"v": {"a": 1}}', "v", "expected a single value, found an object"),
        ('{"v": ["a"]}', "v", "expected a single value, found a list"),
        ('{"v": 5}', "v.name", "expected an object with 'name', found text or a number"),
        ('{"v": true}', "v[*]", r"expected a list for [*], found true or false"),
        (r'{"v": "\ud800"}', "v", "text contains a broken unicode character"),
    ],
)
def test_unexpected_structure_is_reported_per_item(body: str, path: str, reason: str) -> None:
    page = parse(body, path=path)
    assert page.unreadable == {(0, "x"): reason}
    page.items[0]["x"][0].encode("utf-8")


def test_number_format_is_refused_for_json_numbers_but_not_for_text() -> None:
    options = {"path": "v", "type": "decimal", "number_format": "1.234,56"}
    assert "JSON number" in parse('{"v": 1.234}', **options).unreadable[(0, "x")]
    assert parse('{"v": "1.234"}', **options).unreadable == {}


def test_item_path_that_does_not_fit_fails_the_page() -> None:
    with pytest.raises(ExtractionError, match=r"item_path '\$\[\*\]': expected a list"):
        parse('{"error": "down"}', "$[*]")


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("{", "not valid JSON"),
        ("", "not valid JSON"),
        ('{"a": NaN}', "NaN is not allowed"),
        ('{"a": 1, "a": 2}', "'a' appears twice"),
        ("[" * 200_000, "not valid JSON"),
    ],
)
def test_bad_json_fails(body: str, reason: str) -> None:
    with pytest.raises(ExtractionError, match=reason):
        load_json(body)


def test_html_inside_json_does_not_change_the_charset() -> None:
    body = json.dumps({"v": '<meta charset="windows-1252">é'}, ensure_ascii=False)
    assert parse(body, path="v").items[0]["x"][0].endswith("é")
